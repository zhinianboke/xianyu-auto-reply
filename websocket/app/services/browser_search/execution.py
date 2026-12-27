"""校验账号归属并在 WebSocket 进程中执行商品搜索。"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request
from loguru import logger
from sqlalchemy import func, select

from app.services.browser_search.compass import GoofishCompassService
from app.services.browser_search.compass_detail import GoofishCompassConfig
from app.services.browser_search.parser import ItemParser
from common.db.session import async_session_maker
from common.models.user import User, UserStatus
from common.models.xy_account import XYAccount
from common.schemas.browser_search import CompassBrowserSearchRequest, ItemBrowserSearchRequest
from common.schemas.common import ApiResponse
from common.utils.auth_scope import is_admin_user
from common.utils.request_disconnect import run_until_disconnected

_search_slots = asyncio.Semaphore(2)


async def search_items(payload: ItemBrowserSearchRequest) -> dict[str, Any]:
    """从调用者名下选择可用账号，并执行旧版单页商品搜索。"""
    if not payload.keyword.strip():
        raise HTTPException(400, "关键词不能为空")
    async with async_session_maker() as session:
        cookie_length = (
            func.length(XYAccount.cookie)
            if session.get_bind().dialect.name == "sqlite"
            else func.char_length(XYAccount.cookie)
        )
        result = await session.execute(
            select(XYAccount.cookie)
            .where(
                XYAccount.owner_id == payload.user_id,
                XYAccount.status == "active",
                cookie_length > 50,
            )
            .order_by(XYAccount.id)
            .limit(1)
        )
        cookie = result.scalar_one_or_none()
    if cookie is None:
        raise HTTPException(404, "当前用户没有可用于商品搜索的闲鱼账号，请先登录")
    service = GoofishCompassService(cookie_value=cookie)
    result = await service.search(
        keyword=payload.keyword, start_page=payload.page, page_size=None, fetch_detail=False,
    )
    if not result.get("error"):
        result["items"] = ItemParser.sort_by_want_count(result["items"])
    return result


async def search_compass(payload: CompassBrowserSearchRequest) -> dict[str, Any]:
    """核对实时搜索或采集账号，再向闲鱼请求商品和详情。"""
    if not payload.keyword.strip():
        raise HTTPException(400, "关键词不能为空")
    async with async_session_maker() as session:
        if isinstance(payload.account_id, int):
            account = await session.get(XYAccount, payload.account_id)
            if account and account.owner_id != payload.user_id:
                caller = await session.get(User, payload.user_id)
                if not caller or caller.status != UserStatus.ACTIVE or not is_admin_user(caller):
                    raise HTTPException(403, "无权使用该账号")
        else:
            result = await session.execute(
                select(XYAccount).where(
                    XYAccount.account_id == payload.account_id,
                    XYAccount.owner_id == payload.user_id,
                )
            )
            account = result.scalar_one_or_none()
        if account is None:
            message = "账号不存在" if isinstance(payload.account_id, int) else "采集账号不存在或不属于任务用户"
            raise HTTPException(404, message)
        if not account.cookie:
            raise HTTPException(400, "账号 Cookie 为空，请先登录")
        cookie = account.cookie
        headless = not account.show_browser if payload.headless is None else payload.headless

    service = GoofishCompassService(cookie_value=cookie, config=GoofishCompassConfig(headless=headless))
    return await service.search(
        keyword=payload.keyword,
        start_page=payload.start_page,
        pages=payload.pages,
        page_size=payload.page_size,
        fetch_detail=payload.fetch_detail,
        detail_limit=payload.detail_limit,
    )


async def run_search(
    request: Request,
    search: Callable[[], Awaitable[dict[str, Any]]],
    timeout: int,
) -> ApiResponse:
    """限制浏览器并发和执行时长，调用方断开后取消搜索并等待资源关闭。"""
    async def execute() -> dict[str, Any]:
        async with asyncio.timeout(timeout):
            async with _search_slots:
                return await search()

    try:
        result = await run_until_disconnected(request, execute)
        if result is None:
            logger.info("搜索调用方已断开，正在释放浏览器资源，路径 {}", request.url.path)
            return ApiResponse(success=False, code=499, message="搜索请求已断开")
        if error := result.get("error"):
            logger.warning("浏览器搜索失败，路径 {}，原因 {}", request.url.path, error)
            return ApiResponse(success=False, code=40001, message=str(error), data=result)
        return ApiResponse(success=True, message="搜索成功", data=result)
    except TimeoutError:
        logger.warning("浏览器搜索超时，路径 {}", request.url.path)
        return ApiResponse(success=False, code=504, message="闲鱼商品搜索超时，请稍后重试")
