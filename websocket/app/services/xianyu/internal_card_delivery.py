"""内部订单发货的当前卡券加载与配置校验，防止异步等待后使用旧内容。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.xianyu.order_dock_delivery import delivery_card_binding, require_delivery_dock_codes
from common.models.card import Card
from common.models.xy_order import XYOrder
from common.services.card_access import CardAccessError
from common.services.card_api import CardApiConfigurationError, parse_card_api_config
from common.services.card_delivery_content import consume_batch_data
from common.services.card_matcher import CardMatcher
from common.services.order_delivery_result import read_delivery_result
from common.db.query_conditions import not_deleted


def delivery_card_mode(card: Card) -> tuple[str, bool]:
    """提取影响发货步骤与数量策略的模式；参数为卡券，返回类型与表单开关。"""
    return card.type, bool(card.use_no_logistics_form)


async def load_authorized_delivery_card(
    session: AsyncSession,
    item_id: str,
    spec_name: str | None,
    spec_value: str | None,
    *,
    user_id: int,
    card_id: int,
    expected_binding: tuple[str, int] | None = None,
    expected_mode: tuple[str, bool] | None = None,
) -> tuple[Card, str, int]:
    """重读当前授权及卡券内容，拒绝来源或模式变化，允许同模式内容更新。

    Args:
        session: 调用方的独立短事务会话，不跨网络等待复用。
        item_id/spec_name/spec_value: 真实订单商品与规格。
        user_id/card_id: 真实订单所属用户与请求选中的卡券。
        expected_binding: 初次已验证的来源与对接编号，后续必须保持一致。
        expected_mode: 初次类型与表单开关，变化时不能沿用已经执行的发货步骤。
    Returns:
        当前完整卡券、已授权来源及规范化对接编号；校验失败抛出 CardAccessError。
    """
    cards = await CardMatcher(session).get_cards_by_item_id(
        item_id, spec_name, spec_value, user_id=user_id,
    )
    authorized = next((row for row in cards if row['id'] == card_id), None)
    if not authorized:
        raise CardAccessError("卡券不存在、已停用或未授权关联该订单商品")
    binding = delivery_card_binding(authorized)
    source, dock_id = binding.source, binding.dock_id
    if expected_binding is not None and (source, dock_id) != expected_binding:
        raise CardAccessError("卡券关联来源已变更，已停止发货，请重新检查配置")
    await require_delivery_dock_codes(session, user_id, binding, item_id=item_id)
    card_stmt = select(Card).where(
        Card.id == card_id, not_deleted(Card), Card.enabled == 1,
    ).execution_options(populate_existing=True)
    if source in ("dock_l1", "dock_l2"):
        # 前面的授权查询已锁住卡券；继续用当前读，不能从事务快照把活库存覆盖回旧值。
        card_stmt = card_stmt.with_for_update()
    card = (await session.execute(card_stmt)).scalars().first()
    if not card:
        raise CardAccessError("卡券已删除或停用，无法发货")
    if expected_mode is not None and delivery_card_mode(card) != expected_mode:
        raise CardAccessError("卡券类型或无需邮寄表单设置已变更，已停止发货，请重新检查配置")
    if card.type == "api":
        try:
            parse_card_api_config(card.api_config)
        except CardApiConfigurationError as exc:
            raise CardAccessError(str(exc)) from exc
    return card, source, dock_id


async def consume_authorized_dock_data(
    session: AsyncSession, item_id: str, spec_name: str | None, spec_value: str | None, *,
    user_id: int, card_id: int, expected_binding: tuple[str, int], expected_mode: tuple[str, bool],
) -> str | None:
    """在锁定逐级绑定的同一事务消费一条代销库存；无库存返回 None。"""
    if session.get_bind().dialect.name == "sqlite":
        # SQLite 不支持 SELECT FOR UPDATE；在新会话内先取得写事务，防止并发重复取卡。
        await session.execute(text("BEGIN IMMEDIATE"))
    card, source, _ = await load_authorized_delivery_card(
        session, item_id, spec_name, spec_value, user_id=user_id, card_id=card_id,
        expected_binding=expected_binding, expected_mode=expected_mode,
    )
    if source not in ("dock_l1", "dock_l2") or card.type != "data":
        raise CardAccessError("卡券来源或类型已变更，已停止取卡")
    content = await consume_batch_data(session, card_id)
    if content is not None:
        await session.commit()
    return content


async def record_no_logistics_confirmation(session: AsyncSession, order_no: str, account_id: str, owner_id: int) -> bool:
    """仅同步已确认的真实订单，保留并发写入的卡券内容和发货中断记录。"""
    try:
        order = await session.scalar(select(XYOrder).where(
            XYOrder.order_no == order_no, XYOrder.account_id == account_id, XYOrder.owner_id == owner_id,
        ).order_by(XYOrder.id.desc()).limit(1).with_for_update())
        if order is None:
            return False
        if order.status != "completed":
            order.status = "shipped"
        if not order.delivery_content and not order.card_only_delivered:
            order.delivery_content = "无物流发货"
            order.delivery_method = "manual"
            order.delivery_fail_reason = None
        await session.commit()
        return True
    except Exception:
        logger.exception("保存无物流确认结果失败：订单={}，账号={}", order_no, account_id)
        return False


def delivery_failure_response(message: str, *, platform_shipping_confirmed: bool, code: int = 40003) -> dict:
    """生成未消费卡密的明确失败响应；如平台已确认，提示人工核实而不声称回滚。"""
    if platform_shipping_confirmed:
        message += "；平台已确认发货，但本次尚未发送卡券，请人工核实并补发"
    return {
        "success": False, "code": code, "message": message,
        "data": {"platform_shipping_confirmed": platform_shipping_confirmed, "quantity_sent": 0},
    }


def recorded_delivery_response(order_info: dict) -> dict | None:
    """回放已处理的配置中断结果，保留原数量与告警；普通历史订单返回 None。

    Args:
        order_info: 兼容层提供的真实订单快照，含元数据、平台状态与已保存卡券内容。
    Returns:
        不再消费卡券的幂等响应；没有已记录中断结果时返回 None。
    """
    result = read_delivery_result(order_info)
    if not result or not (result["delivery_incomplete"] or result["delivery_configuration_changed"] or result.get("agent_settlement_failed")):
        return None
    message = result.pop("message", None) or "该订单此前发货已中断，请人工核实已保存内容后补发"
    result.pop("dock_binding", None)  # 原始来源只用于服务端复查。
    result.update({
        "order_no": order_info.get("order_no") or order_info.get("order_id") or result.get("order_no"),
        "content": order_info.get("delivery_content") or "",
        "already_delivery_processed": True,
    })
    if order_info.get("card_only_delivered"):
        result["already_card_only_delivered"] = True
    if str(order_info.get("status") or "").lower() in {"shipped", "completed"}:
        result["already_shipped"] = True
    blocked = bool(result.get("agent_settlement_failed") or result.get("dock_binding_blocked"))
    return {"success": not blocked, "code": 40003 if blocked else 200,
            "message": message, "data": result}
