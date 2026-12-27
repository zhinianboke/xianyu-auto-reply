"""共享数据库引擎工厂及 SQLite 连接行为。"""
from __future__ import annotations

import inspect
import sqlite3

from sqlalchemy import create_engine, event
from sqlalchemy.dialects.mysql.asyncmy import AsyncAdapt_asyncmy_connection
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from common.core.config import BaseConfig
from common.utils.time_utils import get_beijing_now_naive

_SQLITE_LOCK_TIMEOUT_SECONDS = 15


def _patch_asyncmy_ping() -> None:
    """兼容早期 SQLAlchemy 的 asyncmy pool_pre_ping 无参调用。"""
    original_ping = AsyncAdapt_asyncmy_connection.ping
    if getattr(original_ping, "_compat_patched", False):
        return
    try:
        reconnect = inspect.signature(original_ping).parameters.get("reconnect")
    except (ValueError, TypeError):
        return
    if reconnect is None or reconnect.default is not inspect.Parameter.empty:
        return

    def patched_ping(self, reconnect=False):
        return original_ping(self, reconnect)

    patched_ping._compat_patched = True
    AsyncAdapt_asyncmy_connection.ping = patched_ping


def _sqlite_connect_args(config: BaseConfig) -> dict[str, float | int]:
    """创建数据库目录并配置 SQLite 的有限锁等待。"""
    config.sqlite_database_path.parent.mkdir(parents=True, exist_ok=True)
    options: dict[str, float | int] = {"timeout": _SQLITE_LOCK_TIMEOUT_SECONDS}
    # 按需显式开始事务；Python 未来版本不再默认使用 sqlite3 的旧事务模式。
    if hasattr(sqlite3, "LEGACY_TRANSACTION_CONTROL"):
        options["autocommit"] = sqlite3.LEGACY_TRANSACTION_CONTROL
    return options


def _configure_sqlite(engine: Engine) -> None:
    """启用 WAL，并在 SQLite 上补齐北京时间和锁定读所需的连接行为。"""
    def beijing_timestamp() -> str:
        return get_beijing_now_naive().isoformat(sep=" ", timespec="microseconds")

    @event.listens_for(engine, "connect")
    def configure_connection(dbapi_connection, _connection_record):
        dbapi_connection.create_function("now", 0, beijing_timestamp)
        dbapi_connection.create_function("current_timestamp", 0, beijing_timestamp)
        cursor = dbapi_connection.cursor()
        try:
            # WAL 允许读请求与写事务并行；SQLite 同时仍只能有一个写事务。
            cursor.execute("PRAGMA journal_mode")
            if cursor.fetchone()[0].lower() != "wal":
                cursor.execute("PRAGMA journal_mode=WAL")
                if cursor.fetchone()[0].lower() != "wal":
                    raise RuntimeError("无法为 SQLite 启用 WAL，请检查数据库目录及文件权限")
        finally:
            cursor.close()

    @event.listens_for(engine, "before_execute")
    def begin_locking_read(connection, statement, _multiparams, _params, _options):
        if getattr(statement, "_for_update_arg", None) is not None:
            if not connection.connection.driver_connection.in_transaction:
                # SQLite 忽略 FOR UPDATE；先取得写事务，再读并校验当前值。
                connection.exec_driver_sql("BEGIN IMMEDIATE")

    @event.listens_for(engine, "savepoint")
    def begin_before_savepoint(connection, _name):
        if not connection.connection.driver_connection.in_transaction:
            # 外层事务不存在时，释放 SQLite 保存点会提前提交，必须先显式开启外层事务。
            connection.exec_driver_sql("BEGIN")


def create_database_async_engine(config: BaseConfig, *, isolated: bool = False) -> AsyncEngine:
    """创建应用异步引擎；独立事件循环使用小连接池并由调用方关闭。"""
    if config.db_type == "sqlite":
        engine = create_async_engine(
            config.async_database_url,
            poolclass=AsyncAdaptedQueuePool,
            pool_size=1 if isolated else 5,
            max_overflow=0,
            pool_timeout=config.db_pool_timeout,
            connect_args=_sqlite_connect_args(config),
        )
        _configure_sqlite(engine.sync_engine)
        return engine

    _patch_asyncmy_ping()
    return create_async_engine(
        config.async_database_url,
        pool_pre_ping=config.db_pool_pre_ping,
        pool_size=1 if isolated else config.db_pool_size,
        max_overflow=2 if isolated else config.db_max_overflow,
        pool_timeout=config.db_pool_timeout,
        pool_recycle=config.db_pool_recycle,
        pool_use_lifo=not isolated and config.db_pool_use_lifo,
        connect_args={"connect_timeout": config.db_connect_timeout},
    )


def create_database_sync_engine(config: BaseConfig) -> Engine:
    """为既有同步线程查询创建引擎，使用同一数据库和超时配置。"""
    if config.db_type == "sqlite":
        engine = create_engine(config.database_url, connect_args=_sqlite_connect_args(config))
        _configure_sqlite(engine)
        return engine

    connect_args = {}
    if config.sync_driver == "mysql+pymysql":
        timeout = max(config.db_connect_timeout, 1)
        connect_args = {"connect_timeout": timeout, "read_timeout": timeout, "write_timeout": timeout}
    return create_engine(config.database_url, pool_pre_ping=True, connect_args=connect_args)
