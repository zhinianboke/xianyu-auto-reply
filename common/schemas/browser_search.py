"""浏览器搜索内部 HTTP 请求和各端的等待时限。"""
from __future__ import annotations

from pydantic import BaseModel, Field

INTERACTIVE_SEARCH_TIMEOUT = 75
COMPASS_SEARCH_TIMEOUT = 270
MOBILE_COMPASS_TIMEOUT = 22


class ItemBrowserSearchRequest(BaseModel):
    """使用调用用户的闲鱼账号搜索单页商品。"""

    user_id: int = Field(gt=0)
    keyword: str
    page: int = Field(1, ge=1)


class CompassBrowserSearchRequest(BaseModel):
    """实时搜索传账号主键，采集任务传归属于任务用户的账号标识。"""

    user_id: int = Field(gt=0)
    account_id: int | str
    keyword: str
    start_page: int = Field(1, ge=1, le=50)
    pages: int = Field(1, ge=1, le=10)
    page_size: int | None = Field(20, ge=1, le=50)
    fetch_detail: bool = True
    detail_limit: int = Field(20, ge=0, le=50)
    headless: bool | None = None
    timeout_seconds: int = Field(COMPASS_SEARCH_TIMEOUT, ge=1, le=COMPASS_SEARCH_TIMEOUT)
