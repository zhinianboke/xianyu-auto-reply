"""分销对接创建授权：创建入口与货源可见性、可用状态及上游绑定一致。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.dock_lock_guard import require_no_owner_disabled_dock
from common.db.query_conditions import not_deleted
from common.models.card import Card
from common.models.dock_code_binding import DockCodeBinding
from common.models.dock_record import DockRecord
from common.models.user import User, UserStatus
from common.utils.auth_scope import is_admin_user


async def require_dock_creation_access(
    session: AsyncSession, user_id: int, card_id: int, *, level: int,
    parent_dock_id: int | None = None, source_user_id: int | None = None,
) -> None:
    """校验真实调用用户与一/二级货源，不授权时抛出 ValueError 且不写入记录。

    Args:
        session: 调用方事务会话。
        user_id: 服务端认证取得的当前用户编号。
        card_id: 欲对接卡券编号。
        level: 一级或二级；二级必须提供真实父记录和来源用户。
        parent_dock_id: 二级父记录编号。
        source_user_id: 二级来源用户编号。
    Returns:
        授权成功时无返回值；失败时抛出明确中文业务错误。
    """
    caller = await session.get(User, user_id)
    if caller is None or caller.status != UserStatus.ACTIVE:
        raise ValueError("用户已停用或不存在，无法创建对接")
    card = (await session.execute(select(Card).where(
        Card.id == card_id, not_deleted(Card),
    ).with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if card is None or not card.enabled or not card.is_dockable:
        raise ValueError("卡券不存在、已停用或未开放对接")
    await require_no_owner_disabled_dock(session, user_id, card_id)

    if level == 1:
        if parent_dock_id is not None or source_user_id is not None:
            raise ValueError("一级对接不能指定上级记录或来源用户")
        visibility, supplier_id = card.dock_visibility, card.user_id
    elif level == 2:
        parent = (await session.execute(select(DockRecord).where(
            DockRecord.id == parent_dock_id,
        ).with_for_update().execution_options(populate_existing=True))).scalar_one_or_none() if parent_dock_id else None
        if (parent is None or parent.level != 1 or parent.card_id != card_id
                or parent.user_id != source_user_id or parent.user_id == user_id
                or not parent.status or parent.owner_disabled or not parent.allow_sub_dock):
            raise ValueError("上级对接记录无效、已停用或未开放下级对接")
        await require_no_owner_disabled_dock(session, parent.user_id, card_id)
        visibility, supplier_id = parent.sub_dock_visibility, parent.user_id
    else:
        raise ValueError("仅支持一级和二级对接")

    duplicate = select(DockRecord.id).where(
        DockRecord.user_id == user_id, DockRecord.card_id == card_id, DockRecord.level == level,
    )
    duplicate = duplicate.where(DockRecord.parent_dock_id == parent_dock_id) if level == 2 else duplicate
    if (await session.execute(duplicate.with_for_update().limit(1))).scalar_one_or_none() is not None:
        raise ValueError("已对接该货源，请管理原对接记录，禁止重复创建")

    if visibility in (None, "public"):
        return
    if visibility != "dealer_only":
        raise ValueError("货源可见性配置无效，无法创建对接")
    if level == 1 and is_admin_user(caller):
        return
    binding = (await session.execute(select(DockCodeBinding.id).where(
        DockCodeBinding.user_id == user_id,
        DockCodeBinding.target_user_id == supplier_id,
    ).with_for_update(read=True).limit(1))).scalar_one_or_none()
    if binding is None:
        raise ValueError("该货源仅向已绑定对接码的分销商开放")
