"""管理同一闲鱼账号的 LWP 请求回执及其 WebSocket 生命周期。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from loguru import logger

_RESPONSE_RETENTION_SECONDS = 60.0


@dataclass
class _PendingResponse:
    """已登记回执所属的连接、等待对象和过期计时器。"""

    websocket: object
    future: asyncio.Future
    expiry: asyncio.TimerHandle


class LwpResponses:
    """按 mid 匹配真实回执，发送结束、断线或无人消费时释放登记。"""

    def __init__(self, account_id: str) -> None:
        self._account_id = account_id
        self._pending: dict[str, _PendingResponse] = {}

    def register(self, websocket: object, mid: str, timeout: float = 0) -> asyncio.Future:
        """发送前登记请求，返回供调用方等待的回执对象。"""
        if mid in self._pending:
            raise ValueError(f"闲鱼 WebSocket 请求 mid 重复: {mid}")

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        expiry = loop.call_later(max(_RESPONSE_RETENTION_SECONDS, timeout), self._expire, mid, future)
        self._pending[mid] = _PendingResponse(websocket, future, expiry)
        future.add_done_callback(lambda completed: self._remove(mid, completed))
        return future

    def _remove(self, mid: str | None, future: asyncio.Future) -> bool:
        """移除对应本次请求的登记，返回该登记是否仍然存在。"""
        entry = self._pending.get(mid) if mid else None
        if entry is None or entry.future is not future:
            return False
        self._pending.pop(mid)
        entry.expiry.cancel()
        return True

    def _expire(self, mid: str, future: asyncio.Future) -> None:
        """清理长期未收到回执的请求，保留超时结果供调用方读取。"""
        if self._remove(mid, future) and not future.done():
            logger.warning("【{}】闲鱼 WebSocket 回执等待超时: mid={}", self._account_id, mid)
            self._set_error(future, TimeoutError("等待闲鱼 WebSocket 回执超时"))

    @staticmethod
    def _set_error(future: asyncio.Future, error: Exception) -> None:
        """唤醒等待方，同时处理发送方选择不读取回执的情况。"""
        future.set_exception(error)
        future.exception()

    def discard(self, future: asyncio.Future | None, mid: str | None) -> None:
        """发送失败或等待被取消后，释放本次请求的等待对象。"""
        if future is not None:
            self._remove(mid, future)
            if not future.done():
                future.cancel()

    async def wait(self, future: asyncio.Future, mid: str | None, timeout: float) -> dict:
        """返回原始回执，超时、断线及取消时都清理对应的 mid。"""
        entry = self._pending.get(mid) if mid else None
        if entry is not None and entry.future is future:
            # 有调用方消费回执时，按调用方的实际超时等待。
            entry.expiry.cancel()
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self.discard(future, mid)

    def dispatch(self, websocket: object, message: object) -> bool:
        """分派当前连接的回执，返回是否匹配已登记的请求。"""
        if not isinstance(message, dict):
            return False
        body = message.get("body")
        if isinstance(body, dict) and "syncPushPackage" in body:
            return False
        headers = message.get("headers")
        raw_mid = headers.get("mid") if isinstance(headers, dict) else None
        if not isinstance(raw_mid, str) and type(raw_mid) is not int:
            return False
        mid = str(raw_mid)
        entry = self._pending.get(mid)
        if entry is None or entry.websocket is not websocket:
            return False
        self._remove(mid, entry.future)
        if not entry.future.done():
            entry.future.set_result(message)
        return True

    def close(self, websocket: object) -> None:
        """连接退出时唤醒本连接的等待方，保留其它连接的登记。"""
        for mid, entry in list(self._pending.items()):
            if entry.websocket is websocket:
                self._remove(mid, entry.future)
                if not entry.future.done():
                    self._set_error(entry.future, ConnectionError("闲鱼 WebSocket 已断开，未收到回执"))
