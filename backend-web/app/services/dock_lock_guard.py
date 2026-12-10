"""上级禁用保护：保留锁定记录，阻止重建、删后重建及解绑清除禁用凭证。"""
from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models.card import Card
from common.models.dock_record import DockRecord
from common.services.dock_authorization import owner_disabled_dock_exists


async def require_no_owner_disabled_dock(
    session: AsyncSession, user_id: int, card_id: int, *, lock: bool = True,
) -> None:
    """检查同用户同卡券的禁用记录；实际变更默认锁读已提交状态。"""
    if await owner_disabled_dock_exists(session, user_id, card_id, lock=lock):
        raise ValueError("该卡券对接已被上级禁用，请联系上级恢复，禁止重新对接")


async def require_dock_removal_allowed(session: AsyncSession, record_ids: list[int]) -> None:
    """删除前逐项检查本批及其下级锁定状态；含锁定项整批拒绝，不产生部分删除。"""
    if not record_ids:
        return
    statement = select(DockRecord.id).where(
        or_(DockRecord.id.in_(record_ids), DockRecord.parent_dock_id.in_(record_ids)),
        DockRecord.owner_disabled == 1,
    ).with_for_update().limit(1)
    if (await session.execute(statement)).scalar_one_or_none() is not None:
        raise ValueError("对接记录或下级已被上级禁用，禁止删除或解绑清除禁用状态，请先联系上级恢复")


async def require_supplier_unbind_allowed(
    session: AsyncSession, supplier_id: int, *, dealer_id: int | None = None,
) -> None:
    """解绑或重置对接码前检查供应商的全部受影响记录，拒绝删除禁用凭证。"""
    # 先锁住供应商卡券，再当前读受影响记录；不能基于旧快照漏掉等待期间新建的对接。
    await session.execute(select(Card.id).where(Card.user_id == supplier_id)
        .order_by(Card.id).with_for_update())
    statement = select(DockRecord).join(Card, Card.id == DockRecord.card_id).where(
        Card.user_id == supplier_id,
    )
    if dealer_id is not None:
        statement = statement.where(DockRecord.user_id == dealer_id)
    statement = statement.order_by(DockRecord.card_id, DockRecord.level, DockRecord.id)
    records = (await session.execute(statement.with_for_update()
        .execution_options(populate_existing=True))).scalars().all()
    ids = [record.id for record in records]
    await require_dock_removal_allowed(session, ids)


async def lock_dock_mutation(session: AsyncSession, record_id: int) -> None:
    """按卡券、一级、二级顺序锁定变更资源，与创建串行化并刷新当前记录状态。"""
    probe = (await session.execute(select(DockRecord.card_id, DockRecord.parent_dock_id).where(
        DockRecord.id == record_id,
    ))).one_or_none()
    if probe is None:
        return
    await session.execute(select(Card.id).where(Card.id == probe.card_id).with_for_update())
    ids = [probe.parent_dock_id, record_id] if probe.parent_dock_id else [record_id]
    for dock_id in ids:
        (await session.execute(select(DockRecord).where(DockRecord.id == dock_id)
            .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
