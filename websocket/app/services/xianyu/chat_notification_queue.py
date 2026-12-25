"""有界调度聊天通知，让 WebSocket 消息处理不等待渠道发送。"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from contextvars import Context
from dataclasses import dataclass

from loguru import logger

_MAX_ACTIVE_ACCOUNTS = 8
_MAX_ACCOUNT_JOBS = 64
_MAX_TOTAL_JOBS = 1024
_SHUTDOWN_GRACE_SECONDS = 5


@dataclass(frozen=True, slots=True)
class _ChatNotification:
    """保存通知上下文和发送入口，不捕获 WebSocket 连接。"""

    account_id: str
    chat_id: str
    send: Callable[[], Awaitable[None]]


class ChatNotificationQueue:
    """单进程内队列；同一账号按受理顺序发送，不同账号有限并发。"""

    def __init__(self) -> None:
        """初始化容量计数，应用启动前不创建任务。"""
        self._waiting: dict[str, deque[_ChatNotification]] = {}
        self._active: dict[str, asyncio.Task[None]] = {}
        self._total = 0
        self._accepting = True
        self._drained: asyncio.Event | None = None

    def open(self) -> None:
        """在应用生命周期开始时开放受理。"""
        self._accepting = True

    def submit(self, account_id: str, chat_id: str, send: Callable[[], Awaitable[None]]) -> bool:
        """尝试受理单条通知；停止或已满时拒绝并记录，不等待可用槽位。"""
        waiting = self._waiting.get(account_id)
        account_jobs = len(waiting or ()) + int(account_id in self._active)
        if not self._accepting or self._total >= _MAX_TOTAL_JOBS or account_jobs >= _MAX_ACCOUNT_JOBS:
            reason = "通知队列已满" if self._accepting else "通知队列正在关闭"
            logger.error("聊天通知未发送：账号={} 会话={} 原因={}", account_id, chat_id, reason)
            return False

        self._waiting.setdefault(account_id, deque()).append(_ChatNotification(account_id, chat_id, send))
        self._total += 1
        self._dispatch()
        return True

    def _dispatch(self) -> None:
        """优先从等待队首选择空闲账号，避免单个慢账号占满并发槽。"""
        while len(self._active) < _MAX_ACTIVE_ACCOUNTS:
            account_id = next((key for key in self._waiting if key not in self._active), None)
            if account_id is None:
                return
            waiting = self._waiting.pop(account_id)
            notification = waiting.popleft()
            if waiting:
                self._waiting[account_id] = waiting
            task = asyncio.create_task(
                notification.send(), name=f"chat-notification:{account_id}", context=Context(),
            )
            self._active[account_id] = task
            task.add_done_callback(
                lambda done, item=notification: self._finish(item, done), context=Context(),
            )

    def _finish(self, item: _ChatNotification, task: asyncio.Task[None]) -> None:
        """记录取消或异常并释放槽位；受理不代表成功。"""
        self._active.pop(item.account_id)
        self._total -= 1
        if task.cancelled():
            logger.warning("聊天通知执行中断，发送结果未确认：账号={} 会话={}", item.account_id, item.chat_id)
        elif (exc := task.exception()) is not None:
            logger.opt(exception=exc).error("聊天通知执行异常：账号={} 会话={}", item.account_id, item.chat_id)

        if self._total == 0 and self._drained is not None:
            self._drained.set()
        self._dispatch()

    async def close(self) -> None:
        """停止受理并短暂排空；超时后取消发送、记录未处理通知并等待回收。"""
        self._accepting = False
        if not self._total:
            return
        self._drained = asyncio.Event()
        try:
            await asyncio.wait_for(self._drained.wait(), _SHUTDOWN_GRACE_SECONDS)
        except (TimeoutError, asyncio.CancelledError):
            waiting_jobs = self._waiting
            self._waiting = {}
            for waiting in waiting_jobs.values():
                self._total -= len(waiting)
                for item in waiting:
                    logger.error("聊天通知未发送：账号={} 会话={} 原因=服务关闭", item.account_id, item.chat_id)
            active = tuple(self._active.values())
            for task in active:
                task.cancel()
            if active:
                await asyncio.gather(*active, return_exceptions=True)
        finally:
            self._drained = None


chat_notification_queue = ChatNotificationQueue()
