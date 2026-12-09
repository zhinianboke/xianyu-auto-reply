"""
充值订单模型

存储余额充值、广告付款及自助解封订单的支付和结算信息。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, Boolean, DateTime, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base


PAYMENT_ORDER_UNBLOCK = "unblock"
SELF_UNBLOCK_RESULT_DICT = "self_unblock_result"
UNBLOCK_ENABLED = "enabled"
UNBLOCK_ALREADY_ACTIVE = "already_active"
UNBLOCK_NOT_FOUND = "not_found"
UNBLOCK_NOT_ALLOWED = "not_allowed"


class RechargeOrder(Base):
    """充值订单表"""

    __tablename__ = "xy_recharge_orders"
    __table_args__ = (
        UniqueConstraint("trade_no", name="uk_recharge_trade_no"),
        UniqueConstraint("unblock_token_hash", name="uk_unblock_token_hash"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="主键ID")
    order_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True, comment='充值订单号')
    user_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True, index=True, comment='用户ID，自助解封匿名付款可为空')
    amount: Mapped[str] = mapped_column(String(32), nullable=False, comment='充值金额')
    # 支付渠道共用回调入口，按订单类型执行独立结算，只有余额充值会写入余额和流水。
    order_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default='recharge', server_default='recharge',
        comment='订单类型：recharge-余额充值，ad-广告申请付款，unblock-自助解封'
    )
    unblock_username: Mapped[Optional[str]] = mapped_column(String(64), comment='自助解封提交的用户名')
    unblock_email: Mapped[Optional[str]] = mapped_column(String(255), comment='自助解封提交的邮箱')
    unblock_token_hash: Mapped[Optional[str]] = mapped_column(String(64), comment='自助解封查询凭证哈希')
    unblock_result: Mapped[Optional[str]] = mapped_column(String(32), comment='自助解封处理结果，来自数据字典')
    unblock_requested_amount: Mapped[Optional[str]] = mapped_column(String(32), comment='自助解封下单时的原始配置金额')
    unblock_paid_amount: Mapped[Optional[str]] = mapped_column(String(32), comment='早于下单响应的自助解封验签支付金额')
    unblock_zzcode_checkout_unknown: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
        comment='自助解封码支付下单结果是否未知：1-未知，0-未标记',
    )
    channel: Mapped[str] = mapped_column(
        String(16), nullable=False, default='alipay', server_default='alipay',
        comment='支付渠道：alipay-支付宝当面付，zzcode-码支付'
    )
    pay_type: Mapped[Optional[str]] = mapped_column(
        String(16), nullable=True, comment='码支付子方式：alipay/wxpay/qqpay'
    )
    zzcode_amount_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
        comment='码支付订单金额是否已确认'
    )
    callback_merchant_id: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True, comment='创建订单时使用的回调验签商户ID'
    )
    callback_verify_key: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True, comment='创建订单时使用的回调验签密钥或公钥'
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default='pending', server_default='pending',
        comment='订单状态：pending-待支付，paid-已支付，expired-已过期，failed-失败'
    )
    trade_no: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, comment='上游支付交易号')
    qr_code: Mapped[Optional[str]] = mapped_column(String(512), nullable=True, comment='支付二维码内容')
    pay_target_kind: Mapped[Optional[str]] = mapped_column(
        String(16), nullable=True, comment='支付目标类型：qrcode/payurl/urlscheme'
    )
    pay_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True, comment='支付跳转或协议链接')
    ad_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True, comment='广告付款关联广告ID')
    ad_settled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, comment='广告付款结算时间')
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, comment='支付时间')
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), comment='创建时间'
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), comment='更新时间'
    )
