"""管理员站内信发送请求：接收用户与正文在服务端独立验证。"""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictStr

MAX_USER_ID = (1 << 63) - 1


class SiteMessageNotificationCreate(BaseModel):
    """发送给指定真实用户，不接受客户端已读状态、发送人或通知主键。"""

    model_config = ConfigDict(extra="forbid")
    recipient_id: Annotated[int, Field(strict=True, gt=0, le=MAX_USER_ID)]
    title: StrictStr
    content: StrictStr
