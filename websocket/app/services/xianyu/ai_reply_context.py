"""只读构建 AI 会话上下文和可验证的交易状态，不写库、不创建数据库连接。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from loguru import logger
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.xianyu.ai_context_history import (
    is_delivery,
    local_time,
    merge_chat_history,
    message_text,
    sent_successfully,
    system_text,
)
from common.models.auto_reply_message_log import XYAutoReplyMessageLog
from common.models.xy_order import XYOrder
from common.utils.xianyu_official_accounts import normalize_goofish_user_id

# 只使用项目已识别的完整平台提示；普通买家文本不作为交易状态证据。
_SYSTEM_STATES = {
    "我已拍下，待付款": "unpaid",
    "我已付款，等待你发货": "paid",
    "已付款，待发货": "paid",
    "我已付款，请添加自提信息": "paid",
    "你已发货": "shipped", "已发货": "shipped",
    "你已确认收货，交易成功": "completed",
    "买家确认收货，交易成功": "completed", "买家已确认收货，交易成功": "completed",
    "你关闭了订单，钱款已原路退返": "closed",
    "退款成功，钱款已原路退返": "refunded",
    "买家申请退款": "refunding", "卖家同意退款": "refunding",
}
_SYSTEM_MESSAGES = tuple(text for value in _SYSTEM_STATES for text in (value, f"[{value}]"))
_ORDER_STATES = {
    "pending_payment": "unpaid", "待付款": "unpaid",
    "pending_ship": "paid", "pending": "paid", "paid": "paid", "待发货": "paid",
    "shipped": "shipped", "已发货": "shipped",
    "completed": "completed", "交易成功": "completed",
    "cancelled": "closed", "closed": "closed", "交易关闭": "closed",
    "refunding": "refunding", "退款中": "refunding",
    "refunded": "refunded", "退款成功": "refunded", "已退款": "refunded",
}
_STATE_TEXT = {
    "unknown": "交易状态未知，不能断言买家未下单、未付款或已完成发货；请依据已有信息回答",
    "unpaid": "买家已拍下，尚待付款；不要误报已付款或已发货",
    "paid": "买家已付款，待发货；不要再催促拍下，也不要声称已完成发货",
    "shipped": "订单已发货，发货方式未由此状态确认；不要再催促拍下或付款",
    "delivered": "系统已成功发送自动发货内容；平台确认发货状态请以订单信息为准，不要再催促拍下",
    "completed": "交易已完成，请按售后问题处理，不要再催促拍下或付款",
    "closed": "订单已关闭，请按关闭订单的实际情况回答，不要声称仍在正常履约",
    "refunding": "订单正在退款处理中，请按退款问题处理，不要声称交易已正常完成",
    "refunded": "订单已退款，请按退款后的实际情况回答，不要声称仍在正常履约",
}
_TERMINAL_STATES = {"closed", "refunding", "refunded", "completed"}


def _log_statement(conditions: Sequence[Any]):
    """生成统一的只读日志查询，保留处理、发送、归属和时间字段。"""
    model = XYAutoReplyMessageLog
    return select(
        model.id, model.source_message, model.decision_reason, model.reply_strategy,
        model.reply_text, model.process_status, model.send_status, model.order_no, model.created_at,
    ).where(*conditions).order_by(model.created_at.desc(), model.id.desc())


async def _load_context(
    session: AsyncSession, chat_id: str, account_id: str, buyer_id: str, item_id: str,
    fallback_context: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], Mapping[str, Any] | None, list[Mapping[str, Any]]]:
    """读取近期历史、当前订单和独立交易证据，交易状态不受聊天条数截断影响。"""
    log = XYAutoReplyMessageLog
    conditions = [log.account_id == account_id, log.chat_id == chat_id]
    if item_id:
        conditions.append(or_(log.item_id == item_id, log.item_id.is_(None), log.item_id == ""))
    order_conditions = [XYOrder.account_id == account_id]
    buyer = normalize_goofish_user_id(buyer_id)
    if buyer:
        order_conditions.append(XYOrder.buyer_id.in_((buyer, f"{buyer}@goofish")))
        order_conditions.append(or_(
            XYOrder.chat_id == chat_id,
        ))
    else:
        order_conditions.append(XYOrder.chat_id == chat_id)
    if item_id:
        order_conditions.append(XYOrder.item_id == item_id)
    order = (await session.execute(select(
        XYOrder.order_no, XYOrder.status, XYOrder.created_at, XYOrder.updated_at, XYOrder.placed_at,
    ).where(*order_conditions).order_by(
        func.coalesce(XYOrder.placed_at, XYOrder.created_at).desc(), XYOrder.id.desc(),
    ).limit(1))).mappings().first()
    records = list(reversed((await session.execute(_log_statement(conditions).limit(30))).mappings().all()))
    assistant_texts = tuple({message_text(row["content"]) for row in fallback_context
                            if row.get("role") == "assistant" and isinstance(row.get("content"), str)
                            and message_text(row["content"])})
    if assistant_texts:
        # 即使发送记录被噪声挤出最近30条，也核对基础AI历史的真实发送状态。
        matching = (await session.execute(_log_statement(conditions).where(
            log.reply_text.in_(assistant_texts),
        ).limit(40))).mappings().all()
        known_ids = {record["id"] for record in records}
        records.extend(record for record in reversed(matching) if record["id"] not in known_ids)

    evidence_conditions = list(conditions)
    if order:
        start = order["placed_at"] or order["created_at"]
        unlinked = or_(log.order_no.is_(None), log.order_no == "")
        if start:
            unlinked = and_(unlinked, log.created_at >= start)
        # 已明确关联当前订单的日志不受补单时间影响；只限制未关联订单的旧提示。
        evidence_conditions.append(or_(log.order_no == order["order_no"], unlinked))
    # 分别查询最近的平台状态和发货尝试，噪声、普通聊天不会挤掉交易证据。
    system = (await session.execute(_log_statement(evidence_conditions).where(
        log.decision_reason.in_(("system_message", "auto_delivery_trigger")),
        # 日志原文保留空格；匹配平台状态时与展示层的规范化保持一致。
        func.trim(log.source_message).in_(_SYSTEM_MESSAGES),
    ).limit(1))).mappings().first()
    delivery = (await session.execute(_log_statement(evidence_conditions).where(or_(
        log.reply_strategy == "auto_delivery", log.decision_reason == "auto_delivery",
    )).limit(1))).mappings().first()
    evidence = [row for row in (system, delivery) if row is not None]
    return records, order, evidence


def _event_key(record: Mapping[str, Any], *, order: bool = False) -> tuple[datetime, int, int]:
    """按真实时间排序；同秒日志使用同一张表的主键，不按状态名称猜测优先级。"""
    value = (record.get("updated_at") or record.get("created_at")) if order else record.get("created_at")
    return local_time(value) or datetime.min, int(not order), int(record.get("id") or 0)


def _trade_status(order: Mapping[str, Any] | None, evidence: Sequence[Mapping[str, Any]]) -> str:
    """先选最新平台状态，再独立核对发货结果；旧退款中不覆盖已恢复的订单状态。"""
    candidates: list[tuple[tuple[datetime, int, int], str, Mapping[str, Any]]] = []
    order_state = _ORDER_STATES.get(order.get("status")) if order else None
    if order_state:
        candidates.append((_event_key(order, order=True), order_state, order))
    deliveries = []
    for record in evidence:
        if is_delivery(record):
            deliveries.append(record)
        else:
            status = _SYSTEM_STATES.get(system_text(record.get("source_message")))
            if status:
                candidates.append((_event_key(record), status, record))
    latest = max(candidates, key=lambda entry: entry[0]) if candidates else None
    state = latest[1] if latest else "unknown"
    delivery = max(deliveries, key=_event_key) if deliveries else None
    ambiguous_order = bool(
        order and order_state in _TERMINAL_STATES and latest and latest[2] is not order
        and state not in _TERMINAL_STATES and not latest[2].get("order_no")
        and latest[0] > _event_key(order, order=True)
    )
    if ambiguous_order:
        # 同会话重新拍下时，未关联订单的提示不能被旧订单终态覆盖或强行归属。
        state = "unknown"
    elif (delivery and sent_successfully(delivery) and state not in _TERMINAL_STATES
          and (latest is None or _event_key(delivery) > latest[0])):
        state = "delivered"
    result = _STATE_TEXT[state]
    if delivery and not sent_successfully(delivery):
        suffix = "自动发货尝试失败" if delivery.get("send_status") == "failed" or delivery.get("process_status") == "failed" else "自动发货发送结果未确认"
        result += f"；{suffix}，不能把尝试发送的内容当作已送达"
    elif delivery and state in {"unpaid", "paid", "shipped"}:
        result += "；另有成功发送自动发货内容的记录，发送内容与平台订单状态需分别说明"
    return result


async def build_enriched_context(
    session: AsyncSession, *, chat_id: str, account_id: str, current_message: str,
    fallback_context: Sequence[Mapping[str, Any]], buyer_id: str = "", item_id: str = "",
) -> tuple[str, str]:
    """返回合并历史和可靠状态；查询失败回退历史并保留未知状态及完整诊断。"""
    try:
        # 连接级保存点不会像 Session.begin_nested() 一样先刷新调用方的待写对象。
        with session.no_autoflush:
            connection = await session.connection()
            async with connection.begin_nested():
                records, order, evidence = await _load_context(
                    session, chat_id, account_id, buyer_id, item_id, fallback_context,
                )
    except SQLAlchemyError:
        logger.exception("【{}】查询 AI 扩展上下文失败，保留基础历史并标记交易状态未知，chat_id={}", account_id, chat_id)
        return merge_chat_history(fallback_context, [], current_message), _STATE_TEXT["unknown"]

    delivery = next((row for row in evidence if is_delivery(row) and sent_successfully(row)), None)
    history = merge_chat_history(fallback_context, records, current_message, delivery)
    return history, _trade_status(order, evidence)
