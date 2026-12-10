"""代理提货的记录状态与上游检查。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.pickup_resource_lock import lock_pickup_read, lock_pickup_write
from common.db.query_conditions import not_deleted
from common.models.card import Card
from common.models.dock_record import DockRecord
from common.services.dock_authorization import owner_disabled_dock_exists
from common.services.dock_source_binding import get_dock_source_binding_error


async def read_pickup_dock_parent(
    session: AsyncSession, record_id: int, user_id: int,
) -> tuple[bool, int | None]:
    """在限流和加锁前核对记录归属，返回是否存在及二级对接的上级编号。"""
    stmt = select(DockRecord.level, DockRecord.parent_dock_id).where(
        DockRecord.id == record_id, DockRecord.user_id == user_id,
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return False, None
    return True, row.parent_dock_id if row.level == 2 else None


async def lock_pickup_dock_chain(
    session: AsyncSession, record_id: int, user_id: int, parent_id: int | None,
) -> tuple[DockRecord | None, DockRecord | None]:
    """锁定上游和当前归属记录，返回最新数据；支持 NOWAIT 的数据库立即拒绝锁冲突。"""
    parent = None
    if parent_id is not None:
        parent_stmt = select(DockRecord).where(
            DockRecord.id == parent_id, DockRecord.level == 1,
        ).execution_options(populate_existing=True)
        parent = (await session.execute(lock_pickup_read(parent_stmt, session))).scalar_one_or_none()
    record_stmt = select(DockRecord).where(
        DockRecord.id == record_id, DockRecord.user_id == user_id,
    ).execution_options(populate_existing=True)
    record_stmt = lock_pickup_write(record_stmt, session)
    record = (await session.execute(record_stmt)).scalar_one_or_none()
    return record, parent


async def get_pickup_link_binding_error(session: AsyncSession, record: DockRecord) -> str | None:
    """读取卡券和上游状态，返回无法获取链接的原因或 None。"""
    card = (await session.execute(select(Card.user_id, Card.enabled, Card.is_dockable).where(
        Card.id == record.card_id, not_deleted(Card),
    ))).one_or_none()
    if card is None:
        return "卡券不存在"
    if not card.enabled or not card.is_dockable:
        return "卡券已停用或不再开放对接"
    parent = None
    if record.level == 2 and record.parent_dock_id:
        parent = await session.get(DockRecord, record.parent_dock_id)
    return await get_pickup_binding_error(session, record, card.user_id, parent)


async def get_pickup_binding_error(
    session: AsyncSession, record: DockRecord, owner_user_id: int,
    parent: DockRecord | None, *, lock: bool = False, secret_key: str | None = None,
) -> str | None:
    """校验当前对接、上游授权和逐级绑定，返回拒绝原因或 None。

    使用调用方的会话。实际提货时锁定账号和绑定，并复查请求密钥是否仍有效。
    """
    if not record.status or record.owner_disabled:
        return record.disable_reason or "对接记录已停用"
    if await owner_disabled_dock_exists(session, record.user_id, record.card_id):
        return "该卡券对接已被上级禁用，无法通过重复对接提货"
    if record.level == 1:
        parent = None
    elif record.level == 2:
        if (parent is None or parent.id != record.parent_dock_id or parent.level != 1
                or parent.card_id != record.card_id or parent.user_id != record.source_user_id):
            return "一级代理对接记录不存在或与当前卡券不匹配"
        if not parent.status or parent.owner_disabled or not parent.allow_sub_dock:
            return "一级代理对接已停用或不允许下级对接"
        if await owner_disabled_dock_exists(session, parent.user_id, parent.card_id):
            return "一级代理卡券对接已被禁用，无法通过重复对接提货"
    else:
        return "对接记录的分销层级无效"

    return await get_dock_source_binding_error(
        session, record.user_id, owner_user_id, parent_user_id=parent.user_id if parent else None,
        lock=lock, secret_key=secret_key,
    )
