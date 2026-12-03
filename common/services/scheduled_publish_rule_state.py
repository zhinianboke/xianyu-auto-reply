"""
定时发布规则运行状态读取。

功能：执行账号任务前锁定并重新读取有效规则，避免使用本轮扫描中已删除的规则快照。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.query_conditions import not_deleted
from common.models.scheduled_publish_rule import ScheduledPublishRule


async def get_active_publish_rule(
    session: AsyncSession, rule_id: int, owner_id: int,
) -> ScheduledPublishRule | None:
    """加锁读取仍可执行的规则。

    Args:
        session: 当前账号任务的数据库会话。
        rule_id: 本轮扫描读取的规则ID。
        owner_id: 规则的真实所属用户ID。
    Returns:
        当前启用且未删除的规则；已停用、删除或不存在时返回 None。
    """
    return (await session.execute(
        select(ScheduledPublishRule).where(
            ScheduledPublishRule.id == rule_id,
            ScheduledPublishRule.owner_id == owner_id,
            ScheduledPublishRule.is_enabled == 1,
            not_deleted(ScheduledPublishRule),
        ).with_for_update()
    )).scalar_one_or_none()
