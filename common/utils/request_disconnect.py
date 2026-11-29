"""在 HTTP 调用方断开后取消正在处理的操作。"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

from starlette.requests import Request

from common.utils.async_cleanup import complete_before_cancellation

Result = TypeVar("Result")


async def _wait_for_disconnect(request: Request) -> None:
    """请求体已读取后，等待 ASGI 服务端报告连接断开。"""
    while (await request.receive())["type"] != "http.disconnect":
        continue


async def run_until_disconnected(request: Request, operation: Callable[[], Awaitable[Result]]) -> Result | None:
    """执行操作并返回结果。连接先断开时取消操作、等待收尾并返回 None。"""
    async def execute() -> Result:
        return await operation()

    work = asyncio.create_task(execute())
    disconnect = asyncio.create_task(_wait_for_disconnect(request))

    async def drain() -> None:
        await asyncio.gather(work, disconnect, return_exceptions=True)

    try:
        done, _ = await asyncio.wait((work, disconnect), return_when=asyncio.FIRST_COMPLETED)
        if work in done:
            return work.result()
        disconnect.result()
        return None
    finally:
        work.cancel()
        disconnect.cancel()
        await complete_before_cancellation(drain(), operation="释放 HTTP 请求占用的资源")
