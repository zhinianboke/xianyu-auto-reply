"""分销禁用公共授权：同用户同卡券的上级禁用记录阻止已有重复对接继续取卡。"""
from __future__ import annotations

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from common.models.dock_record import DockRecord


def has_owner_disabled_dock(user_id, card_id):
    """生成同用户同货源存在禁用凭证的条件，支持实际编号、模型列与相关子查询。"""
    blocked = aliased(DockRecord)
    return exists(select(blocked.id).where(
        blocked.user_id == user_id, blocked.card_id == card_id, blocked.owner_disabled == 1,
    )).correlate_except(blocked)


async def owner_disabled_dock_exists(
    session: AsyncSession, user_id: int, card_id: int, *, lock: bool = True,
) -> bool:
    """查询用户卡券的禁用凭证；写入前共享锁读，预检使用普通只读查询。"""
    statement = select(DockRecord.id).where(
        DockRecord.user_id == user_id, DockRecord.card_id == card_id, DockRecord.owner_disabled == 1,
    ).limit(1)
    if lock:
        statement = statement.with_for_update(read=True)
    return (await session.execute(statement)).scalar_one_or_none() is not None
