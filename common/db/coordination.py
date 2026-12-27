"""按服务配置提供共享状态客户端与启动检查。"""
from loguru import logger
from redis.asyncio import Redis

from common.core.config import get_settings
from common.db.redis_client import close_redis_client, get_redis_client
from common.db.sqlite_key_store import SQLiteKeyStore, sqlite_key_store
from common.db.sqlite_state import sqlite_state_path


async def get_state_client() -> Redis | SQLiteKeyStore:
    """返回 Redis 或 SQLite 状态客户端，不自动降级。"""
    if get_settings().use_redis:
        return await get_redis_client()
    return sqlite_key_store


async def initialize_state_backend() -> None:
    """启动时验证实际选中的共享状态存储；失败阻止服务启动。"""
    client = await get_state_client()
    if isinstance(client, SQLiteKeyStore):
        await client.ping()
        logger.info("SQLite 共享状态库已就绪：{}", sqlite_state_path())


async def close_state_backend() -> None:
    """仅在启用 Redis 时关闭连接池；SQLite 状态连接随事务释放。"""
    if get_settings().use_redis:
        await close_redis_client()
