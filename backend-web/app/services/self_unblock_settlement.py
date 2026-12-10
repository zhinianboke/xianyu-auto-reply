"""自助解封支付结算：锁定真实用户，仅更新用户状态及订单结果，不修改余额与流水。"""
from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.advertisement_orders import payment_expired
from app.services.payment_config_service import CHANNEL_ZZCODE
from common.models.recharge_order import (
    UNBLOCK_ALREADY_ACTIVE,
    UNBLOCK_ENABLED,
    UNBLOCK_NOT_ALLOWED,
    UNBLOCK_NOT_FOUND,
    RechargeOrder,
)
from common.models.user import User, UserStatus
from common.utils.payment_amount import normalize_zzcode_amount
from common.utils.time_utils import get_beijing_now_naive

logger = logging.getLogger(__name__)


async def find_unblock_user(
    session: AsyncSession, username: str | None, email: str | None,
    *, user_id: int | None = None, lock: bool = False,
) -> User | None:
    """按提供的标识匹配唯一账号，写入前可锁定；不采信数据库排序规则的重音等价。"""
    identities = [(User.username, username), (User.email, email)]
    provided = [(column, value.lower()) for column, value in identities if value]
    sqlite = session.get_bind().dialect.name == "sqlite"
    filters = [
        (func.lower(column) if sqlite else column) == value
        for column, value in provided
    ]
    if not filters:
        return None
    if user_id is not None:
        filters.append(User.id == user_id)
    stmt = select(User).where(*filters).limit(2)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    matches = [
        user for user in (await session.scalars(stmt)).all()
        if all(getattr(user, column.key).lower() == value for column, value in provided)
    ]
    return matches[0] if len(matches) == 1 else None


async def settle_self_unblock(session: AsyncSession, order: RechargeOrder, trade_no: str) -> None:
    """仅启用下单时绑定且仍待充值的账号，未绑定订单只记录付款结果。"""
    if not (order.unblock_username or order.unblock_email):
        raise ValueError("解封订单缺少用户标识")
    # 历史未绑定订单不能按当前用户名或邮箱补绑，付款结果仍需留存供人工核查。
    result = UNBLOCK_NOT_FOUND
    if order.user_id is not None:
        user = await find_unblock_user(
            session, order.unblock_username, order.unblock_email, user_id=order.user_id, lock=True,
        )
        if user is not None:
            if user.status == UserStatus.ACTIVE:
                result = UNBLOCK_ALREADY_ACTIVE
            elif user.status == UserStatus.INACTIVE and user.recharge_activation_pending:
                user.status = UserStatus.ACTIVE
                user.recharge_activation_pending = False
                result = UNBLOCK_ENABLED
            else:
                result = UNBLOCK_NOT_ALLOWED
    order.unblock_result = result
    order.status = "paid"
    order.trade_no = trade_no
    order.paid_at = get_beijing_now_naive()
    order_no = order.order_no
    await session.commit()
    logger.info("自助解封支付结算：order_no=%s result=%s", order_no, result)


async def settle_unblock_notification(
    session: AsyncSession, order: RechargeOrder, trade_no: str, paid_amount: str | None, source: str,
) -> bool:
    """结算已验签的自助解封通知；调用方已锁定并核对订单渠道。

    paid_amount 为 None 时只使用之前已验签并持久化的通知金额；返回是否可确认处理成功。
    """
    order_no = order.order_no
    try:
        if not trade_no or len(trade_no) > 128 or (order.trade_no and order.trade_no != trade_no):
            raise ValueError("解封订单支付交易号不匹配")
        amount = normalize_zzcode_amount(order.unblock_paid_amount if paid_amount is None else paid_amount)
        if len(amount) > 32:
            raise ValueError("解封通知金额超出范围")
        if order.status not in {"pending", "failed", "expired", "paid"}:
            return False

        zzcode = order.channel == CHANNEL_ZZCODE
        if zzcode and not order.zzcode_amount_confirmed and order.status != "paid":
            # 旧订单在等待期结束且仍无支付目标时，也可由码支付重发的有效通知补齐。
            checkout_lost = order.unblock_zzcode_checkout_unknown or (
                not (order.pay_target_kind or order.qr_code or order.pay_url) and payment_expired(order)
            )
            if not checkout_lost:
                if paid_amount is None:
                    return False
                order.trade_no = trade_no
                order.unblock_paid_amount = amount
                await session.commit()
                logger.info("%s提前到达，已暂存自助解封支付通知: order_no=%s", source, order_no)
                return False

            # 码支付成功通知可能携带原始金额或上游自行递增的金额。仅在下单响应确实
            # 未取得时按签名金额核对订单原始金额下限，不猜测未知尾差、不使用当前配置。
            requested = normalize_zzcode_amount(order.unblock_requested_amount)
            if Decimal(amount) < Decimal(requested):
                raise ValueError("码支付解封通知金额低于订单原始金额")
            order.amount = amount
            order.unblock_paid_amount = amount
            logger.info("%s补齐自助解封付款: order_no=%s notice_amount=%s", source, order_no, amount)
        else:
            accepted_amounts = {Decimal(order.amount)}
            if zzcode and order.unblock_requested_amount:
                accepted_amounts.add(Decimal(order.unblock_requested_amount))
            if Decimal(amount) not in accepted_amounts:
                raise ValueError("解封支付金额不匹配")

        if order.status != "paid":
            await settle_self_unblock(session, order, trade_no)
        return True
    except Exception:
        await session.rollback()
        logger.exception("%s自助解封结算失败: order_no=%s trade_no=%s", source, order_no, trade_no)
        return False
