"""
商品搜索路由

提供闲鱼商品搜索接口
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api import deps
from app.services.websocket_client import websocket_client
from common.schemas.browser_search import ItemBrowserSearchRequest
from common.schemas.common import ApiResponse
from common.utils.rate_limit_message import normalize_rate_limit_message

router = APIRouter(prefix="/search", tags=["商品搜索"])
legacy_items_router = APIRouter(prefix="/items", tags=["items"])


class ItemSearchRequest(BaseModel):
    """商品搜索请求"""
    keyword: str = Field(..., min_length=1, max_length=100, description="搜索关键词")
    page: int = Field(default=1, ge=1, description="页码")
    page_size: int = Field(default=20, ge=1, le=100, description="每页数量")


@router.post("/items")
async def search_items(
    request: ItemSearchRequest,
    http_request: Request,
    user_id: int = Depends(deps.get_browser_search_user_id),
) -> ApiResponse:
    """使用登录用户的闲鱼账号搜索商品，返回现有分页字段。"""
    result = await websocket_client.search_items(
        ItemBrowserSearchRequest(user_id=user_id, keyword=request.keyword, page=request.page),
        http_request,
    )
    if not result.success:
        return ApiResponse(
            success=False, code=result.code,
            message=normalize_rate_limit_message(result.message, result.code),
        )
    return ApiResponse(
        success=True,
        message="搜索成功",
        data={
            "items": result.data["items"],
            "total": result.data["total"],
            "page": request.page,
            "page_size": request.page_size,
        },
    )


class LegacyItemSearchRequest(BaseModel):
    """旧版商品搜索页请求。"""

    keyword: str
    page: int = 1
    page_size: int = 20


@legacy_items_router.post("/search", operation_id="search_items_api_v1_items_search_post")
async def search_legacy_items(
    request: LegacyItemSearchRequest,
    http_request: Request,
    user_id: int = Depends(deps.get_browser_search_user_id),
) -> dict:
    """委托搜索并返回旧版商品搜索页使用的列表结构。"""
    result = await websocket_client.search_items(
        ItemBrowserSearchRequest(user_id=user_id, keyword=request.keyword, page=max(1, request.page)),
        http_request,
    )
    if not result.success:
        return {
            "success": False, "data": [],
            "error": normalize_rate_limit_message(result.message, result.code),
        }
    return {"success": True, "data": result.data["items"], "total": result.data["total"]}
