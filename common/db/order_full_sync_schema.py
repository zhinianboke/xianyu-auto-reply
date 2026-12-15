"""Backend-Web 启动时幂等补齐全量补单回执结构，不清理历史。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.schema import CreateColumn

from common.models.order_full_sync import OrderFullSyncRecord


async def ensure_order_full_sync_schema(conn: AsyncConnection) -> None:
    """使用主系统启动锁内的连接建表、补列、校验主键并确保索引存在。"""
    table = OrderFullSyncRecord.__table__
    await conn.run_sync(lambda sync: table.create(sync, checkfirst=True))
    primary = await conn.run_sync(lambda sync: inspect(sync).get_pk_constraint(table.name))
    if primary["constrained_columns"] != ["id"]:
        raise RuntimeError("订单全量补单记录表主键不正确")
    columns = await conn.run_sync(lambda sync: inspect(sync).get_columns(table.name))
    names = {column["name"] for column in columns}
    quote = conn.dialect.identifier_preparer.quote
    for column in table.columns:
        if column.name not in names:
            definition = CreateColumn(column).compile(dialect=conn.dialect)
            await conn.execute(text(f"ALTER TABLE {quote(table.name)} ADD COLUMN {definition}"))
            logger.info("补齐全量补单字段：{}", column.name)
    indexes = await conn.run_sync(lambda sync: inspect(sync).get_indexes(table.name))
    index_map = {index["name"]: index for index in indexes}
    for index in table.indexes:
        existing = index_map.get(index.name)
        if existing is None:
            await conn.run_sync(lambda sync, index=index: index.create(sync, checkfirst=True))
        elif (existing["column_names"] != [column.name for column in index.columns]
              or bool(existing["unique"]) != bool(index.unique)):
            raise RuntimeError(f"订单全量补单记录表索引不正确：{index.name}")
    logger.info("订单全量补单回执结构自检完成")
