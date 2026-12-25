"""保存网页通知连接测试的进程内任务和结果，不持有请求数据库会话。"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from loguru import logger

from common.schemas.common import ApiResponse

_RESULT_TTL_SECONDS = 600
_MAX_ACTIVE = 32
_MAX_ACTIVE_PER_OWNER = 2
_MAX_JOBS = 256


@dataclass
class NotificationTestJob:
    """当前测试任务绑定的用户、渠道及实际发送结果。"""

    owner_id: int
    channel_id: int
    task: asyncio.Task[None] | None = None
    result: ApiResponse | None = None
    finished_at: float | None = None


_jobs: dict[str, NotificationTestJob] = {}


def _prune_finished_jobs() -> None:
    """回收超过保留时间的已完成任务，不影响当前发送。"""
    now = monotonic()
    for job_id, job in list(_jobs.items()):
        if job.finished_at is not None and now - job.finished_at >= _RESULT_TTL_SECONDS:
            _jobs.pop(job_id)


def _pending_result(job_id: str) -> ApiResponse:
    """返回已接收的任务标识，不把受理报告为发送成功。"""
    return ApiResponse(success=True, message="正在测试通知渠道", data={"job_id": job_id, "status": "pending"})


async def _run_test(job_id: str, job: NotificationTestJob, send: Callable[[], Awaitable[ApiResponse]]) -> None:
    """执行真实通知发送，并保存最终结果供任务归属用户读取。"""
    try:
        job.result = await send()
    except asyncio.CancelledError:
        logger.warning("通知连接测试已中断：job_id={}，channel_id={}", job_id, job.channel_id)
        job.result = ApiResponse(success=False, code=50301, message="通知测试已中断，发送结果未确认")
        raise
    except Exception:
        logger.exception("通知连接测试任务异常：job_id={}，channel_id={}", job_id, job.channel_id)
        job.result = ApiResponse(success=False, code=50001, message="通知测试失败，请检查服务端日志")
    finally:
        job.finished_at = monotonic()


def _start_notification_test(
    owner_id: int, channel_id: int, send: Callable[[], Awaitable[ApiResponse]],
) -> ApiResponse | tuple[str, NotificationTestJob]:
    """同一渠道不并发测试；达到记录上限时只回收最早完成的结果。"""
    _prune_finished_jobs()
    active_count = owner_count = 0
    for job in _jobs.values():
        if job.finished_at is None:
            active_count += 1
            if job.owner_id == owner_id:
                if job.channel_id == channel_id:
                    return ApiResponse(success=False, code=40901, message="该渠道已有测试正在执行，请等待结束后重试")
                owner_count += 1
    if active_count >= _MAX_ACTIVE or owner_count >= _MAX_ACTIVE_PER_OWNER:
        return ApiResponse(success=False, code=429, message="请求过于频繁，请稍后重试")
    if len(_jobs) >= _MAX_JOBS:
        completed = [(job.finished_at, job_id) for job_id, job in _jobs.items() if job.finished_at is not None]
        if not completed:
            return ApiResponse(success=False, code=429, message="请求过于频繁，请稍后重试")
        _jobs.pop(min(completed)[1])

    job_id = uuid4().hex
    job = NotificationTestJob(owner_id, channel_id)
    _jobs[job_id] = job
    job.task = asyncio.create_task(_run_test(job_id, job, send), name=f"notification-test:{job_id}")
    return job_id, job


async def submit_notification_test(
    owner_id: int, channel_id: int, send: Callable[[], Awaitable[ApiResponse]], *, background: bool,
) -> ApiResponse:
    """共用占位和执行器，旧客户端等待最终结果，网页立即收到受理状态。"""
    submission = _start_notification_test(owner_id, channel_id, send)
    if isinstance(submission, ApiResponse):
        return submission
    job_id, job = submission
    if background:
        return _pending_result(job_id)
    assert job.task is not None
    try:
        # 请求断开不取消正在发送的任务，也不提前释放该渠道的占用。
        await asyncio.shield(job.task)
    except asyncio.CancelledError:
        if not job.task.cancelled():
            raise
    return job.result if job.result is not None else ApiResponse(
        success=False, code=50301, message="通知测试已中断，发送结果未确认",
    )


def read_notification_test(owner_id: int, channel_id: int, job_id: str) -> ApiResponse:
    """校验用户及渠道匹配，返回待发送状态或最终结果。"""
    _prune_finished_jobs()
    job = _jobs.get(job_id)
    if job is None or (job.owner_id, job.channel_id) != (owner_id, channel_id):
        return ApiResponse(success=False, code=40401, message="通知测试记录不存在或已过期，发送结果未确认")
    return job.result if job.result is not None else _pending_result(job_id)


async def stop_notification_tests() -> None:
    """服务关闭时停止本进程的测试任务，不再发起后续重试。"""
    active = [job.task for job in _jobs.values() if job.task is not None and not job.task.done()]
    for task in active:
        task.cancel()
    if active:
        await asyncio.gather(*active, return_exceptions=True)
    _jobs.clear()
