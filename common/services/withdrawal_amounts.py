"""提现金额提示计算：只生成百分比和预计到账金额，不参与余额、流水或结算记账。"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from common.services.system_setting_validation import normalize_withdraw_fee_rate


def build_withdrawal_amounts(amount: str, fee_rate: str) -> dict[str, str]:
    """校验提现金额并计算展示用到账金额，到账金额按分四舍五入。

    Args:
        amount: 大于零、不超过10000元、最多两位小数的提现金额。
        fee_rate: 0到100之间的百分比；空值表示未配置，不扣除提示手续费。
    Returns:
        提现金额、费率、提示手续费金额及实际到账金额字符串；不读写业务数据。
    """
    amount = amount.strip()
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", amount):
        raise ValueError("提现金额必须为有效数字，且最多保留两位小数")
    gross = Decimal(amount)
    if gross <= 0:
        raise ValueError("提现金额必须大于0")
    if gross > 10000:
        raise ValueError("单次提现金额不能超过10000元")
    rate = normalize_withdraw_fee_rate(fee_rate)
    actual = (gross * (Decimal(100) - Decimal(rate or "0")) / 100).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP,
    )
    return {
        "amount": format(gross, ".2f"), "fee_rate": rate,
        "fee_amount": format(gross - actual, ".2f"), "actual_amount": format(actual, ".2f"),
    }
