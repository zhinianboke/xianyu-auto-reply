"""网页全量补单：调度已持久登记的任务，维护进度并保存最终业务结果。"""
from __future__ import annotations

import asyncio
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED
from sqlite3 import OperationalError as SQLiteOperationalError
from uuid import uuid4

from asyncmy.constants import CR, ER
from asyncmy.errors import InterfaceError as MySQLInterfaceError
from asyncmy.errors import OperationalError as MySQLOperationalError
from loguru import logger
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, DisconnectionError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.services.order_full_sync_store import (
    OrderFullSyncJob,
    claim_order_full_sync,
    read_order_full_sync,
    register_order_full_sync,
    save_order_full_sync,
)
from common.db.error_messages import get_public_database_error_message
from common.db.session import async_session_maker
from common.models.xy_account import XYAccount
from common.services.order_service import OrderService
from common.services.order_sync_result import (
    INACTIVE_ORDER_SYNC_STATUSES,
    OrderSyncAccount,
    OrderSyncResult,
)
from common.utils.async_cleanup import complete_before_cancellation

_UPDATE_INTERVAL = 5
_UPDATE_TIMEOUT = 10
_EXECUTION_TIMEOUT = 1800
_PROGRESS_RETRY_DELAYS = (0.5, 1)
_FINISH_RETRY_DELAYS = (0, 0.5, 1)
_workers: dict[OrderFullSyncJob, asyncio.Task[None]] = {}
_stopping = False


def start_order_full_sync_jobs() -> None:
    """允许当前 Backend-Web 生命周期登记和派发补单；不启动独立常驻调度器。"""
    global _stopping
    _stopping = False


async def start_order_full_sync(account_pk: int, owner_id: int, request_id: str, *, recover_only: bool = False) -> dict:
    """持久登记请求并派发执行，响应丢失重试时恢复同一任务。"""
    return await complete_before_cancellation(
        _register_and_dispatch(account_pk, owner_id, request_id, recover_only=recover_only),
        operation=f"登记全量订单同步 {request_id}",
    )


async def _register_and_dispatch(account_pk: int, owner_id: int, request_id: str, *, recover_only: bool) -> dict:
    """在回执提交成功后派发任务；同一请求可恢复已登记但未领取的任务。"""
    if _stopping:
        raise RuntimeError("全量订单同步服务正在关闭")
    async with asyncio.timeout(_UPDATE_TIMEOUT):
        state = await register_order_full_sync(account_pk, owner_id, request_id, recover_only=recover_only)
    if state["state"] == "queued":
        _dispatch_order_full_sync(OrderFullSyncJob(account_pk, owner_id, state["task_id"]))
    return state


def _dispatch_order_full_sync(job: OrderFullSyncJob) -> None:
    """同一账号和归属的任务在本进程只派发一次，数据库领取负责跨进程去重。"""
    if _stopping:
        raise RuntimeError("全量订单同步服务正在关闭")
    previous = _workers.get(job)
    if previous is not None and not previous.done():
        return
    worker = asyncio.create_task(_claim_and_run(job), name=f"order-full-sync:{job.account_pk}:{job.task_id}")
    _workers[job] = worker
    worker.add_done_callback(lambda task: _worker_finished(job, task))


def _worker_finished(job: OrderFullSyncJob, worker: asyncio.Task[None]) -> None:
    """仅移除本次执行器的引用，并记录未处理的执行异常。"""
    if _workers.get(job) is worker:
        _workers.pop(job)
    if not worker.cancelled() and (exc := worker.exception()) is not None:
        logger.opt(exception=exc).error("全量订单同步执行器异常：account_pk={} task_id={}", job.account_pk, job.task_id)


async def _claim_and_run(job: OrderFullSyncJob) -> None:
    """领取后才执行业务；关闭期间只为已领取的任务保存中断结果。"""
    claim = uuid4().hex
    try:
        claimed = await complete_before_cancellation(
            _confirm_claim(job, claim), operation=f"确认全量订单同步领取 {job.task_id}",
        )
    except asyncio.CancelledError:
        await complete_before_cancellation(
            _save_cancelled_claim(job, claim), operation=f"收尾已取消的补单领取 {job.task_id}",
        )
        raise
    if claimed:
        await run_order_full_sync(job, claim)


async def _confirm_claim(job: OrderFullSyncJob, claim: str) -> bool:
    """数据库提交结果未知时，使用相同领取号复查一次。"""
    for attempt in (1, 2):
        try:
            return await asyncio.wait_for(claim_order_full_sync(job, claim), _UPDATE_TIMEOUT)
        except Exception:
            logger.exception("领取全量订单同步失败：account_pk={} task_id={}", job.account_pk, job.task_id)
            if attempt == 2:
                raise


async def stop_order_full_sync_jobs() -> None:
    """应用关闭时取消并等待本进程任务收尾，然后由生命周期关闭数据库。"""
    global _stopping
    _stopping = True
    workers = tuple(_workers.values())
    for worker in workers:
        worker.cancel()
    if workers:
        await asyncio.gather(*workers, return_exceptions=True)


async def get_order_full_sync(account_pk: int, owner_id: int, task_id: str) -> dict | None:
    """按账号和归属读取持久结果，并重新派发尚未领取且有效的任务。"""
    job = OrderFullSyncJob(account_pk, owner_id, task_id)
    async with asyncio.timeout(_UPDATE_TIMEOUT):
        state = await read_order_full_sync(job)
    if state is not None and state["state"] == "queued" and not _stopping:
        _dispatch_order_full_sync(job)
    return state


async def _report_job_progress(job: OrderFullSyncJob, claim: str, progress: OrderSyncResult) -> None:
    """周期性持久化进度；持续无法续租或明确失去租约时停止业务。"""
    while True:
        await _renew_job_progress(job, claim, progress)
        await asyncio.sleep(_UPDATE_INTERVAL)


def _is_retryable_progress_error(exc: Exception) -> bool:
    """只重试数据库连接波动、超时和锁竞争，不重试 SQL 或业务错误。"""
    if isinstance(exc, (ConnectionError, TimeoutError, PoolTimeoutError, DisconnectionError)) or (
        isinstance(exc, DBAPIError) and exc.connection_invalidated
    ):
        return True
    original = exc.orig if isinstance(exc, DBAPIError) else exc
    if isinstance(original, SQLiteOperationalError):
        code = getattr(original, "sqlite_errorcode", None)
        # 扩展错误码的低八位仍是 SQLite 主错误码。
        return isinstance(code, int) and (code & 0xFF) in (SQLITE_BUSY, SQLITE_LOCKED)
    if isinstance(original, (MySQLOperationalError, MySQLInterfaceError)) and original.args:
        return original.args[0] in (
            CR.CR_CONNECTION_ERROR, CR.CR_CONN_HOST_ERROR, CR.CR_UNKNOWN_HOST,
            CR.CR_SERVER_GONE_ERROR, CR.CR_SERVER_LOST, CR.CR_SERVER_LOST_EXTENDED,
            ER.LOCK_WAIT_TIMEOUT, ER.LOCK_DEADLOCK,
        )
    return isinstance(original, (ConnectionError, TimeoutError))


async def _renew_job_progress(job: OrderFullSyncJob, claim: str, progress: OrderSyncResult) -> None:
    """用同一领取号有限重试进度写入，每次仍由数据库校验租约是否有效。"""
    for attempt, delay in enumerate((0, *_PROGRESS_RETRY_DELAYS)):
        if delay:
            await asyncio.sleep(delay)
        try:
            renewed = await asyncio.wait_for(
                save_order_full_sync(job, claim, progress, finished=False), _UPDATE_TIMEOUT,
            )
        except Exception as exc:
            if attempt == len(_PROGRESS_RETRY_DELAYS) or not _is_retryable_progress_error(exc):
                raise
            logger.opt(exception=exc).warning(
                "全量订单同步进度写入遇到瞬时故障，将重试：task_id={} attempt={}", job.task_id, attempt + 1,
            )
            continue
        if not renewed:
            raise RuntimeError("全量订单同步执行租约已失效")
        return


async def _sync_account(job: OrderFullSyncJob, progress: OrderSyncResult) -> None:
    """用独立会话重新校验账号归属和启用状态，再执行订单全量拉取。"""
    async with async_session_maker() as session:
        row = await session.execute(
            select(XYAccount.account_id, XYAccount.owner_id, XYAccount.cookie, XYAccount.status)
            .where(XYAccount.id == job.account_pk, XYAccount.owner_id == job.owner_id)
        )
        account = row.one_or_none()
        if account is None or account.status in INACTIVE_ORDER_SYNC_STATUSES:
            progress.errors.append("账号不存在、未启用或已移出当前用户")
            return
        snapshot = OrderSyncAccount(account.account_id, account.owner_id, account.cookie)
        await session.rollback()
        await OrderService(session).fetch_xianyu_orders(snapshot, force_full_scan=True, progress=progress)


async def _finish_job(
    job: OrderFullSyncJob, claim: str, progress: OrderSyncResult,
    work: asyncio.Task[None], reporter: asyncio.Task[None], stop_reason: str,
) -> None:
    """收尾后按业务协程真实结局保存结果，避免把已完成的补单记为中断。"""
    for task in (work, reporter):
        if not task.done():
            task.cancel()
    await asyncio.gather(work, reporter, return_exceptions=True)
    reporter_error = None if reporter.cancelled() else reporter.exception()
    if reporter_error is not None:
        logger.opt(exception=reporter_error).error("全量订单同步进度写入失败：task_id={}", job.task_id)
    if work.cancelled():
        message = get_public_database_error_message(reporter_error) if reporter_error is not None else None
        progress.errors.append(message or stop_reason)
    elif (error := work.exception()) is not None:
        logger.opt(exception=error).error("全量订单同步业务异常：task_id={}", job.task_id)
        progress.errors.append(get_public_database_error_message(error) or "订单同步中断，请稍后重试")
    await _save_final_result(job, claim, progress)


async def _save_cancelled_claim(job: OrderFullSyncJob, claim: str) -> None:
    """任务尚未执行业务；仅结清本协程确认或可能已提交的领取。"""
    progress = OrderSyncResult(errors=["服务关闭，本次订单同步未开始执行"])
    await _save_final_result(job, claim, progress, require_claim=False)


async def _save_final_result(
    job: OrderFullSyncJob, claim: str, progress: OrderSyncResult, *, require_claim: bool = True,
) -> None:
    """重试写回同一终态，未知提交不会启动新的补单。"""
    for delay in _FINISH_RETRY_DELAYS:
        if delay:
            await asyncio.sleep(delay)
        try:
            saved = await asyncio.wait_for(save_order_full_sync(job, claim, progress, finished=True), _UPDATE_TIMEOUT)
        except Exception:  # noqa: BLE001 - 条件更新可重放，结果未知也可安全重试。
            logger.exception("保存全量订单同步结果失败：account_pk={} task_id={}", job.account_pk, job.task_id)
            continue
        if not saved:
            if require_claim:
                raise RuntimeError("失去全量补单记录的写入权限")
            return
        logger.info("全量订单同步结果已保存：account_pk={} task_id={} 计数={}", job.account_pk, job.task_id, progress.as_dict())
        return
    raise RuntimeError("全量补单业务已结束，最终结果写入未确认")


async def run_order_full_sync(job: OrderFullSyncJob, claim: str) -> None:
    """执行已领取任务并记录成功、部分成功或失败；异常停止时不重新补单。"""
    progress = OrderSyncResult()
    logger.info("开始全量订单同步：task_id={} account_pk={}", job.task_id, job.account_pk)
    work = asyncio.create_task(_sync_account(job, progress))
    reporter = asyncio.create_task(_report_job_progress(job, claim, progress))
    stop_reason = "订单同步中断，请稍后重试"
    try:
        done, _ = await asyncio.wait(
            (work, reporter), timeout=_EXECUTION_TIMEOUT, return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            stop_reason = "订单同步超过执行时限，已停止未完成的同步"
    except asyncio.CancelledError:
        stop_reason = "服务关闭，本次订单同步已中断"
        raise
    finally:
        await complete_before_cancellation(
            _finish_job(job, claim, progress, work, reporter, stop_reason),
            operation=f"完成全量订单同步 {job.task_id}",
        )
