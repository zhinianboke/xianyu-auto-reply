"""用户登录结果字典：由 Backend-Web 统一启动自检补齐，保留已有名称、排序和启用状态。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncConnection

from common.db.idempotent_insert import insert_defaults
from common.models.data_dictionary import XYDataDictionary
from common.utils.time_utils import get_beijing_now_naive

USER_LOGIN_RESULT_DICTIONARY = "user_login_result"
LOGIN_RESULT_SUCCESS = "success"
LOGIN_RESULT_FAILURE = "failure"
USER_LOGIN_RESULT_ITEMS = (
    (LOGIN_RESULT_SUCCESS, "成功", 10),
    (LOGIN_RESULT_FAILURE, "失败", 20),
)


async def ensure_user_login_result_dictionary(conn: AsyncConnection) -> None:
    """幂等补齐登录结果字典，异常交给统一启动入口报告。

    Args:
        conn: Backend-Web 初始化入口提供的数据库连接，字典表已完成自检。
    Returns:
        无返回值；只插入缺项，不更新配置或历史登录日志。
    """
    now = get_beijing_now_naive()
    for value, label, sort_order in USER_LOGIN_RESULT_ITEMS:
        await insert_defaults(conn, XYDataDictionary.__table__, {
            "dict_type": USER_LOGIN_RESULT_DICTIONARY,
            "dict_value": value,
            "dict_label": label,
            "sort_order": sort_order,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }, ("dict_type", "dict_value"))
    logger.info("用户登录结果字典自检完成，共 {} 项", len(USER_LOGIN_RESULT_ITEMS))
