"""订单同步限时租约：续期失败时停止同步，避免无锁重复执行。"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

from loguru import logger

from common.db.redis_client import DistributedLock
from common.utils.async_cleanup import complete_before_cancellation

_T = TypeVar("_T")
_LEASE_SECONDS = 180
_RENEW_INTERVAL = 30
_REDIS_OPERATION_TIMEOUT = 10


class OrderSyncLockError(Exception):
    """订单同步未能取得或继续持有账号租约。"""

    def __init__(self, message: str, *, lease_lost: bool = False):
        """记录错误说明及是否在运行中丢失租约。"""
        super().__init__(message)
        self.lease_lost = lease_lost


async def _renew_order_lease(lock: DistributedLock) -> None:
    """定时续期 lock，Redis 不可用或租约丢失时抛出明确的业务错误。"""
    while True:
        await asyncio.sleep(_RENEW_INTERVAL)
        try:
            renewed = await asyncio.wait_for(lock.extend(), timeout=_REDIS_OPERATION_TIMEOUT)
        except Exception:  # noqa: BLE001 - 任何续期故障都要停止同步。
            logger.exception("续期订单同步租约异常：{}", lock.lock_name)
            renewed = False
        if not renewed:
            raise OrderSyncLockError("订单同步锁已失效，本次同步已停止，请稍后重试", lease_lost=True)


async def _stop_and_release(account_id: str, lock: DistributedLock, tasks: list[asyncio.Future]) -> None:
    """停止业务和续期任务后安全释放本账号租约。"""
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    if lock.is_locked:
        try:
            await asyncio.wait_for(lock.release(), timeout=_REDIS_OPERATION_TIMEOUT)
        except Exception:  # noqa: BLE001 - 锁释放失败由 Redis 到期兜底。
            logger.exception("释放订单同步租约失败，等待租约到期：account_id={}", account_id)


async def run_with_order_sync_lock(account_id: str, operation: Callable[[], Awaitable[_T]]) -> _T:
    """持有 account_id 的 Redis 锁执行 operation；返回结果，失败不降级为无锁执行。"""
    lock = DistributedLock(f"order_sync:{account_id}", expire=_LEASE_SECONDS)
    tasks: list[asyncio.Future] = []
    try:
        try:
            acquired = await asyncio.wait_for(
                lock.acquire(blocking=True, timeout=8), timeout=_REDIS_OPERATION_TIMEOUT,
            )
        except Exception as exc:
            logger.exception("获取订单同步租约失败：account_id={}", account_id)
            raise OrderSyncLockError("订单同步服务暂时不可用，请稍后重试") from exc
        if not acquired:
            raise OrderSyncLockError("该账号正在同步订单，请稍后重试")

        work = asyncio.ensure_future(operation())
        renewal = asyncio.create_task(_renew_order_lease(lock))
        tasks.extend((work, renewal))
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if renewal in done:
            renewal.result()
        return work.result()
    finally:
        await complete_before_cancellation(
            _stop_and_release(account_id, lock, tasks), operation=f"结束订单同步：{account_id}",
        )
