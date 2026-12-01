"""为耗时只读查询设置 MySQL 服务端执行时限，配合调用方的异步取消。"""
from __future__ import annotations

import math

from sqlalchemy import Select
from sqlalchemy.exc import DBAPIError


def with_select_timeout(statement: Select, timeout_seconds: float) -> Select:
    """给 SELECT 添加 MySQL 执行时限，不改变其他数据库方言生成的 SQL。

    Args:
        statement: 待执行的只读 SELECT。
        timeout_seconds: 剩余执行预算，必须为有限正数，单位为秒。
    Returns:
        带 MAX_EXECUTION_TIME 提示的查询。该提示不能代替调用方的超时保护；
        不支持此提示的数据库版本仍由调用方取消查询。
    """
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("只读查询执行时限必须为有限正数")
    milliseconds = max(1, math.floor(timeout_seconds * 1000))
    return statement.prefix_with(f"/*+ MAX_EXECUTION_TIME({milliseconds}) */", dialect="mysql")


def is_select_timeout_error(exc: BaseException) -> bool:
    """检查 MySQL 是否因只读执行时限终止查询，其他数据库错误保留原原因。

    Args:
        exc: SQLAlchemy 包装的数据库异常。
    Returns:
        True 表示 MySQL 的 ER_QUERY_TIMEOUT（3024），不用于识别连接或锁超时。
    """
    return isinstance(exc, DBAPIError) and bool(exc.orig.args) and exc.orig.args[0] == 3024
