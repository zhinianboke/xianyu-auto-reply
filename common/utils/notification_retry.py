"""通知渠道共用的发送超时与有限重试策略。"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from loguru import logger

NOTIFICATION_TIMEOUT_SECONDS = 50
NOTIFICATION_MAX_RETRIES = 5
_RETRY_CHECK_TIMEOUT_SECONDS = 5
NotificationRetryCheck = Callable[[], Awaitable[bool]]
_retry_check: ContextVar[NotificationRetryCheck | None] = ContextVar("notification_retry_check", default=None)


@contextmanager
def notification_retry_scope(check: NotificationRetryCheck | None) -> Iterator[None]:
    """为单次分发绑定重试校验，退出后恢复调用方原有设置。"""
    token = _retry_check.set(check)
    try:
        yield
    finally:
        _retry_check.reset(token)


async def _check_retry_allowed(channel: str, check: NotificationRetryCheck) -> bool:
    """限定重试校验的等待时间；超时不发送，外部取消继续向上传播。"""
    try:
        async with asyncio.timeout(_RETRY_CHECK_TIMEOUT_SECONDS):
            return await check()
    except TimeoutError:
        logger.warning("通知重试校验超时：渠道={}，已停止重试", channel)
        return False


async def retry_notification(channel: str, send_once: Callable[[], Awaitable[bool]]) -> bool:
    """首次发送失败后最多再尝试五次；成功立即结束，异常与取消由调用方处理。"""
    check = _retry_check.get()
    for attempt in range(NOTIFICATION_MAX_RETRIES + 1):
        if attempt and check is not None:
            if not await _check_retry_allowed(channel, check):
                logger.warning("通知重试已停止：渠道={}，发送条件已失效或未确认", channel)
                return False
        if await send_once():
            return True
        if attempt < NOTIFICATION_MAX_RETRIES:
            delay = min(2**attempt, 10)
            logger.warning("通知发送未成功：渠道={}，{} 秒后进行第 {}/{} 次重试",
                           channel, delay, attempt + 1, NOTIFICATION_MAX_RETRIES)
            await asyncio.sleep(delay)
    return False
