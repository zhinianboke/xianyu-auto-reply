"""站内信模板、通知与发送批次迁移：仅由 Backend-Web 启动自检，保留历史数据。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.schema import CreateColumn

from common.models.site_message_batch import SiteMessageBatch
from common.models.site_message_notification import SiteMessageNotification
from common.models.site_message_template import SiteMessageTemplate


async def _ensure_site_message_table(conn: AsyncConnection, table) -> None:
    """共用启动连接幂等补齐指定站内信表；固定ORM定义，不接收业务SQL输入。"""
    await conn.run_sync(lambda sync: table.create(sync, checkfirst=True))
    primary_key = await conn.run_sync(lambda sync: inspect(sync).get_pk_constraint(table.name))
    if primary_key.get("constrained_columns") != ["id"]:
        raise RuntimeError(f"{table.comment}主键结构无效，请备份后修复")
    columns = await conn.run_sync(lambda sync: inspect(sync).get_columns(table.name))
    existing = {column["name"] for column in columns}
    preparer = conn.dialect.identifier_preparer
    for column in table.columns:
        if column.name in existing:
            continue
        # 旧记录缺失的正文、归属和时间保持 NULL，不补造历史内容；软删除默认正常。
        copy = column._copy()
        if column.name not in ("is_deleted", "is_read"):
            copy.nullable, copy.default, copy.server_default = True, None, None
        definition = str(CreateColumn(copy).compile(dialect=conn.dialect))
        await conn.execute(text(f"ALTER TABLE {preparer.quote(table.name)} ADD COLUMN {definition}"))
        logger.info("站内信字段已补齐：{}.{}", table.name, column.name)
    indexes = await conn.run_sync(lambda sync: inspect(sync).get_indexes(table.name))
    by_name = {index["name"]: index for index in indexes}
    for index in table.indexes:
        if index.name in by_name:
            actual = by_name[index.name]
            if actual["column_names"] != [column.name for column in index.columns] or actual.get("unique"):
                raise RuntimeError(f"{table.comment}索引 {index.name} 结构无效，请备份后修复")
        else:
            await conn.run_sync(lambda sync, index=index: index.create(sync, checkfirst=True))
            logger.info("站内信索引已补齐：{}", index.name)
    logger.info("{}字段和索引自检完成，历史数据保持不变", table.comment)


async def ensure_site_message_template_schema(conn: AsyncConnection) -> None:
    """统一补齐模板、通知和批次表；参数为Backend-Web启动锁内连接，无返回值。"""
    for table in (SiteMessageTemplate.__table__, SiteMessageNotification.__table__, SiteMessageBatch.__table__):
        await _ensure_site_message_table(conn, table)
