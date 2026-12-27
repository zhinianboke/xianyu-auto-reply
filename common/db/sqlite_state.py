"""SQLite 状态库事务；与主库分离，允许主库持有写锁时独立更新协调状态。"""
from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from time import monotonic, sleep
from typing import TypeVar

from common.core.config import get_settings
from common.utils.async_cleanup import complete_before_cancellation

_Result = TypeVar("_Result")
_SQLITE_BUSY_WAIT_SECONDS = 5.0


def _execute_with_busy_retry(connection: sqlite3.Connection, statement: str) -> sqlite3.Cursor:
    """对 SQLite 锁竞争进行有界重试；只用于尚未执行事务回调的初始化语句。"""
    deadline = monotonic() + _SQLITE_BUSY_WAIT_SECONDS
    delay = 0.005
    while True:
        try:
            return connection.execute(statement)
        except sqlite3.OperationalError as exc:
            error_code = getattr(exc, "sqlite_errorcode", None)
            is_lock_contention = (
                error_code is not None and (error_code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            ) or "database is locked" in str(exc).lower() or "database is busy" in str(exc).lower()
            remaining = deadline - monotonic()
            if not is_lock_contention or remaining <= 0:
                raise
            sleep(min(delay, remaining))
            delay = min(delay * 2, 0.2)


def sqlite_state_path() -> Path:
    """从 SQLite 主库路径派生同目录的共享状态文件。"""
    path = get_settings().sqlite_database_path
    return path.with_name(path.name + ".state.sqlite3")


def _run_transaction(path: Path, callback: Callable[[sqlite3.Connection], _Result]) -> _Result:
    """在独立连接上执行单个写事务；失败时回滚，不自动重放已执行的事务。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=1, isolation_level=None)) as connection:
        connection.execute("PRAGMA busy_timeout=1000")
        # SQLite 只能在事务外切换外键约束；放在 BEGIN IMMEDIATE 前，
        # 确保共享状态库中 runtime_keys 的级联清理确实生效。
        connection.execute("PRAGMA foreign_keys=ON")
        mode = _execute_with_busy_retry(connection, "PRAGMA journal_mode").fetchone()[0]
        if mode.lower() != "wal":
            mode = _execute_with_busy_retry(connection, "PRAGMA journal_mode=WAL").fetchone()[0]
            if mode.lower() != "wal":
                raise RuntimeError("SQLite 状态库无法启用 WAL，请检查数据库目录")
        with connection:
            _execute_with_busy_retry(connection, "BEGIN IMMEDIATE")
            return callback(connection)


async def sqlite_state_transaction(callback: Callable[[sqlite3.Connection], _Result]) -> _Result:
    """在线程中运行状态事务，调用被取消时仍等待提交/回滚及连接释放。"""
    return await complete_before_cancellation(
        asyncio.to_thread(_run_transaction, sqlite_state_path(), callback),
        operation="SQLite 共享状态事务",
    )
