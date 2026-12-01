"""启动时为发货超时检测补齐查询索引。"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncConnection

from common.db.query_indexes import ensure_query_indexes
from common.models.auto_reply_message_log import DELIVERY_TIMEOUT_INDEX_NAME, XYAutoReplyMessageLog


async def ensure_delivery_timeout_index(conn: AsyncConnection) -> None:
    """复用启动锁内的 DDL 连接，在线补齐发货超时查询索引，无需改写日志。"""
    await ensure_query_indexes(
        conn, XYAutoReplyMessageLog.__table__, (DELIVERY_TIMEOUT_INDEX_NAME,), label="发货超时检测",
    )
