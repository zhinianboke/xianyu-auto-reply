"""用户状态字典迁移：仅由 Backend-Web 统一启动自检补齐，保留已有名称、排序和启用状态。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncConnection

from common.db.idempotent_insert import insert_defaults
from common.models.data_dictionary import XYDataDictionary
from common.models.user import UserStatus
from common.utils.time_utils import get_beijing_now_naive

USER_STATUS_DICTIONARY = "user_status"
USER_STATUS_DICTIONARY_ITEMS = (
    (UserStatus.ACTIVE.value, "正常", 10),
    (UserStatus.INACTIVE.value, "停用", 20),
    (UserStatus.SUSPENDED.value, "封禁", 30),
    (UserStatus.DELETED.value, "已删除", 40),
)


async def ensure_user_status_dictionary(conn: AsyncConnection) -> None:
    """在统一初始化事务中幂等补齐用户状态字典。

    Args:
        conn: Backend-Web 初始化入口提供的连接，通用字典表已完成自检。
    Returns:
        无返回值；仅插入缺失项，不更新用户、已有字典及历史数据。
    """
    now = get_beijing_now_naive()
    for value, label, sort_order in USER_STATUS_DICTIONARY_ITEMS:
        await insert_defaults(conn, XYDataDictionary.__table__, {
            "dict_type": USER_STATUS_DICTIONARY,
            "dict_value": value,
            "dict_label": label,
            "sort_order": sort_order,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }, ("dict_type", "dict_value"))
    logger.info("用户状态字典自检完成，共 {} 项", len(USER_STATUS_DICTIONARY_ITEMS))
