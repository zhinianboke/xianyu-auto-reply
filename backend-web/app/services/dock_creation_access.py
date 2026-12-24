"""分销对接创建授权：创建入口与货源可见性、可用状态及上游绑定一致。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.dock_lock_guard import require_no_owner_disabled_dock
from common.db.query_conditions import not_deleted
from common.models.card import Card
from common.models.dock_record import DockRecord
from common.models.user import User, UserStatus
from common.services.distribution_policy import is_distribution_enabled
from common.services.dock_source_binding import get_dock_source_binding_error


async def require_dock_creation_access(
    session: AsyncSession, user_id: int, card_id: int, *, level: int,
    parent_dock_id: int | None = None, source_user_id: int | None = None, lock: bool = True,
) -> None:
    """校验真实调用用户与一/二级货源，不授权时抛出 ValueError 且不写入记录。

    Args:
        session: 调用方事务会话。
        user_id: 服务端认证取得的当前用户编号。
        card_id: 欲对接卡券编号。
        level: 一级或二级；二级必须提供真实父记录和来源用户。
        parent_dock_id: 二级父记录编号。
        source_user_id: 二级来源用户编号。
        lock: 创建时锁定关联记录；网页预检只读，不加行锁。
    Returns:
        授权成功时无返回值；失败时抛出明确中文业务错误。
    """
    if not await is_distribution_enabled(session, lock=lock):
        raise ValueError("允许分销已关闭，不能创建或使用新的分销对接")
    caller = await session.get(User, user_id)
    if caller is None or caller.status != UserStatus.ACTIVE:
        raise ValueError("用户已停用或不存在，无法创建对接")
    card_stmt = select(Card.user_id, Card.enabled, Card.is_dockable, Card.dock_visibility).where(
        Card.id == card_id, not_deleted(Card),
    )
    if lock:
        card_stmt = card_stmt.with_for_update()
    card = (await session.execute(card_stmt)).one_or_none()
    if card is None or not card.enabled or not card.is_dockable:
        raise ValueError("卡券不存在、已停用或未开放对接")
    await require_no_owner_disabled_dock(session, user_id, card_id, lock=lock)

    parent = None
    if level == 1:
        if parent_dock_id is not None or source_user_id is not None:
            raise ValueError("一级对接不能指定上级记录或来源用户")
        if card.user_id == user_id:
            raise ValueError("不能对接自己的卡券")
        visibility = card.dock_visibility
    elif level == 2:
        if parent_dock_id:
            parent = await session.get(
                DockRecord, parent_dock_id, with_for_update=True if lock else None, populate_existing=lock,
            )
        if (parent is None or parent.level != 1 or parent.card_id != card_id
                or parent.user_id != source_user_id or parent.user_id == user_id
                or not parent.status or parent.owner_disabled or not parent.allow_sub_dock):
            raise ValueError("上级对接记录无效、已停用或未开放下级对接")
        await require_no_owner_disabled_dock(session, parent.user_id, card_id, lock=lock)
        visibility = parent.sub_dock_visibility
    else:
        raise ValueError("仅支持一级和二级对接")

    duplicate = select(DockRecord.id).where(
        DockRecord.user_id == user_id, DockRecord.card_id == card_id, DockRecord.level == level,
    ).limit(1)
    if level == 2:
        duplicate = duplicate.where(DockRecord.parent_dock_id == parent_dock_id)
    if lock:
        duplicate = duplicate.with_for_update()
    if (await session.execute(duplicate)).scalar_one_or_none() is not None:
        raise ValueError("已对接该货源，请管理原对接记录，禁止重复创建")

    if visibility not in (None, "public", "dealer_only"):
        raise ValueError("货源可见性配置无效，无法创建对接")
    # 可见不等于已授权对接；公开货源和管理员也必须完成真实的逐级绑定。
    binding_error = await get_dock_source_binding_error(
        session, user_id, card.user_id, parent_user_id=parent.user_id if parent else None, lock=lock,
    )
    if binding_error:
        raise ValueError(binding_error)


async def require_dock_preflight_access(
    session: AsyncSession, user_id: int, *, card_id: int | None, parent_dock_id: int | None,
) -> None:
    """提交前只读校验；仅允许指定一级卡券或二级来源，失败时抛出业务提示。"""
    if card_id is not None and parent_dock_id is None:
        await require_dock_creation_access(session, user_id, card_id, level=1, lock=False)
        return
    if card_id is not None or parent_dock_id is None:
        raise ValueError("请选择一个要对接的货源")

    # 来源用户和卡券必须从上级记录取得，不能由请求方指定。
    parent = await session.get(DockRecord, parent_dock_id)
    if parent is None:
        raise ValueError("上级对接记录不存在")
    await require_dock_creation_access(
        session, user_id, parent.card_id, level=2, parent_dock_id=parent.id,
        source_user_id=parent.user_id, lock=False,
    )
