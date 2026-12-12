"""
系统设置通用字段校验。

功能：
1. 校验日志保留天数
2. 校验金额、端口、枚举和邮箱类系统设置
3. 统一解析系统设置中的布尔值
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from common.utils.email_utils import normalize_email_address

_TRUE_SETTING_VALUES = {"true", "1", "yes", "on"}
RECHARGE_REGISTRATION_ENABLED_KEY = "user.recharge_registration_enabled"
RECHARGE_REGISTRATION_AMOUNT_KEY = "user.recharge_registration_amount"
WITHDRAW_FEE_RATE_KEY = "withdraw.fee_rate"


class RechargeRegistrationSettingError(ValueError):
    """充值注册开关或金额不满足配置约束。"""


def parse_boolean_setting(raw_value: object) -> bool:
    """解析布尔设置；空值或无法识别的值按关闭处理。

    Args:
        raw_value: 数据库字符串、布尔值或数字形式的设置值。
    Returns:
        是否为 true、1、yes 或 on，忽略大小写与首尾空格。
    """
    return str(raw_value or "").strip().lower() in _TRUE_SETTING_VALUES


def parse_log_retention_days(raw_value: str) -> tuple[int | None, str | None]:
    """解析日志保留天数，范围为 1~365。"""
    value = str(raw_value or "").strip()
    if not value.isdigit():
        return None, "日志保留天数必须为1到365之间的整数"
    retention_days = int(value)
    if not 1 <= retention_days <= 365:
        return None, "日志保留天数必须为1到365之间的整数"
    return retention_days, None


def validate_decimal_setting(
    raw_value: str,
    *,
    field_name: str,
    allow_empty: bool = True,
    strictly_positive: bool = False,
) -> str | None:
    """校验金额或费率配置，最多保留两位小数。"""
    value = str(raw_value or "").strip()
    if not value:
        return None if allow_empty else f"{field_name}不能为空"
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        return f"{field_name}必须为有效数字，且最多保留两位小数"
    if not number.is_finite() or number.as_tuple().exponent < -2:
        return f"{field_name}必须为有效数字，且最多保留两位小数"
    if strictly_positive and number <= 0:
        return f"{field_name}必须大于0，且最多保留两位小数"
    if not strictly_positive and number < 0:
        return f"{field_name}不能小于0，且最多保留两位小数"
    return None


def validate_business_setting(key: str, raw_value: str) -> str | None:
    """校验通用接口可修改的数值、枚举与邮箱设置。"""
    value = str(raw_value or "").strip()
    if key == "smtp_port" and (not value.isdigit() or not 1 <= int(value) <= 65535):
        return "SMTP端口必须为1到65535之间的整数"
    if key == "smtp_user" and value:
        _, error_message = normalize_email_address(value)
        return "发件邮箱格式不正确" if error_message else None
    if key == "withdraw.notify_email" and value:
        _, error_message = normalize_email_address(value)
        return "提现通知邮箱格式不正确" if error_message else None
    if key == "withdraw.min_amount":
        return validate_decimal_setting(value, field_name="最低提现金额")
    if key == "distribution.fee_type" and value not in {"fixed", "percent"}:
        return "手续费类型无效，请选择固定金额或按订单金额百分比"
    if key == "distribution.fee_rate":
        return validate_decimal_setting(value, field_name="手续费")
    if key == "user.renew_month_price":
        return validate_decimal_setting(value, field_name="续期单价", strictly_positive=True)
    if key == "user.register_default_days" and value and (not value.isdigit() or int(value) <= 0):
        return "注册默认天数必须为正整数，留空表示不设置到期日"
    return None


def normalize_withdraw_fee_rate(raw_value: str) -> str:
    """校验并去除提现手续费百分比的首尾空格，不换算、不舍入。

    Args:
        raw_value: 设置字符串，空字符串表示未配置。
    Returns:
        0 到 100 之间、最多两位小数的百分比字符串；非法值抛出 ValueError。
    """
    value = raw_value.strip()
    if not value:
        return ""
    if (validate_decimal_setting(value, field_name="提现手续费")
            or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value)
            or Decimal(value) > 100):
        raise ValueError("提现手续费必须为0到100之间的百分比，且最多保留两位小数")
    return value


def normalize_recharge_registration_settings(enabled_value: str, amount_value: str) -> dict[str, str]:
    """校验最终的充值注册开关和金额，返回可保存的布尔值与两位小数金额。"""
    enabled = parse_boolean_setting(enabled_value)
    amount = amount_value.strip()
    if enabled and not amount:
        raise RechargeRegistrationSettingError("开启充值注册后，请填写充值金额")
    if amount:
        error = validate_decimal_setting(amount, field_name="充值金额", strictly_positive=True)
        if error or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", amount):
            raise RechargeRegistrationSettingError("充值金额必须大于0，且最多保留两位小数")
        amount = format(Decimal(amount), ".2f")
    return {
        RECHARGE_REGISTRATION_ENABLED_KEY: "true" if enabled else "false",
        RECHARGE_REGISTRATION_AMOUNT_KEY: amount,
    }
