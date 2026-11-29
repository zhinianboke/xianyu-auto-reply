"""
Goofish 数据罗盘路由模块

提供 Goofish 商品搜索接口
"""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.deps import get_browser_search_user_id
from app.services.websocket_client import websocket_client
from common.schemas.browser_search import (
    COMPASS_SEARCH_TIMEOUT,
    MOBILE_COMPASS_TIMEOUT,
    CompassBrowserSearchRequest,
)
from common.schemas.common import ApiResponse
from common.utils.rate_limit_message import normalize_rate_limit_message

router = APIRouter(prefix="/compass/goofish", tags=["Goofish数据罗盘"])


class GoofishSearchRequest(BaseModel):
    """Goofish 搜索请求"""
    keyword: str = Field(..., description="搜索关键词")
    account_id: int = Field(..., description="使用的账号ID")
    start_page: int = Field(1, ge=1, le=50, description="起始页码")
    page: int | None = Field(None, ge=1, le=50, description="移动端传入的页码")
    pages: int = Field(1, ge=1, le=10, description="抓取页数")
    page_size: int = Field(20, ge=1, le=50, description="每页数量")
    fetch_detail: bool = Field(True, description="是否抓取商品详情")
    detail_limit: int = Field(20, ge=0, le=50, description="详情抓取数量限制")
    headless: bool = Field(True, description="是否使用无头模式")


@router.post("/search")
async def search_goofish(
    request: GoofishSearchRequest,
    http_request: Request,
    user_id: int = Depends(get_browser_search_user_id),
) -> ApiResponse:
    """使用指定账号执行实时搜索，账号归属由浏览器服务核对。"""
    params = request.model_dump(exclude={"page"})
    mobile = request.page is not None
    if mobile:
        if "start_page" not in request.model_fields_set:
            params["start_page"] = request.page
        if "fetch_detail" not in request.model_fields_set:
            params["fetch_detail"] = False
        if "page_size" not in request.model_fields_set:
            params["page_size"] = None
    payload = CompassBrowserSearchRequest(
        user_id=user_id,
        timeout_seconds=MOBILE_COMPASS_TIMEOUT if mobile else COMPASS_SEARCH_TIMEOUT,
        **params,
    )
    response = await websocket_client.search_compass(payload, http_request)
    if not response.success:
        message = normalize_rate_limit_message(response.message, response.code)
        data = response.data
        if isinstance(data, dict) and "error" in data:
            data = {**data, "error": message}
        return response.model_copy(update={"message": message, "data": data})

    items = [
        {**item, "detail_error": normalize_rate_limit_message(item["detail_error"])}
        if isinstance(item.get("detail_error"), str) else item
        for item in response.data["items"]
    ]
    total = response.data["total"]
    if mobile:
        items = [{**item, "image_url": item.get("image_url") or item.get("main_image")} for item in items]
        total_available = response.data.get("total_available")
        if items and isinstance(total_available, int):
            total = max(total, total_available)
    return response.model_copy(update={"data": {**response.data, "items": items, "total": total}})
