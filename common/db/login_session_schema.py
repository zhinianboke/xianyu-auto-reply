"""登录会话版本迁移：仅由 Backend-Web 启动自检追加字段，保留历史用户数据。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy import String, inspect, text
from sqlalchemy.engine.interfaces import ReflectedColumn
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection


async def _read_version_column(conn: AsyncConnection) -> ReflectedColumn | None:
    """重新读取当前连接上的会话版本列；未建列时返回 None。"""
    columns = await conn.run_sync(lambda sync: inspect(sync).get_columns("xy_users"))
    return next((item for item in columns if item["name"] == "login_session_version"), None)


async def ensure_login_session_schema(conn: AsyncConnection) -> None:
    """幂等追加可空会话版本，兼容 MySQL 5.7/8.0 与隔离 SQLite。

    Args:
        conn: 统一启动初始化锁内提供的 DDL 连接，用户表已经存在。
    Returns:
        None；不回填或修改历史版本，字段不兼容时阻止启动。
    """
    column = await _read_version_column(conn)
    if column is None:
        definition = "VARCHAR(64) NULL"
        mysql = conn.dialect.name in {"mysql", "mariadb"}
        if mysql:
            definition += " COMMENT '登录会话版本，退出登录后撤销旧令牌'"
        try:
            await conn.execute(text(f"ALTER TABLE xy_users ADD COLUMN login_session_version {definition}"))
        except DBAPIError as exc:
            # 启动锁超时时仍继续自检；仅容许其他实例已经成功建同一列。
            if not mysql or exc.connection_invalidated or getattr(exc.orig, "args", ())[:1] != (1060,):
                raise
            logger.info("会话版本字段已由其他实例补齐，重新核对字段结构")
        else:
            logger.info("登录会话版本字段已补齐：xy_users.login_session_version，历史数据保持原样")
        column = await _read_version_column(conn)
    if (column is None or not isinstance(column["type"], String)
            or column["type"].length != 64 or not column["nullable"]):
        raise RuntimeError("登录会话版本字段结构异常，请联系管理员")
