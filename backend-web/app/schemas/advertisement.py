"""管理员分字段编辑广告的请求结构。"""
import json

from pydantic import BaseModel, ConfigDict


class AdvertisementAdminUpdate(BaseModel):
    """只接收可编辑字段；未提交的字段保留，显式空值可清空选填字段。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: str | None = None
    content: str | None = None
    link: str | None = None
    expire_date: str | None = None
    image_url: str | None = None
    ad_type: str | None = None
    status: str | None = None


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """检查 JSON 字段对，拒绝重复键被解析器静默覆盖。"""
    if len(pairs) != len({name for name, value in pairs}):
        raise ValueError("广告修改字段不能重复提交，每个字段只能传一个值")
    return dict(pairs)


def validate_unique_update_fields(body: bytes) -> None:
    """核对请求原文的单值字段；不修改已经通过模型验证的参数。"""
    json.loads(body, object_pairs_hook=_unique_fields)
