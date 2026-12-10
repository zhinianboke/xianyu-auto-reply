"""站内信模板请求模型：仅接受标题与正文，禁止客户端指定归属或删除状态。"""
from pydantic import BaseModel, ConfigDict, StrictStr


class SiteMessageTemplateRequest(BaseModel):
    """新增和修改的完整模板数据；字段长度及空白校验由共用 service 执行。"""

    model_config = ConfigDict(extra="forbid")
    title: StrictStr
    content: StrictStr
