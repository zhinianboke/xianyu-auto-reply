"""批量发送站内信的参数校验，保留数据库用户主键的整数精度。"""
from __future__ import annotations

import re
from typing import Annotated
from uuid import UUID

from pydantic import UUID4, BaseModel, BeforeValidator, ConfigDict, Field

from app.schemas.site_message_notification import MAX_USER_ID

MAX_SITE_MESSAGE_DELIVERIES = 10_000


def _normalize_recipient_id(value: object) -> object:
    """接受十进制字符串或整数，拒绝非规范字符串及超出数据库范围的值。"""
    if isinstance(value, str):
        if not re.fullmatch(r"[1-9][0-9]{0,18}", value):
            raise ValueError("通知用户标识格式不正确")
        return int(value)
    return value


RecipientId = Annotated[int, Field(strict=True, gt=0, le=MAX_USER_ID), BeforeValidator(_normalize_recipient_id)]


class SiteMessageBatchRequest(BaseModel):
    """仅接收勾选的模板、用户及重试标识，正文和发送人均由服务端确定。"""

    model_config = ConfigDict(extra="forbid")
    request_id: UUID4
    template_ids: list[UUID] = Field(min_length=1, max_length=MAX_SITE_MESSAGE_DELIVERIES)
    recipient_ids: list[RecipientId] = Field(min_length=1, max_length=MAX_SITE_MESSAGE_DELIVERIES)
