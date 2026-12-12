"""用户异常类型字典：仅由 Backend-Web 的统一启动自检插入缺失记录。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncConnection

from common.db.idempotent_insert import insert_defaults
from common.models.data_dictionary import XYDataDictionary
from common.utils.time_utils import get_beijing_now_naive

USER_ANOMALY_DICTIONARY = "user_anomaly_type"
BALANCE_FLOW_MISMATCH = "balance_flow_mismatch"
PICKUP_ORDER_NONZERO_BALANCE = "pickup_order_nonzero_balance"
PICKUP_UPSTREAM_BALANCE_MISMATCH = "pickup_upstream_balance_mismatch"
USER_ANOMALY_DICTIONARY_ITEMS = (
    (BALANCE_FLOW_MISMATCH, "余额与流水不匹配", 10),
    (PICKUP_ORDER_NONZERO_BALANCE, "提货链接代销用户余额不为 0", 20),
    (PICKUP_UPSTREAM_BALANCE_MISMATCH, "提货用户上级余额与流水不匹配", 40),
)
USER_ANOMALY_TYPES = tuple(value for value, _, _ in USER_ANOMALY_DICTIONARY_ITEMS)


async def ensure_user_anomaly_dictionary(conn: AsyncConnection) -> None:
    """在初始化事务中补齐异常类型，保留已有中文名称、排序和启用状态。

    Args:
        conn: Backend-Web 统一初始化入口提供的数据库连接。
    Returns:
        无返回值；不改写用户余额、流水、代销订单或历史字典。
    """
    now = get_beijing_now_naive()
    for value, label, sort_order in USER_ANOMALY_DICTIONARY_ITEMS:
        await insert_defaults(conn, XYDataDictionary.__table__, {
            "dict_type": USER_ANOMALY_DICTIONARY,
            "dict_value": value,
            "dict_label": label,
            "sort_order": sort_order,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }, ("dict_type", "dict_value"))
    logger.info("用户异常类型字典自检完成")
