"""闲鱼发货授权：核对选中卡券的逐级绑定及仅确认发货入口的真实货源。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from collections.abc import Mapping
from typing import NamedTuple

from loguru import logger
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.error_messages import get_public_database_error_message
from common.db.query_conditions import not_deleted
from common.db.session import async_session_maker
from common.db.shared_row_lock import lock_shared_read
from common.models.agent_order import AgentOrder
from common.models.card import Card
from common.models.card_item_relation import CardItemRelation
from common.models.dock_record import DockRecord
from common.models.xy_order import XYOrder
from common.services.agent_delivery_settlement import read_settlement_result
from common.services.distribution_policy import is_distribution_enabled
from common.services.card_access import CardAccess, CardAccessError
from common.services.card_matcher import CardMatcher
from common.services.delivery_utils import group_cards_by_source
from common.services.order_delivery_result import read_delivery_result


class DeliveryCardBinding(NamedTuple):
    """由服务端匹配的卡券编号、来源及对接记录编号。"""

    card_id: int
    source: str
    dock_id: int

    def as_result(self) -> dict:
        """生成供后续确认使用的内部来源快照，不包含卡密或对接码。"""
        return {"card_id": self.card_id, "source": self.source, "dock_record_id": self.dock_id}


class DeliveryCardSelection(NamedTuple):
    """一笔自动发货订单选定的卡券及发货模式，供多数量取卡复查。"""

    binding: DeliveryCardBinding
    card_type: str
    use_no_logistics_form: bool


class DockDeliveryBlocked(CardAccessError):
    """发送前对接码复查未通过；调用方应停止剩余发送并保留已取内容。"""


def _public_dock_validation_error(exc: Exception) -> str:
    """将未预期异常映射为安全的用户提示，不暴露 SQL 或驱动详情。"""
    return get_public_database_error_message(exc) or "代销发货授权校验失败，请稍后重试"


def delivery_card_binding(card: Mapping) -> DeliveryCardBinding:
    """从已匹配的发货卡券提取不含卡密或对接码的来源标识。"""
    return DeliveryCardBinding(card["id"], card.get("card_source") or "own", card.get("dock_record_id") or 0)


def select_automatic_delivery_card(cards: list[dict]) -> dict | None:
    """按自有、一级、二级优先级选择首个唯一匹配的来源。"""
    groups = group_cards_by_source(cards)
    return next((groups[source][0] for source in ("own", "dock_l1", "dock_l2")
                 if len(groups.get(source, ())) == 1), None)


async def require_delivery_dock_codes(
    session: AsyncSession, user_id: int, binding: DeliveryCardBinding, *, item_id: str | None = None,
) -> None:
    """锁读对接链；传入商品时还核对该商品当前仍使用同一张代销卡券。"""
    if binding.source == "own" and binding.dock_id == 0:
        return
    if not await is_distribution_enabled(session, lock=True):
        raise CardAccessError("允许分销已关闭，已停止闲鱼代销订单发货")
    await CardAccess(session).validate_bindings(user_id, [{
        "card_id": binding.card_id, "source": binding.source, "dock_record_id": binding.dock_id,
    }], require_dock_codes=True)
    if item_id is not None:
        relation = CardItemRelation
        statement = select(relation.id).where(
            relation.user_id == user_id, relation.item_id == item_id, relation.card_id == binding.card_id,
            relation.source == binding.source, relation.dock_record_id == binding.dock_id, not_deleted(relation),
        ).limit(1)
        if await session.scalar(lock_shared_read(statement, session)) is None:
            raise CardAccessError("订单商品的卡券对接关系已变更，已停止发货")


async def _require_order_sources(
    session: AsyncSession, order_no: str, account_id: str, user_id: int, item_id: str | None,
    binding: DeliveryCardBinding | None,
) -> None:
    """优先校验已取卡的实际货源；否则使用选中的卡券或按订单规格查找。"""
    order = (await session.execute(select(
        XYOrder.item_id, XYOrder.spec_name, XYOrder.spec_value, XYOrder.metadata_json,
    ).where(
        XYOrder.order_no == order_no, XYOrder.account_id == account_id, XYOrder.owner_id == user_id,
    ).order_by(XYOrder.id.desc()).limit(1))).one_or_none()
    if item_id == "未知商品":
        item_id = None
    if order is not None and order.item_id and item_id and order.item_id != item_id:
        raise CardAccessError("订单商品与当前发货商品不一致")
    resolved_item = (order.item_id if order else None) or item_id

    if order is not None:
        # 未发送的已取库存可能尚未创建代理订单，仍须记住原对接记录。
        result = read_delivery_result(order) or {}
        recorded = result.get("dock_binding")
        original_bindings = {}
        if recorded is not None:
            if not isinstance(recorded, dict) or recorded.get("source") not in ("dock_l1", "dock_l2"):
                raise CardAccessError("订单已保存的代销来源无效，无法确认发货")
            original_bindings[DeliveryCardBinding(
                recorded.get("card_id"), recorded["source"], recorded.get("dock_record_id"),
            )] = None
        processed = (await session.execute(select(
            AgentOrder.card_id, AgentOrder.dock_record_id, AgentOrder.dock_level,
        ).where(
            AgentOrder.order_no == order_no, AgentOrder.user_id == user_id,
        ).distinct().order_by(AgentOrder.card_id, AgentOrder.dock_record_id, AgentOrder.dock_level))).all()
        for row in processed:
            source = {1: "dock_l1", 2: "dock_l2"}.get(row.dock_level)
            if source is None:
                raise CardAccessError("代销订单的分销层级无效，无法确认发货")
            original_bindings[DeliveryCardBinding(row.card_id, source, row.dock_record_id)] = None
        audit = read_settlement_result(order)
        if audit and not original_bindings:
            # 旧订单结算失败时，审计可能是唯一还保留的对接记录来源。
            level = await session.scalar(select(DockRecord.level).where(
                DockRecord.id == audit.get("dock_record_id"), DockRecord.user_id == user_id,
            ))
            source = {1: "dock_l1", 2: "dock_l2"}.get(level)
            if source is None:
                raise CardAccessError("原代销订单的对接记录无效，无法确认发货")
            original_bindings[DeliveryCardBinding(audit.get("card_id"), source, audit["dock_record_id"])] = None
        if original_bindings and not await is_distribution_enabled(session, lock=True):
            raise CardAccessError("允许分销已关闭，已停止闲鱼代销订单发货")
        for original in original_bindings:
            if original != binding:
                await require_delivery_dock_codes(session, user_id, original)
        if binding is None and original_bindings:
            return

    if not resolved_item or resolved_item == "未知商品":
        raise CardAccessError("订单缺少商品信息，无法核对代销发货权限")
    if binding is not None:
        await require_delivery_dock_codes(session, user_id, binding, item_id=resolved_item)
        return

    # 只查当前用户的有效代销关联；对接记录被删、货源停用等不能被选卡器过滤后误判为自营。
    relation = CardItemRelation
    statement = select(relation.card_id, relation.source, relation.dock_record_id).where(
        relation.user_id == user_id, relation.item_id == resolved_item, not_deleted(relation),
        or_(relation.source.is_(None), relation.source.in_(("dock_l1", "dock_l2")), relation.dock_record_id != 0),
    ).order_by(relation.id)
    spec_name = order.spec_name if order else None
    spec_value = order.spec_value if order else None
    statement = statement.outerjoin(Card, Card.id == relation.card_id).add_columns(
        Card.id, Card.is_multi_spec, Card.spec_name, Card.spec_value,
    )
    rows = (await session.execute(statement)).all()
    if spec_name and spec_value:
        expected = (spec_name.strip().lower(), spec_value.strip().lower())
        rows = [row for row in rows if row.id is None or (
            row.is_multi_spec and ((row.spec_name or "").strip().lower(),
                                  (row.spec_value or "").strip().lower()) == expected
        )]
    if not rows:
        return
    if (spec_name and spec_value) or not any(row.is_multi_spec for row in rows):
        cards = await CardMatcher(session).get_cards_by_item_id(
            resolved_item, spec_name, spec_value, user_id=user_id,
        )
        selected = select_automatic_delivery_card(cards)
        if selected is not None:
            await require_delivery_dock_codes(session, user_id, delivery_card_binding(selected), item_id=resolved_item)
            return
    if any((row.source or "own") in ("dock_l1", "dock_l2") or bool(row.dock_record_id) for row in rows):
        if not await is_distribution_enabled(session, lock=True):
            raise CardAccessError("允许分销已关闭，已停止闲鱼代销订单发货")
    for row in rows:
        await require_delivery_dock_codes(
            session, user_id, DeliveryCardBinding(row.card_id, row.source or "own", row.dock_record_id or 0),
            item_id=resolved_item,
        )


async def require_order_distribution_enabled(
    order_no: str, account_id: str, user_id: int, item_id: str | None,
) -> None:
    """校验仅确认发货入口的真实订单货源，识别为代销时要求总开关开启。"""
    if not user_id:
        raise DockDeliveryBlocked("订单所属用户无效，无法核对代销发货权限")
    try:
        async with async_session_maker() as session:
            await _require_order_sources(session, order_no, account_id, user_id, item_id, None)
            # _require_order_sources 对普通自营关联直接放行；仅代销关联会触发总开关校验。
    except CardAccessError as exc:
        raise DockDeliveryBlocked(str(exc)) from exc
    except Exception as exc:
        logger.opt(exception=exc).error("读取代销发货权限失败：订单={}，账号={}", order_no, account_id)
        raise DockDeliveryBlocked(_public_dock_validation_error(exc)) from exc


async def get_order_dock_delivery_error(
    order_no: str, account_id: str, user_id: int, item_id: str | None,
    *, binding: DeliveryCardBinding | None = None,
) -> str | None:
    """在独立短事务复查发货授权；无错误返回 None，无法读取时明确拒绝。"""
    if not user_id:
        return "订单所属用户无效，无法核对代销发货权限"
    try:
        async with async_session_maker() as session:
            await _require_order_sources(session, order_no, account_id, user_id, item_id, binding)
    except CardAccessError as exc:
        reason = str(exc)
        logger.warning("代销发货校验未通过：订单={}，账号={}，原因={}", order_no, account_id, reason)
        return reason
    except Exception as exc:
        logger.opt(exception=exc).error("读取代销发货权限失败：订单={}，账号={}", order_no, account_id)
        return _public_dock_validation_error(exc)
    return None


@asynccontextmanager
async def hold_order_dock_delivery(
    order_no: str, account_id: str, user_id: int, item_id: str | None,
    *, binding: DeliveryCardBinding | None = None,
) -> None:
    """锁住分销开关并复查来源，覆盖 WebSocket 实际发送，停用操作按发送顺序生效。"""
    if not user_id:
        raise DockDeliveryBlocked("订单所属用户无效，无法核对代销发货权限")
    try:
        async with async_session_maker() as session:
            try:
                await _require_order_sources(session, order_no, account_id, user_id, item_id, binding)
            except CardAccessError as exc:
                raise DockDeliveryBlocked(str(exc)) from exc
            except Exception as exc:
                logger.opt(exception=exc).error("读取代销发货权限失败：订单={}，账号={}", order_no, account_id)
                raise DockDeliveryBlocked(_public_dock_validation_error(exc)) from exc
            yield
    except DockDeliveryBlocked:
        raise


async def require_order_dock_delivery(
    order_no: str, account_id: str, user_id: int, item_id: str | None,
    *, binding: DeliveryCardBinding | None = None,
) -> None:
    """执行一次订单货源校验，不跨调用保留数据库锁。"""
    async with hold_order_dock_delivery(
        order_no, account_id, user_id, item_id, binding=binding,
    ):
        return
