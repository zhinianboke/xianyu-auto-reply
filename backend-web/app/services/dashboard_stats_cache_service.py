"""
仪表盘统计缓存服务。

功能：
1. 按统计来源、所属用户和日期缓存真实统计结果。
2. 同一缓存键合并并发查询，不同缓存键独立加载。
3. 加载失败或取消时释放锁，不缓存错误结果。
"""
from __future__ import annotations

import asyncio
import time
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Awaitable, Callable, TypeVar

SnapshotValue = TypeVar("SnapshotValue", bound=dict)


@dataclass
class SnapshotLock:
    """统计同一缓存键正在加载或等待的调用，避免提前移除共享锁。"""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


class DashboardStatsCacheService:
    """按统计来源隔离的短 TTL 内存缓存。"""

    _snapshot_locks: dict[str, SnapshotLock] = {}
    _snapshots: dict[str, dict[str, Any]] = {}
    _snapshot_ttl_seconds = 15

    @classmethod
    def _is_valid(cls, record: dict[str, Any], *, snapshot_day: date | None = None) -> bool:
        """检查缓存是否仍在有效期内，含日期的统计需与请求日期相同。"""
        return record.get("snapshot_day") == snapshot_day and record["expires_at"] > time.monotonic()

    @classmethod
    async def get_snapshot(
        cls,
        name: str,
        loader: Callable[[], Awaitable[SnapshotValue]],
        *,
        snapshot_day: date | None = None,
    ) -> SnapshotValue:
        """按快照名称合并并发查询，使用传入的加载函数，返回独立的统计结果。"""
        cached = cls._snapshots.get(name)
        if cached is not None and cls._is_valid(cached, snapshot_day=snapshot_day):
            return deepcopy(cached["value"])

        cls._cleanup_expired_snapshots()
        shared_lock = cls._snapshot_locks.setdefault(name, SnapshotLock())
        # 登记在首次等待之前完成，清理和取消均不能移除其他调用仍使用的锁。
        shared_lock.users += 1
        try:
            async with shared_lock.lock:
                cached = cls._snapshots.get(name)
                if cached is not None and cls._is_valid(cached, snapshot_day=snapshot_day):
                    return deepcopy(cached["value"])

                value = await loader()
                cls._snapshots[name] = {
                    "value": deepcopy(value),
                    "snapshot_day": snapshot_day,
                    "expires_at": time.monotonic() + cls._snapshot_ttl_seconds,
                }
                return deepcopy(value)
        finally:
            shared_lock.users -= 1
            if not shared_lock.users:
                cls._snapshot_locks.pop(name, None)

    @classmethod
    async def get_user_limit_status(
        cls,
        user_id: int,
        loader: Callable[[], Awaitable[dict[str, int | None]]],
    ) -> dict[str, int | None]:
        """按用户独立缓存账号额度，沿用调用方传入的真实加载函数。"""
        return await cls.get_snapshot(f"user_limit:{user_id}", loader)

    @classmethod
    def _cleanup_expired_snapshots(cls) -> None:
        """在缓存缺失时移除过期结果，正在使用的锁由最后一个调用释放。"""
        now = time.monotonic()
        expired_names = [
            name
            for name, record in cls._snapshots.items()
            if record["expires_at"] <= now
        ]
        for name in expired_names:
            cls._snapshots.pop(name, None)
