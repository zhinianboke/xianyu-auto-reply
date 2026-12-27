"""SQLite 运行状态库中的原子滑动窗口与登录占位。"""
from __future__ import annotations

from collections.abc import Callable
from sqlite3 import Connection
from time import time_ns
from typing import TypeVar

from common.db.sqlite_state import sqlite_state_transaction

_Result = TypeVar("_Result")
_CLEANUP_BATCH = 256


def _now_ms() -> int:
    """返回当前 Unix 时间（毫秒），用于跨进程共享的滑动窗口。"""
    return time_ns() // 1_000_000


async def _rate_transaction(action: Callable[[Connection, int], _Result]) -> _Result:
    """在同一次写事务内按需建表、限量清理全局过期数据并执行限流操作。"""
    def execute(conn: Connection) -> _Result:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS runtime_rate_limit_events (
                bucket TEXT NOT NULL,
                member TEXT NOT NULL,
                score_ms INTEGER NOT NULL,
                expires_ms INTEGER NOT NULL,
                PRIMARY KEY (bucket, member)
            ) WITHOUT ROWID
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS ix_sqlite_rate_limits_expires
            ON runtime_rate_limit_events (expires_ms)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS ix_sqlite_rate_limits_bucket_score
            ON runtime_rate_limit_events (bucket, score_ms)
        """)
        now = _now_ms()
        # 清理其他身份已过期的数据，避免从未重试的身份永久积累。
        conn.execute("""
            DELETE FROM runtime_rate_limit_events WHERE (bucket, member) IN (
                SELECT bucket, member FROM runtime_rate_limit_events
                WHERE expires_ms <= ? ORDER BY expires_ms LIMIT ?
            )
        """, (now, _CLEANUP_BATCH))
        return action(conn, now)

    return await sqlite_state_transaction(execute)


def _prune_bucket(conn: Connection, key: str, cutoff: int) -> None:
    """完整清除当前窗口已失效的记录，不受全局分批清理上限影响。"""
    conn.execute("DELETE FROM runtime_rate_limit_events WHERE bucket = ? AND score_ms <= ?", (key, cutoff))


async def sqlite_sliding_window_limit(
    key: str, request_id: str, window_ms: int, maximum: int,
) -> tuple[int, int, int]:
    """原子判断一个身份，返回放行标记、剩余额度及重试间隔（毫秒）。"""
    def check(conn: Connection, now: int) -> tuple[int, int, int]:
        _prune_bucket(conn, key, now - window_ms)
        count, oldest, duplicate = conn.execute("""
            SELECT COUNT(*), MIN(score_ms), MAX(member = ?)
            FROM runtime_rate_limit_events WHERE bucket = ?
        """, (request_id, key)).fetchone()
        if duplicate:
            return (1, max(0, maximum - count), 0)
        if count >= maximum:
            return (0, 0, max(1, oldest + window_ms - now))
        conn.execute("""
            INSERT INTO runtime_rate_limit_events (bucket, member, score_ms, expires_ms)
            VALUES (?, ?, ?, ?)
        """, (key, request_id, now, now + window_ms))
        return (1, maximum - count - 1, 0)

    return await _rate_transaction(check)


async def sqlite_reserve_login_attempt(
    keys: tuple[str, ...], request_id: str, window_ms: int, ip_limit: int, identity_limit: int,
) -> int:
    """整组检查后再占位；返回阻塞键的 1 基序号，0 表示已成功占位。"""
    pending = f"p:{request_id}"

    def reserve(conn: Connection, now: int) -> int:
        for position, key in enumerate(keys, start=1):
            _prune_bucket(conn, key, now - window_ms)
            count, reserved = conn.execute("""
                SELECT COUNT(*), MAX(member = ?) FROM runtime_rate_limit_events WHERE bucket = ?
            """, (pending, key)).fetchone()
            if not reserved and count >= (ip_limit if position == 1 else identity_limit):
                return position
        conn.executemany("""
            INSERT INTO runtime_rate_limit_events (bucket, member, score_ms, expires_ms)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(bucket, member) DO NOTHING
        """, [(key, pending, now, now + window_ms) for key in keys])
        return 0

    return await _rate_transaction(reserve)


async def sqlite_finish_login_attempt(
    keys: tuple[str, ...], request_id: str, window_ms: int, *, success: bool,
    capture: bool, clear_snapshot: tuple[tuple[str, ...], ...] | None,
) -> tuple[tuple[str, ...], ...]:
    """完成占位并按需捕获失败；成功只清除快照中的失败，不触碰其他在途请求。"""
    pending = f"p:{request_id}"
    failed = f"f:{request_id}"

    def finish(conn: Connection, now: int) -> tuple[tuple[str, ...], ...]:
        captured: list[tuple[str, ...]] = []
        for position, key in enumerate(keys):
            _prune_bucket(conn, key, now - window_ms)
            scores = dict(conn.execute("""
                SELECT member, score_ms FROM runtime_rate_limit_events WHERE bucket = ? AND member IN (?, ?)
            """, (key, pending, failed)))
            conn.execute("DELETE FROM runtime_rate_limit_events WHERE bucket = ? AND member = ?", (key, pending))
            score = scores.get(pending, scores.get(failed))
            if success and (clear_snapshot is not None or score is not None):
                if clear_snapshot is None:
                    conn.execute("""
                        DELETE FROM runtime_rate_limit_events WHERE bucket = ? AND member GLOB 'f:*'
                    """, (key,))
                else:
                    # 原占位可能先到期；已绑定到本次请求的快照仍可精确清除尚未过期的失败。
                    conn.executemany("""
                        DELETE FROM runtime_rate_limit_events WHERE bucket = ? AND member = ?
                    """, [(key, entry) for entry in clear_snapshot[position] if entry.startswith("f:")])
                    conn.execute(
                        "DELETE FROM runtime_rate_limit_events WHERE bucket = ? AND member = ?", (key, failed),
                    )
            elif score is not None:
                conn.execute("""
                    INSERT INTO runtime_rate_limit_events (bucket, member, score_ms, expires_ms)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(bucket, member) DO UPDATE SET
                        score_ms = excluded.score_ms, expires_ms = excluded.expires_ms
                """, (key, failed, score, score + window_ms))
            if capture:
                captured.append(tuple(row[0] for row in conn.execute("""
                    SELECT member FROM runtime_rate_limit_events WHERE bucket = ? AND member GLOB 'f:*'
                    ORDER BY score_ms, member
                """, (key,))))
        return tuple(captured)

    return await _rate_transaction(finish)
