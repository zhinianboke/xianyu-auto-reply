"""共享状态库的带过期键值、列表与租约；仅实现项目使用的操作。"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from time import time_ns
from typing import TypeVar

from common.db.sqlite_state import sqlite_state_transaction

_Result = TypeVar("_Result")


async def _key_transaction(callback: Callable[[sqlite3.Connection, int], _Result]) -> _Result:
    """事务内初始化状态表、回收部分过期键，并执行操作。"""
    def run(conn: sqlite3.Connection) -> _Result:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS runtime_keys (
                key TEXT PRIMARY KEY, value TEXT, expires_ms INTEGER
            ) WITHOUT ROWID
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS ix_runtime_keys_expiry ON runtime_keys (expires_ms)
            WHERE expires_ms IS NOT NULL
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS runtime_list_items (
                key TEXT NOT NULL, position INTEGER NOT NULL, value TEXT NOT NULL,
                PRIMARY KEY (key, position),
                FOREIGN KEY (key) REFERENCES runtime_keys (key) ON DELETE CASCADE
            ) WITHOUT ROWID
        """)
        now = time_ns() // 1_000_000
        conn.execute("""
            DELETE FROM runtime_keys WHERE key IN (
                SELECT key FROM runtime_keys WHERE expires_ms <= ? ORDER BY expires_ms LIMIT 128
            )
        """, (now,))
        return callback(conn, now)

    return await sqlite_state_transaction(run)


class _KeyCommands:
    """操作限定在一个连接和一份时间快照；供直接调用和批处理复用。"""

    def __init__(self, conn: sqlite3.Connection, now: int):
        self.conn, self.now = conn, now

    def _find(self, key: str):
        return self.conn.execute(
            "SELECT value, expires_ms FROM runtime_keys WHERE key = ? "
            "AND (expires_ms IS NULL OR expires_ms > ?)", (key, self.now)
        ).fetchone()

    def get(self, key: str) -> str | None:
        row = self._find(key)
        if row is not None and row[0] is None:
            raise TypeError("不能将状态列表作为字符串读取")
        return row[0] if row is not None else None

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool | None:
        if ex is not None and ex <= 0:
            raise ValueError("状态有效期必须为正数")
        if nx and self._find(key) is not None:
            return None
        self.conn.execute("DELETE FROM runtime_keys WHERE key = ?", (key,))
        self.conn.execute("INSERT INTO runtime_keys VALUES (?, ?, ?)", (
            key, str(value), None if ex is None else self.now + ex * 1000,
        ))
        return True

    def delete(self, *keys: str) -> int:
        count = 0
        for key in keys:
            count += self._find(key) is not None
            self.conn.execute("DELETE FROM runtime_keys WHERE key = ?", (key,))
        return count

    def expire(self, key: str, seconds: int) -> bool:
        if self._find(key) is None:
            return False
        if seconds <= 0:
            self.delete(key)
        else:
            self.conn.execute("UPDATE runtime_keys SET expires_ms = ? WHERE key = ?",
                              (self.now + seconds * 1000, key))
        return True

    def ttl(self, key: str) -> int:
        row = self._find(key)
        if row is None:
            return -2
        return -1 if row[1] is None else (row[1] - self.now + 500) // 1000

    def delete_if_value(self, key: str, owner: str) -> bool:
        return self.get(key) == owner and bool(self.delete(key))

    def expire_if_value(self, key: str, owner: str, seconds: int) -> bool:
        return self.get(key) == owner and self.expire(key, seconds)

    def llen(self, key: str) -> int:
        row = self._find(key)
        if row is None:
            return 0
        if row[0] is not None:
            raise TypeError("不能将字符串状态作为列表读取")
        return self.conn.execute(
            "SELECT COALESCE(MAX(position) + 1, 0) FROM runtime_list_items WHERE key = ?", (key,)
        ).fetchone()[0]

    def rpush(self, key: str, value: str) -> int:
        row = self._find(key)
        if row is None:
            self.delete(key)
            self.conn.execute("INSERT INTO runtime_keys VALUES (?, NULL, NULL)", (key,))
        elif row[0] is not None:
            raise TypeError("不能将字符串状态作为列表写入")
        position = self.llen(key)
        self.conn.execute("INSERT INTO runtime_list_items VALUES (?, ?, ?)", (key, position, value))
        return position + 1

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        length = self.llen(key)
        start = max(0, start + length) if start < 0 else start
        end = end + length if end < 0 else min(end, length - 1)
        if start > end:
            return []
        return [row[0] for row in self.conn.execute(
            "SELECT value FROM runtime_list_items WHERE key = ? AND position BETWEEN ? AND ? ORDER BY position",
            (key, start, end),
        )]

    def lindex(self, key: str, index: int) -> str | None:
        length = self.llen(key)
        position = length + index if index < 0 else index
        if not 0 <= position < length:
            return None
        return self.conn.execute(
            "SELECT value FROM runtime_list_items WHERE key = ? AND position = ?", (key, position)
        ).fetchone()[0]


class _Pipeline:
    """收集一组预定义操作，并在同一状态事务内按顺序执行。"""

    def __init__(self):
        self.commands: list[tuple[Callable, tuple, dict]] = []

    async def __aenter__(self) -> _Pipeline:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.commands.clear()

    def _add(self, cmd: Callable, *args, **kwargs) -> _Pipeline:
        self.commands.append((cmd, args, kwargs))
        return self

    def get(self, key: str) -> _Pipeline:
        return self._add(_KeyCommands.get, key)

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> _Pipeline:
        return self._add(_KeyCommands.set, key, value, nx=nx, ex=ex)

    def delete(self, *keys: str) -> _Pipeline:
        return self._add(_KeyCommands.delete, *keys)

    def rpush(self, key: str, value: str) -> _Pipeline:
        return self._add(_KeyCommands.rpush, key, value)

    def expire(self, key: str, seconds: int) -> _Pipeline:
        return self._add(_KeyCommands.expire, key, seconds)

    def llen(self, key: str) -> _Pipeline:
        return self._add(_KeyCommands.llen, key)

    def lrange(self, key: str, start: int, end: int) -> _Pipeline:
        return self._add(_KeyCommands.lrange, key, start, end)

    def lindex(self, key: str, index: int) -> _Pipeline:
        return self._add(_KeyCommands.lindex, key, index)

    async def execute(self) -> list:
        commands, self.commands = self.commands, []
        if not commands:
            return []

        def run(conn: sqlite3.Connection, now: int) -> list:
            store = _KeyCommands(conn, now)
            return [cmd(store, *args, **kwargs) for cmd, args, kwargs in commands]

        return await _key_transaction(run)


class SQLiteKeyStore:
    """供服务共享的 SQLite 状态客户端；不需要维持常驻连接。"""

    async def ping(self) -> None:
        """验证状态库能够完成写事务和幂等建表。"""
        await _key_transaction(lambda _conn, _now: None)

    @staticmethod
    async def _execute(cmd: Callable, *args, **kwargs):
        return await _key_transaction(lambda conn, now: cmd(_KeyCommands(conn, now), *args, **kwargs))

    async def get(self, key: str) -> str | None:
        return await self._execute(_KeyCommands.get, key)

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool | None:
        return await self._execute(_KeyCommands.set, key, value, nx=nx, ex=ex)

    async def delete(self, *keys: str) -> int:
        return await self._execute(_KeyCommands.delete, *keys)

    async def ttl(self, key: str) -> int:
        return await self._execute(_KeyCommands.ttl, key)

    async def delete_if_value(self, key: str, owner: str) -> bool:
        """仅在持有者匹配且未过期时释放租约。"""
        return await self._execute(_KeyCommands.delete_if_value, key, owner)

    async def expire_if_value(self, key: str, owner: str, seconds: int) -> bool:
        """仅在持有者匹配且未过期时续租。"""
        return await self._execute(_KeyCommands.expire_if_value, key, owner, seconds)

    def pipeline(self, transaction: bool = True) -> _Pipeline:
        """返回批处理；SQLite 侧始终事务执行。"""
        return _Pipeline()


sqlite_key_store = SQLiteKeyStore()
