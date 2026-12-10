"""付款订单查询使用的字典默认项；中文名称仅在启动时补齐，查询读取数据库现值。"""
from __future__ import annotations

PAYMENT_ORDER_DICTIONARIES = {
    "payment_order_type": {
        "recharge": "余额充值", "ad": "广告付款", "unblock": "自助解封",
    },
    "payment_channel": {"alipay": "支付宝当面付", "zzcode": "码支付"},
    "zzcode_pay_type": {"alipay": "支付宝", "wxpay": "微信支付", "qqpay": "QQ钱包"},
    "payment_order_status": {
        "pending": "待支付", "paid": "已支付", "expired": "已过期", "failed": "失败",
    },
}
