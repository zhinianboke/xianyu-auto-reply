"""公开自助解封：校验双标识、按系统金额下单、凭随机凭证查询真实付款结果。"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import NamedTuple

from sqlalchemy import select

from app.services.advertisement_orders import payment_expired
from app.services.alipay_service import AlipayService
from app.services.payment_checkout_service import PaymentCheckoutService
from app.services.payment_config_service import CHANNEL_ZZCODE
from app.services.self_unblock_settlement import find_unblock_user
from common.models.data_dictionary import XYDataDictionary
from common.models.recharge_order import (
    PAYMENT_ORDER_UNBLOCK,
    SELF_UNBLOCK_RESULT_DICT,
    UNBLOCK_ALREADY_ACTIVE,
    UNBLOCK_ENABLED,
    RechargeOrder,
)
from common.models.system_setting import SystemSetting
from common.services.system_setting_validation import (
    RECHARGE_REGISTRATION_AMOUNT_KEY,
    RECHARGE_REGISTRATION_ENABLED_KEY,
    normalize_recharge_registration_settings,
    parse_boolean_setting,
)
from common.utils.email_utils import normalize_email_address
from common.utils.payment_amount import normalize_zzcode_amount
from common.utils.time_utils import get_beijing_now_naive


class SelfUnblockRejected(ValueError):
    """可直接展示的自助解封业务拒绝。"""

    def __init__(self, message: str, code: int = 40001) -> None:
        """保存中文提示和业务错误码。"""
        super().__init__(message)
        self.code = code


class UnblockIdentity(NamedTuple):
    """保存验证后的输入与可选关联用户；单项输入的用户编号始终为空。"""

    username: str
    email: str
    user_id: int | None


class SelfUnblockService(PaymentCheckoutService):
    """复用充值支付链路，所有解封订单独立类型分流，查询不返回用户或订单主键。"""

    async def get_configured_amount(self) -> str:
        """读取并校验当前开关及解封金额，不读取或返回支付密钥。"""
        rows = await self.session.execute(select(SystemSetting.key, SystemSetting.value).where(
            SystemSetting.key.in_((RECHARGE_REGISTRATION_ENABLED_KEY, RECHARGE_REGISTRATION_AMOUNT_KEY))
        ))
        settings = dict(rows.all())
        if not parse_boolean_setting(settings.get(RECHARGE_REGISTRATION_ENABLED_KEY)):
            raise SelfUnblockRejected("自助解封暂未开启，请联系管理员")
        try:
            values = normalize_recharge_registration_settings(
                settings[RECHARGE_REGISTRATION_ENABLED_KEY], settings.get(RECHARGE_REGISTRATION_AMOUNT_KEY, ""),
            )
            amount = normalize_zzcode_amount(values[RECHARGE_REGISTRATION_AMOUNT_KEY])
        except ValueError as exc:
            raise SelfUnblockRejected("自助解封金额未配置或不合法，请联系管理员") from exc
        if len(amount) > 32:
            raise SelfUnblockRejected("解封金额超出支付订单支持范围，请联系管理员")
        return amount

    async def get_options(self) -> dict:
        """返回可公开的金额与支付方式，不返回商户密钥。"""
        amount = await self.get_configured_amount()
        try:
            return {**await self.config.get_options(), "amount": amount}
        except ValueError as exc:
            raise SelfUnblockRejected(str(exc)) from exc

    async def check_identity(self, username: str, email: str) -> UnblockIdentity:
        """仅双标识查库校验一致性，单标识不查询用户存在性。"""
        username = username.strip()
        email = email.strip()
        if not username and not email:
            raise SelfUnblockRejected("请填写用户名或邮箱")
        if len(username) > 64:
            raise SelfUnblockRejected("用户名不能超过64个字符")
        if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in username):
            raise SelfUnblockRejected("用户名包含无效字符")
        if email:
            normalized_email, error = normalize_email_address(email)
            if error:
                raise SelfUnblockRejected(error)
            email = normalized_email or ""
        user_id = None
        if username and email:
            user = await find_unblock_user(self.session, username, email)
            if user is None:
                raise SelfUnblockRejected("邮箱和用户名不匹配")
            user_id = user.id
        return UnblockIdentity(username, email, user_id)

    async def create_order(self, username: str, email: str, pay_type: str | None) -> dict:
        """以服务端识别出的用户绑定订单；单项输入的下单响应不暴露是否匹配。"""
        amount = await self.get_configured_amount()
        identity = await self.check_identity(username, email)
        target_id = identity.user_id
        if target_id is None:
            # 单项标识也在下单时固定目标；未匹配的订单保持匿名，结算时不再补绑。
            target = await find_unblock_user(self.session, identity.username, identity.email)
            target_id = target.id if target is not None else None
        query_token = secrets.token_urlsafe(32)
        extra = {
            "order_type": PAYMENT_ORDER_UNBLOCK,
            "unblock_username": identity.username or None,
            "unblock_email": identity.email or None,
            "unblock_token_hash": hashlib.sha256(query_token.encode()).hexdigest(),
            "unblock_requested_amount": amount,
            "created_at": get_beijing_now_naive(),
        }
        order_no = AlipayService.generate_order_no()
        if await self.config.get_channel() == CHANNEL_ZZCODE:
            result = await self._create_zzcode_order(
                target_id, order_no, amount, pay_type, extra=extra, subject="自助解封",
            )
        else:
            if pay_type is not None:
                raise SelfUnblockRejected("支付方式已变更，请重新加载解封页面")
            result = await self._create_alipay_order(target_id, order_no, amount, extra=extra, subject="自助解封")
        # 下单结果未知也保留已落库订单的查询凭证，避免引导用户重复支付。
        order = await self._read_order(order_no, extra["unblock_token_hash"])
        if order is not None:
            result["data"] = {**await self._public_payment_data(order), "query_token": query_token}
        elif result["success"]:
            raise RuntimeError("解封支付订单下单后不存在")
        return result

    async def get_status(self, order_no: str, query_token: str) -> dict:
        """凭匹配的查询凭证返回结果；仅补结算此前已验签并保存的付款通知。"""
        token_hash = hashlib.sha256(query_token.encode()).hexdigest()
        order = await self._read_order(order_no, token_hash)
        if order is None:
            raise SelfUnblockRejected("订单不存在或查询凭证无效")
        if (order.channel == CHANNEL_ZZCODE and order.status != "paid"
                and order.trade_no and order.unblock_paid_amount
                and (order.unblock_zzcode_checkout_unknown or payment_expired(order))):
            # 不重新下单、不依据浏览器传值启用用户；独立锁读后只消费已有验签结果。
            await self._settle_saved_zzcode_payment(order_no, order.trade_no)
            order = await self._read_order(order_no, token_hash)
            if order is None:
                raise SelfUnblockRejected("订单不存在或查询凭证无效")
        return await self._public_payment_data(order)

    async def _read_order(self, order_no: str, token_hash: str) -> RechargeOrder | None:
        """读取同一业务类型订单并恒定时间核对凭证哈希。"""
        order = await self.session.scalar(select(RechargeOrder).where(
            RechargeOrder.order_no == order_no, RechargeOrder.order_type == PAYMENT_ORDER_UNBLOCK,
        ).execution_options(populate_existing=True))
        return order if order and hmac.compare_digest(order.unblock_token_hash or "", token_hash) else None

    async def _public_payment_data(self, order: RechargeOrder) -> dict:
        """序列化公开订单结果；付款与解封分别展示，结果名称读取数据库字典。"""
        status = "expired" if order.status == "pending" and payment_expired(order) else order.status
        message = None
        if status == "paid":
            label = await self.session.scalar(select(XYDataDictionary.dict_label).where(
                XYDataDictionary.dict_type == SELF_UNBLOCK_RESULT_DICT,
                XYDataDictionary.dict_value == order.unblock_result,
            ))
            if label:
                next_step = "请前往登录" if order.unblock_result in {UNBLOCK_ENABLED, UNBLOCK_ALREADY_ACTIVE} else "请联系管理员核查"
                message = f"支付成功，{label}，{next_step}"
            else:
                message = "支付成功，解封结果暂无法展示，请联系管理员核查"
        elif order.trade_no:
            message = "已收到支付通知，解封结果暂未确认，请勿重复付款。"
        payable = status == "pending" and not order.trade_no
        return {
            "order_no": order.order_no, "amount": order.amount, "status": status,
            "channel": order.channel, "pay_type": order.pay_type,
            "pay_target_kind": order.pay_target_kind if payable else None,
            "qr_code": order.qr_code if payable else None,
            "pay_url": order.pay_url if payable else None,
            "account_enabled": order.unblock_result in {UNBLOCK_ENABLED, UNBLOCK_ALREADY_ACTIVE},
            "result_message": message,
        }
