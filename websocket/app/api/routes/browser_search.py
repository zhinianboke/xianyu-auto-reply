"""接收 Backend-Web 发来的内部商品搜索和数据罗盘请求。"""
from fastapi import APIRouter, Depends, Request

from app.api.deps import require_internal_auth
from app.services.browser_search.execution import run_search, search_compass, search_items
from common.schemas.browser_search import (
    INTERACTIVE_SEARCH_TIMEOUT,
    CompassBrowserSearchRequest,
    ItemBrowserSearchRequest,
)
from common.schemas.common import ApiResponse

router = APIRouter(
    prefix="/internal/browser-search",
    tags=["internal"],
    dependencies=[Depends(require_internal_auth)],
)


@router.post("/items")
async def items(payload: ItemBrowserSearchRequest, request: Request) -> ApiResponse:
    """执行调用用户的单页商品搜索。"""
    return await run_search(request, lambda: search_items(payload), INTERACTIVE_SEARCH_TIMEOUT)


@router.post("/compass")
async def compass(payload: CompassBrowserSearchRequest, request: Request) -> ApiResponse:
    """执行数据罗盘实时搜索或采集任务的搜索。"""
    return await run_search(request, lambda: search_compass(payload), payload.timeout_seconds)
