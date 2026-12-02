"""
定时发布规则访问校验。

功能：统一按已认证用户的作用域读取规则，供修改、选项和关联记录操作复用。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.query_conditions import not_deleted
from common.models.scheduled_publish_rule import ScheduledPublishRule


class ScheduledPublishRuleValidationError(ValueError):
    """定时发布规则业务校验错误。"""


async def get_accessible_rule(
    session: AsyncSession,
    owner_id: int | None,
    rule_id: int,
    action: str = "查看",
) -> ScheduledPublishRule:
    """读取作用域内的未删除规则，保留规则的真实所属用户。

    Args:
        session: 当前请求的数据库会话。
        owner_id: 已认证用户的作用域；管理员为 None，其他用户为本人ID。
        rule_id: 待读取的规则ID。
        action: 无权访问时展示的操作名称。
    Returns:
        可访问的规则对象。
    Raises:
        ScheduledPublishRuleValidationError: 规则不存在或超出访问作用域。
    """
    conditions = [
        ScheduledPublishRule.id == rule_id,
        not_deleted(ScheduledPublishRule),
    ]
    if owner_id is not None:
        conditions.append(ScheduledPublishRule.owner_id == owner_id)
    rule = (await session.execute(select(ScheduledPublishRule).where(*conditions))).scalar_one_or_none()
    if rule is None:
        raise ScheduledPublishRuleValidationError(f"定时发布规则不存在或无权{action}")
    return rule
