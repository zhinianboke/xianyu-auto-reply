"""共享扫码运行时：会话归属授权、公开会话校验和扫码成功保存。"""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.http_client import get_http_client
from app.services.account_service import AccountService
from app.services.qr_login import qr_login_manager
from common.models.shared_scan_session import SharedScanSession
from common.models.shared_scan_worker import SharedScanWorker
from common.models.user import User, UserStatus
from common.schemas.common import ApiResponse
from common.services.account_limit_service import AccountLimitExceededError
from common.utils.auth_scope import resolve_owner_scope

PART_TIME_SESSIONS: dict[str, str] = {}
PROCESSED_WORKERS: dict[str, dict[str, Any]] = {}
WORKER_PROCESS_LOCKS: dict[str, asyncio.Lock] = {}
ACCOUNT_SAVE_LOCKS: dict[str, asyncio.Lock] = {}
JOIN_REQUEST_LOCKS: dict[str, asyncio.Lock] = {}
JOINED_VISITORS: dict[str, str] = {}


async def _get_session_with_permission(
    session_id: str, current_user: User, db: AsyncSession, *, lock: bool = False,
) -> SharedScanSession | None:
    """读取权限范围内的共享会话；管理员可跨用户，普通用户仅限本人。"""
    owner_id, _ = resolve_owner_scope(current_user)
    query = select(SharedScanSession).where(
        SharedScanSession.session_id == session_id,
        SharedScanSession.status != "closed",
    )
    if owner_id is not None:
        query = query.where(SharedScanSession.owner_id == owner_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    return result.scalar_one_or_none()

async def _get_active_session(
    session_id: str, db: AsyncSession, *, lock: bool = False,
) -> SharedScanSession | None:
    """获取未过期、未关闭且创建者仍启用的共享会话，公开入口不接受用户身份参数。"""
    query = select(SharedScanSession).join(User, User.id == SharedScanSession.owner_id).where(
        User.status == UserStatus.ACTIVE,
        SharedScanSession.session_id == session_id,
        SharedScanSession.status == "active",
        SharedScanSession.expires_at > datetime.now(UTC),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    return result.scalar_one_or_none()


def _get_frontend_public_url(request: Request, settings: Any) -> str:
    """获取前端公开访问地址，优先取当前请求来源，其次取配置兜底。"""
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        return origin.rstrip("/")

    referer = (request.headers.get("referer") or "").strip()
    if referer:
        referer_base = referer.split("?", 1)[0].split("#", 1)[0].rstrip("/")
        if "://" in referer_base:
            scheme, rest = referer_base.split("://", 1)
            host = rest.split("/", 1)[0]
            if host:
                return f"{scheme}://{host}"

    configured_frontend_url = (getattr(settings, "frontend_public_url", "") or "").strip()
    if configured_frontend_url:
        return configured_frontend_url.rstrip("/")

    return settings.backend_web_public_url.rstrip("/")


def _build_join_cache_key(session_id: str, visitor_token: str) -> str:
    if not session_id or not visitor_token:
        return ""
    return f"{session_id}:{visitor_token}"


def _get_async_lock(lock_store: dict[str, asyncio.Lock], key: str) -> asyncio.Lock:
    lock = lock_store.get(key)
    if lock is None:
        lock = asyncio.Lock()
        lock_store[key] = lock
    return lock


def _clear_joined_visitor_cache(session_id: str) -> None:
    session_prefix = f"{session_id}:"
    cached_keys = [key for key in JOINED_VISITORS if key.startswith(session_prefix)]
    for key in cached_keys:
        JOINED_VISITORS.pop(key, None)
        JOIN_REQUEST_LOCKS.pop(key, None)


def _build_worker_processed_response(processed_info: dict[str, Any] | None, worker: SharedScanWorker) -> ApiResponse:
    info = processed_info or {}
    processed_status = info.get("status") or ("success" if worker.cookie_saved else worker.status)
    processed_message = info.get("message") or ("扫码登录成功" if processed_status == "success" else "扫码登录失败")
    return ApiResponse(
        success=True,
        message=processed_message,
        data={
            "status": processed_status,
            "account_id": info.get("account_id") or worker.account_id,
            "message": processed_message,
        },
    )


def _map_qr_status(qr_status: str | None) -> str:
    """将 qr_login_manager 的状态映射为兼职状态"""
    mapping = {
        "waiting": "qrcode_ready",
        "scanned": "scanning",
        "success": "success",
        "verification_required": "verification_required",
        "expired": "failed",
        "cancelled": "failed",
        "not_found": "failed",
    }
    return mapping.get(qr_status or "", "qrcode_ready")


async def _create_shared_scan_worker(
    session_id: str,
    join_cache_key: str,
    db: AsyncSession,
) -> ApiResponse:
    session = await _get_active_session(session_id, db)
    if not session:
        return ApiResponse(success=False, message="共享会话不存在或已过期")

    result = await qr_login_manager.generate_qr_code()
    if not result.get("success"):
        error_msg = result.get("message", "生成二维码失败")
        logger.error(f"共享扫码 - 生成QR码失败: {error_msg}")
        return ApiResponse(success=False, message=error_msg)

    xianyu_session_id = result["session_id"]
    qr_code_url = result["qr_code_url"]
    # 生成二维码会等待外部服务；写入前必须当前锁读，不能采用等待前的旧快照。
    if await _get_active_session(session_id, db, lock=True) is None:
        return ApiResponse(success=False, message="共享会话不存在、已关闭或已过期")
    sub_session_id = str(uuid.uuid4())

    worker = SharedScanWorker(
        shared_session_id=session_id,
        sub_session_id=sub_session_id,
        xianyu_session_id=xianyu_session_id,
        status="qrcode_ready",
        qr_code_url=qr_code_url,
    )
    db.add(worker)
    await db.commit()

    PART_TIME_SESSIONS[sub_session_id] = xianyu_session_id
    if join_cache_key:
        JOINED_VISITORS[join_cache_key] = sub_session_id

    logger.info(f"兼职加入共享会话: session_id={session_id}, sub_session_id={sub_session_id}")
    return ApiResponse(
        success=True,
        message="加入成功，请扫描二维码",
        data={
            "sub_session_id": sub_session_id,
            "qrcode_data_url": qr_code_url,
        },
    )


async def _handle_scan_success(
    worker: SharedScanWorker,
    session_id: str,
    sub_session_id: str,
    db: AsyncSession,
) -> dict[str, str]:
    """
    处理扫码成功：保存Cookie到账号表，启动WebSocket任务

    Args:
        worker: 兼职工作者记录
        session_id: 闲鱼QR会话ID
        sub_session_id: 兼职子会话ID
        db: 数据库会话

    Returns:
        账号ID（unb）
    """
    cookies_info = qr_login_manager.get_session_cookies(session_id)
    if not cookies_info:
        logger.warning(f"扫码成功但获取Cookie失败: {sub_session_id}")
        worker.status = "success"
        await db.commit()
        processed_info = {"status": "success", "account_id": worker.account_id or "", "message": "扫码登录成功"}
        PROCESSED_WORKERS[sub_session_id] = processed_info
        return processed_info

    cookies_str = cookies_info.get("cookies") or ""
    unb = cookies_info.get("unb") or ""

    if not unb:
        logger.warning(f"共享扫码登录：登录成功但 unb 为空，无法创建账号: {sub_session_id}")
        worker.status = "success"
        await db.commit()
        processed_info = {"status": "success", "account_id": worker.account_id or "", "message": "扫码登录成功"}
        PROCESSED_WORKERS[sub_session_id] = processed_info
        return processed_info

    async with _get_async_lock(ACCOUNT_SAVE_LOCKS, unb):
        await db.refresh(worker)
        processed_info = PROCESSED_WORKERS.get(sub_session_id)
        if processed_info or worker.cookie_saved:
            return processed_info or {"status": "success", "account_id": worker.account_id or unb, "message": "扫码登录成功"}

        # 固定 worker 进程锁 → account 进程锁 → 数据库行锁的顺序。
        # 不允许调用方持有用户/会话行锁再等待此账号进程锁。
        shared_session = await _get_active_session(worker.shared_session_id, db, lock=True)
        if shared_session is None:
            return {"status": "failed", "account_id": "", "message": "共享会话不存在、已关闭或已过期"}
        owner_id = shared_session.owner_id
        # 其他实例可能在本请求等待数据库锁期间已保存成功，当前锁读避免重复处理。
        await db.refresh(worker, with_for_update=True)
        if worker.cookie_saved:
            return {"status": "success", "account_id": worker.account_id or unb, "message": "扫码登录成功"}

        try:
            # 账号服务负责提交：扫码完成标记必须提前加入同一事务，禁止另行二次提交。
            worker.status = "success"
            worker.account_id = unb
            worker.cookie_saved = True
            account_service = AccountService(db)
            account, is_new = await account_service.upsert_account_from_qr(
                owner_id=owner_id,
                cookies=cookies_str,
                unb=unb,
                login_method="shared_qr_scan",
            )
        except AccountLimitExceededError as exc:
            worker.status = "failed"
            worker.account_id = None
            worker.cookie_saved = False
            await db.commit()
            processed_info = {
                "status": "failed",
                "account_id": "",
                "message": str(exc),
            }
            PROCESSED_WORKERS[sub_session_id] = processed_info
            PART_TIME_SESSIONS.pop(sub_session_id, None)
            return processed_info
        except Exception:
            # 账号保存失败时撤销本事务的预置完成标记，不返回虚假的扫码成功。
            await db.rollback()
            raise

        logger.info(
            f"共享扫码登录：{'创建新账号' if is_new else '更新现有账号'} unb={unb}, owner_id={owner_id}"
        )

        await db.refresh(account)

        processed_info = {"status": "success", "account_id": unb, "message": "扫码登录成功"}
        PROCESSED_WORKERS[sub_session_id] = processed_info
        PART_TIME_SESSIONS.pop(sub_session_id, None)

        try:
            settings = get_settings()
            client = get_http_client()
            endpoint = "start" if is_new else "restart"
            response = await client.post(
                f"{settings.websocket_service_url}/internal/accounts/{account.account_id}/{endpoint}",
                json={"cookie_value": cookies_str, "user_id": owner_id},
            )
            if response.get("success"):
                logger.info(f"共享扫码登录：账号 WebSocket 任务已{'启动' if is_new else '重启'} {account.account_id}")
            else:
                logger.warning(f"共享扫码登录：WebSocket 任务操作失败 {account.account_id}: {response.get('message')}")
        except Exception as ws_e:
            logger.error(f"共享扫码登录：调用 WebSocket 服务失败 {account.account_id}: {ws_e}")

    return processed_info
