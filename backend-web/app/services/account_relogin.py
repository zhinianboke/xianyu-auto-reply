"""已有闲鱼账号的手动、定时账密重登。"""
from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from types import EllipsisType
from urllib.parse import quote

from loguru import logger
from sqlalchemy import or_, select, update

from app.core.config import get_settings
from app.core.http_client import get_http_client
from app.services.password_login.authenticate_existing import authenticate_existing_account
from app.services.password_login.settings import use_protocol_login
from common.db.session import async_session_maker
from common.models.account_login_log import XYAccountLoginLog
from common.models.account_relogin import XYAccountRelogin
from common.models.token_cache import TokenCache
from common.models.user import User, UserStatus
from common.models.xy_account import XYAccount
from common.utils.cookie_refresh import clear_cookie_refresh_snapshot
from common.utils.time_utils import BEIJING_TZ, get_beijing_now_naive
from common.utils.xianyu_utils import extract_account_user_id_from_cookie

SESSION_PREFIX = "rl_"
DEFAULT_INTERVAL_HOURS = 24
MAX_INTERVAL_HOURS = 87600
LEASE = timedelta(seconds=90)
RUNNING = ("processing", "verification_required", "reconnecting")
PROGRESS_FIELDS = ("face_qr_url", "screenshot_path", "verification_url")

PAUSE_REASONS = {
    "invalid_credentials": "账号密码错误，请更新账密后重新开启定时重登",
    "verification_timeout": "验证未完成，请手动重登后重新开启定时重登",
    "verification_required": "需要本人验证，请手动重登后重新开启定时重登",
    "identity_mismatch": "登录账号与当前闲鱼账号不一致，请检查保存的账密",
}
FAILURE_MESSAGES = {
    **PAUSE_REASONS,
    "account_changed": "期间账号状态、凭据或 Cookie 已更新，请重新发起",
    "cancelled": "登录已取消",
    "login_busy": "该账号正在通过其他入口登录，请稍后再试",
    "login_unavailable": "登录服务暂时不可用，请稍后再试",
}


class ReloginError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


class LeaseLost(Exception):
    """任务已取消、结束或被其他执行进程接管。"""


@dataclass(frozen=True)
class ReloginRun:
    account_pk: int
    owner_id: int
    account_id: str
    session_id: str
    claim_id: str
    username: str = field(repr=False)
    password: str = field(repr=False)
    cookie: str = field(repr=False)
    unb: str
    show_browser: bool
    resume_connection: bool


def _active(plan: XYAccountRelogin) -> bool:
    return bool(plan.status in RUNNING and plan.lease_until and plan.lease_until > get_beijing_now_naive())


def _owns_claim(plan: XYAccountRelogin | None, run: ReloginRun) -> bool:
    return bool(plan and plan.session_id == run.session_id and plan.claim_id == run.claim_id and _active(plan))


def _next_due(plan: XYAccountRelogin, *, now: datetime | None = None) -> datetime | None:
    if not plan.enabled or plan.paused_reason:
        return None
    now = now or get_beijing_now_naive()
    if plan.daily_time is None:
        return now + timedelta(hours=plan.interval_hours)
    today = datetime.combine(now.date(), plan.daily_time)
    return today if today > now else today + timedelta(days=1)


def _settings_payload(plan: XYAccountRelogin | None) -> dict:
    next_due_at = plan.next_due_at if plan else None
    return {
        "enabled": bool(plan and plan.enabled),
        "interval_hours": plan.interval_hours if plan else DEFAULT_INTERVAL_HOURS,
        "daily_time": plan.daily_time.isoformat(timespec="minutes") if plan and plan.daily_time is not None else None,
        "next_due_at": next_due_at.replace(tzinfo=BEIJING_TZ).isoformat() if next_due_at else None,
        "paused_reason": plan.paused_reason if plan else None,
        "last_result": plan.last_result if plan else None,
        "session_id": plan.session_id if plan and _active(plan) else None,
    }


def _check_eligible(account: XYAccount) -> None:
    if account.status != "active":
        raise ReloginError("请先启用该账号")
    if not account.username or not account.login_password:
        raise ReloginError("请先在自动登录设置中保存账号密码")
    if not (account.unb or extract_account_user_id_from_cookie(account.cookie)):
        raise ReloginError("账号缺少身份标识，请先通过现有登录入口更新账号")


async def _owned_account(db, owner_id: int, account_id: str, *, lock: bool = False):
    query = select(XYAccount).where(XYAccount.account_id == account_id, XYAccount.owner_id == owner_id)
    account = await db.scalar(query.with_for_update() if lock else query)
    if not account:
        raise ReloginError("账号不存在", 404)
    return account


async def _plan(db, account_pk: int, *, lock: bool = False):
    query = select(XYAccountRelogin).where(XYAccountRelogin.account_pk == account_pk)
    return await db.scalar(query.with_for_update() if lock else query)


def _record_result(db, account: XYAccount, plan: XYAccountRelogin, status: str, reason: str | None, message: str):
    db.add(XYAccountLoginLog(
        owner_id=account.owner_id, account_pk=account.id, account_identifier=account.account_id,
        username=account.username, trigger_reason="定时账密重登" if plan.trigger == "scheduled" else "手动账密重登",
        login_status=status, failure_reason=reason, error_message=message,
        duration_ms=int((get_beijing_now_naive() - plan.started_at).total_seconds() * 1000)
        if plan.started_at else None,
    ))


class AccountReloginService:
    def __init__(self):
        self._tasks: set[asyncio.Task] = set()

    async def stop(self):
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def get_settings(self, owner_id: int, account_id: str) -> dict:
        async with async_session_maker() as db:
            account = await _owned_account(db, owner_id, account_id)
            return _settings_payload(await _plan(db, account.id))

    async def set_settings(
        self, owner_id: int, account_id: str, enabled: bool, interval_hours: int,
        *, daily_time: time | None | EllipsisType = ...,
    ) -> dict:
        """更新计划。省略 daily_time 时保留原模式，传入 None 时按间隔执行。"""
        async with async_session_maker.begin() as db:
            account = await _owned_account(db, owner_id, account_id, lock=True)
            if enabled:
                _check_eligible(account)
            plan = await _plan(db, account.id, lock=True)
            if plan is None:
                plan = XYAccountRelogin(account_pk=account.id, enabled=False, interval_hours=DEFAULT_INTERVAL_HOURS)
                db.add(plan)
            next_daily_time = plan.daily_time if daily_time is ... else daily_time
            reschedule = (
                not plan.enabled or bool(plan.paused_reason) or next_daily_time != plan.daily_time
                or (next_daily_time is None and plan.interval_hours != interval_hours)
            )
            plan.enabled = enabled
            plan.interval_hours = interval_hours
            plan.daily_time = next_daily_time
            plan.paused_reason = None
            if not enabled or reschedule:
                plan.next_due_at = _next_due(plan)
            return _settings_payload(plan)

    async def start(self, owner_id: int, account_id: str, *, scheduled: bool = False) -> str | None:
        async with async_session_maker.begin() as db:
            account = await _owned_account(db, owner_id, account_id, lock=True)
            plan = await _plan(db, account.id, lock=True)
            if plan and _active(plan):
                return None if scheduled else plan.session_id
            resume_connection = bool(plan and plan.status == "reconnecting")
            now = get_beijing_now_naive()
            if scheduled:
                owner = await db.scalar(select(User.status).where(User.id == owner_id))
                if owner != UserStatus.ACTIVE or account.status != "active" or not plan:
                    return None
                if not resume_connection and (not plan.enabled or not plan.next_due_at or plan.next_due_at > now):
                    return None
            if not resume_connection:
                try:
                    _check_eligible(account)
                except ReloginError as exc:
                    if not scheduled:
                        raise
                    plan.paused_reason = str(exc)
                    plan.next_due_at = None
                    return None
            elif account.status != "active":
                raise ReloginError("请先启用该账号")

            if not plan:
                plan = XYAccountRelogin(account_pk=account.id, enabled=False, interval_hours=DEFAULT_INTERVAL_HOURS)
                db.add(plan)
            if not resume_connection:
                plan.session_id = SESSION_PREFIX + secrets.token_urlsafe(20)
                plan.trigger = "scheduled" if scheduled else "manual"
                plan.started_at = now
                plan.status = "processing"
                plan.progress = {"message": "正在进行账号密码登录"}
            # After a worker restart, a saved Cookie only needs a new connection.
            plan.claim_id = secrets.token_hex(16)
            plan.lease_until = now + LEASE
            run = ReloginRun(
                account.id, owner_id, account.account_id, plan.session_id, plan.claim_id, account.username or "",
                account.login_password or "", account.cookie,
                account.unb or extract_account_user_id_from_cookie(account.cookie),
                account.show_browser, resume_connection,
            )
            protocol = await use_protocol_login(db) if not resume_connection else False

        task = asyncio.create_task(self._run(run, protocol))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return run.session_id

    async def dispatch(self) -> int:
        capacity = 3 - len(self._tasks)
        if capacity <= 0:
            return 0
        now = get_beijing_now_naive()
        plan = XYAccountRelogin
        async with async_session_maker() as db:
            candidates = (await db.execute(
                select(XYAccount.owner_id, XYAccount.account_id)
                .join(plan, XYAccount.id == plan.account_pk)
                .join(User, User.id == XYAccount.owner_id)
                .where(
                    XYAccount.status == "active", User.status == UserStatus.ACTIVE,
                    or_(plan.lease_until.is_(None), plan.lease_until <= now),
                    or_(plan.status == "reconnecting", plan.enabled.is_(True) & (plan.next_due_at <= now)),
                )
                .order_by(plan.next_due_at, plan.account_pk)
                .limit(capacity)
            )).all()
        count = 0
        for owner_id, account_id in candidates:
            try:
                count += int(bool(await self.start(owner_id, account_id, scheduled=True)))
            except ReloginError:
                continue
        return count

    async def status(self, owner_id: int, session_id: str) -> dict | None:
        async with async_session_maker() as db:
            row = (await db.execute(
                select(XYAccountRelogin, XYAccount.account_id)
                .join(XYAccount, XYAccount.id == XYAccountRelogin.account_pk)
                .where(XYAccountRelogin.session_id == session_id, XYAccount.owner_id == owner_id)
            )).one_or_none()
            if not row:
                return None
            plan, account_id = row
            if plan.status in ("processing", "verification_required") and not _active(plan):
                return {"status": "failed", "message": "登录任务已中断，请重新发起", "account_id": account_id}
            return {
                "status": "processing" if plan.status == "reconnecting" else plan.status,
                "account_id": account_id, "account_pk": plan.account_pk,
                "is_new_account": False, **(plan.progress or {}),
            }

    async def cancel(self, owner_id: int, session_id: str) -> bool:
        async with async_session_maker.begin() as db:
            account = await db.scalar(
                select(XYAccount).join(XYAccountRelogin, XYAccount.id == XYAccountRelogin.account_pk)
                .where(XYAccountRelogin.session_id == session_id, XYAccount.owner_id == owner_id)
            )
            if not account:
                return False
            account = await _owned_account(db, owner_id, account.account_id, lock=True)
            plan = await _plan(db, account.id, lock=True)
            if plan is None or plan.session_id != session_id or plan.status not in ("processing", "verification_required"):
                return False
            self._set_failure(db, account, plan, "cancelled")
            return True

    async def _sync_progress(self, run: ReloginRun, status: str, progress: dict) -> None:
        async with async_session_maker.begin() as db:
            plan = await _plan(db, run.account_pk, lock=True)
            if not _owns_claim(plan, run):
                raise LeaseLost()
            now = get_beijing_now_naive()
            if plan.lease_until - now < LEASE / 2:
                plan.lease_until = now + LEASE
            if plan.status != "reconnecting" and (plan.status != status or plan.progress != progress):
                plan.status = status
                plan.progress = progress

    async def _save_cookie(self, run: ReloginRun, cookie: str, unb: str) -> bool:
        async with async_session_maker.begin() as db:
            account = await _owned_account(db, run.owner_id, run.account_id, lock=True)
            plan = await _plan(db, account.id, lock=True)
            if not _owns_claim(plan, run):
                raise LeaseLost()
            if not run.unb or unb != run.unb or extract_account_user_id_from_cookie(cookie) != run.unb:
                self._set_failure(db, account, plan, "identity_mismatch")
                return False
            if (
                account.id != run.account_pk or account.status != "active"
                or account.username != run.username or account.login_password != run.password
                or account.cookie != run.cookie or (account.unb and account.unb != run.unb)
            ):
                self._set_failure(db, account, plan, "account_changed")
                return False
            now = get_beijing_now_naive()
            account.cookie = cookie
            account.unb = unb
            account.last_login_at = now
            account.last_refresh_at = now
            account.metadata_json = clear_cookie_refresh_snapshot(account.metadata_json)
            await db.execute(update(TokenCache).where(TokenCache.user_id == unb).values(
                token="", device_id="", expire_at=now, renew_expire_at=now, updated_at=now,
            ))
            plan.paused_reason = None
            plan.next_due_at = _next_due(plan, now=now)
            plan.status = "reconnecting"
            plan.lease_until = now + LEASE
            plan.progress = {
                "authentication_status": "success", "connection_status": "pending",
                "message": "账密认证成功，正在恢复消息连接",
            }
            return True

    async def _run(self, run: ReloginRun, protocol: bool):
        engine = None
        saved = run.resume_connection
        try:
            if not saved:
                state = {}

                async def save(cookie: str, unb: str):
                    nonlocal saved
                    saved = await self._save_cookie(run, cookie, unb)

                engine = asyncio.create_task(authenticate_existing_account(
                    use_protocol=protocol, session=state, session_id=run.session_id, account_id=run.account_id,
                    account=run.username, password=run.password, show_browser=run.show_browser,
                    owner_id=run.owner_id, on_authenticated=save,
                ))
                while not (await asyncio.wait({engine}, timeout=2))[0]:
                    verifying = state.get("status") == "verification_required"
                    progress = {"message": "需要完成闲鱼验证" if verifying else "正在进行账号密码登录"}
                    if verifying:
                        progress.update({key: state[key] for key in PROGRESS_FIELDS if state.get(key)})
                    await self._sync_progress(run, "verification_required" if verifying else "processing", progress)
                await engine
                if not saved:
                    await self._finish(run, reason=state.get("failure_reason") or "authentication_failed")
                    return
            connected = await self._reconnect(run)
            await self._finish(run, connected=connected)
        except LeaseLost:
            pass
        except asyncio.CancelledError:
            # Keep a claimed attempt leased until a clean cancel or expiry.
            raise
        except Exception as exc:
            logger.warning("账密重登任务异常: account_pk={} type={}", run.account_pk, type(exc).__name__)
            try:
                await self._finish(run, connected=False if saved else None, reason="login_unavailable")
            except Exception as finish_exc:
                logger.warning("无法保存账密重登结果: type={}", type(finish_exc).__name__)
        finally:
            if engine is not None and not engine.done():
                engine.cancel()
                await asyncio.gather(engine, return_exceptions=True)

    async def _reconnect(self, run: ReloginRun) -> bool:
        client = get_http_client()
        base = f"{get_settings().websocket_service_url}/internal/accounts/{quote(run.account_id, safe='')}"
        payload = {"user_id": run.owner_id, "session_id": run.session_id}
        for _ in range(3):
            await self._sync_progress(run, "reconnecting", {})
            try:
                accepted = await client.post(
                    f"{base}/relogin-reconnect", json=payload, timeout=25, max_retries=1, allow_redirects=False,
                )
                if accepted.get("success"):
                    for _ in range(5):
                        await asyncio.sleep(3)
                        await self._sync_progress(run, "reconnecting", {})
                        result = await client.request(
                            "GET", f"{base}/status", timeout=5, max_retries=1, allow_redirects=False,
                        )
                        data = result.get("data") or {}
                        if result.get("success") and data.get("is_connected") and data.get("relogin_session_id") == run.session_id:
                            return True
                else:
                    await asyncio.sleep(3)
            except LeaseLost:
                raise
            except Exception as exc:
                logger.warning("重登后恢复消息连接失败: account_pk={} type={}", run.account_pk, type(exc).__name__)
                await asyncio.sleep(3)
        return False

    @staticmethod
    def _set_failure(db, account: XYAccount, plan: XYAccountRelogin, reason: str):
        message = FAILURE_MESSAGES.get(reason, "账密登录失败，请查看账号并重试")
        if reason in PAUSE_REASONS and plan.enabled:
            plan.paused_reason = message
        plan.next_due_at = _next_due(plan)
        plan.lease_until = None
        plan.status = "failed"
        plan.last_result = message
        plan.progress = {"message": message, "error": message, "authentication_status": "failed"}
        _record_result(db, account, plan, "failed", reason, message)

    async def _finish(self, run: ReloginRun, *, connected: bool | None = None, reason: str = "authentication_failed"):
        async with async_session_maker.begin() as db:
            account = await _owned_account(db, run.owner_id, run.account_id, lock=True)
            plan = await _plan(db, account.id, lock=True)
            if not _owns_claim(plan, run):
                return
            if plan.status != "reconnecting":
                self._set_failure(db, account, plan, reason)
                return
            message = "账密认证成功，消息连接已恢复" if connected else "账密认证成功，Cookie 已保存，消息连接恢复失败"
            plan.lease_until = None
            plan.status = "success"
            plan.last_result = message
            plan.progress = {
                "message": message, "authentication_status": "success",
                "connection_status": "connected" if connected else "failed",
            }
            _record_result(db, account, plan, "success", None if connected else "reconnect_failed", message)


account_relogin_service = AccountReloginService()
