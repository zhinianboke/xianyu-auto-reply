"""SQLite 共用数据库的事务化启动自检：只补齐缺失结构与默认数据。"""
from __future__ import annotations

from re import fullmatch
from typing import TYPE_CHECKING

from loguru import logger
from sqlalchemy import Column, DefaultClause, Index, UniqueConstraint, inspect, or_, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.schema import CreateColumn
from sqlalchemy.sql.elements import TextClause

from common.db.advertisement_schema import ensure_sqlite_advertisement_defaults
from common.db.api_keyword_schema import ensure_api_keyword_schema
from common.db.auth_security_schema import ensure_auth_security_schema
from common.db.auto_relist_schema import recover_expired_publish_events
from common.db.base_class import Base
from common.db.default_publish_addresses import (
    REMOVED_PUBLISH_ADDRESS_PREFIXES,
    build_default_publish_addresses,
)
from common.db.fund_flow_schema import ensure_fund_flow_schema
from common.db.idempotent_insert import insert_defaults
from common.db.notification_schema import ensure_monitor_email_operation
from common.db.payment_schema import ensure_payment_order_dictionaries, ensure_self_unblock_dictionary
from common.db.registration_log_schema import ensure_registration_log_schema
from common.db.sqlite_legacy_tables import activation_logs, message_filters
from common.models.auto_rate_config import AutoRateConfig
from common.models.fund_flow import FundFlow
from common.models.order_full_sync import OrderFullSyncRecord
from common.models.popup_announcement import PopupAnnouncement
from common.models.publish_address import PublishAddress
from common.models.scheduled_red_flower_log import ScheduledRedFlowerLog
from common.models.scheduled_task import ScheduledTask
from common.models.system_setting import SystemSetting
from common.models.token_cache import TokenCache
from common.models.user import User, UserRole, UserStatus
from common.models.withdrawal_request import WithdrawalRequestReceipt
from common.utils.security import generate_secret_key, get_password_hash
from common.utils.time_utils import get_beijing_now_naive

if TYPE_CHECKING:
    from common.db.init_database import DatabaseInitializer

# 部分历史模型没有从 common.models 统一导出；在这里显式注册。
_ADDITIONAL_TABLES = (
    activation_logs, message_filters, AutoRateConfig.__table__, FundFlow.__table__, OrderFullSyncRecord.__table__,
    PopupAnnouncement.__table__, ScheduledRedFlowerLog.__table__, TokenCache.__table__,
    WithdrawalRequestReceipt.__table__,
)
_ADDRESS_REMARK = "系统初始化默认地址"


def _add_column(conn: Connection, table, column) -> None:
    """安全地追加旧库缺少的列；历史时间/审计内容无默认值时不补造。"""
    copy = Column(column.name, column.type, nullable=column.nullable)
    server_default = getattr(column.server_default, "arg", None)
    if isinstance(server_default, str):
        copy.server_default = DefaultClause(server_default)
    elif isinstance(server_default, TextClause) and fullmatch(r"[+-]?[0-9]+", server_default.text.strip()):
        # SQLAlchemy 的 text("0") 等整数字面量可用于 SQLite ALTER TABLE ADD COLUMN。
        copy.server_default = DefaultClause(server_default)
    elif column.default is not None and column.default.is_scalar:
        value = column.default.arg
        if isinstance(value, (str, int, float)):
            copy.server_default = DefaultClause(str(int(value) if isinstance(value, bool) else value))
    if copy.server_default is None:
        # SQLite ALTER 不支持动态默认值；也不能为已有行凭空补造创建时间等历史字段。
        copy.nullable = True
    preparer = conn.dialect.identifier_preparer
    definition = CreateColumn(copy).compile(dialect=conn.dialect)
    conn.exec_driver_sql(f"ALTER TABLE {preparer.format_table(table)} ADD COLUMN {definition}")
    logger.info("SQLite 已补齐字段：{}.{}", table.name, column.name)


def _ensure_indexes(conn: Connection, table) -> None:
    """缺失索引按模型补齐；保留历史索引及记录，同名但结构不兼容时明确失败。"""
    schema = inspect(conn)
    indexes = list(schema.get_indexes(table.name))
    uniques = [dict(row, unique=True) for row in schema.get_unique_constraints(table.name)]
    for index in sorted(table.indexes, key=lambda item: item.name):
        columns = list(index.columns.keys())
        existing = next((item for item in indexes if item["name"] == index.name), None)
        if existing is None:
            index.create(conn)
            logger.info("SQLite 已补齐索引：{}.{}", table.name, index.name)
        elif (existing["column_names"] != columns or bool(existing["unique"]) != bool(index.unique)
              or existing.get("dialect_options", {}).get("sqlite_where") is not None):
            raise RuntimeError(f"SQLite 索引 {table.name}.{index.name} 结构不匹配，请先备份并检查数据库")
    for constraint in (c for c in table.constraints if isinstance(c, UniqueConstraint)):
        columns = list(constraint.columns.keys())
        if any(item["column_names"] == columns and item["unique"]
               and item.get("dialect_options", {}).get("sqlite_where") is None
               for item in indexes + uniques):
            continue
        # SQLite 的索引名在数据库内全局唯一；补建的索引使用表名前缀。
        index_name = "_".join(("uq_sqlite", table.name, *columns))
        index = Index(index_name, *constraint.columns, unique=True)
        try:
            index.create(conn)
        finally:
            table.indexes.discard(index)
        logger.info("SQLite 已补齐唯一索引：{}", index_name)


def _ensure_structure(conn: Connection, legacy_table_names: dict[str, str]) -> None:
    """创建缺失表与索引，旧库有主键不匹配时拒绝启动，不重建或删除旧表。"""
    preparer = conn.dialect.identifier_preparer
    existing_tables = set(inspect(conn).get_table_names())
    for former, current in legacy_table_names.items():
        if former in existing_tables and current not in existing_tables:
            conn.exec_driver_sql(f"ALTER TABLE {preparer.quote(former)} RENAME TO {preparer.quote(current)}")
            existing_tables.remove(former)
            existing_tables.add(current)
            logger.info("SQLite 历史表已更名：{} → {}", former, current)
    for table in Base.metadata.tables.values():
        if table.autoincrement_column is not None:
            # 与 MySQL AUTO_INCREMENT 一致，不复用曾分配给已清理记录的主键。
            table.dialect_options["sqlite"]["autoincrement"] = True
    Base.metadata.create_all(conn, checkfirst=True)
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            logger.info("SQLite 已创建表：{}", table.name)
            continue
        schema = inspect(conn)
        actual_columns = {row["name"]: row for row in schema.get_columns(table.name)}
        actual_primary = schema.get_pk_constraint(table.name)["constrained_columns"]
        expected_primary = list(table.primary_key.columns.keys())
        generated = table.autoincrement_column
        if actual_primary != expected_primary or (
            generated is not None and str(actual_columns[generated.name]["type"]) != "INTEGER"
        ):
            raise RuntimeError(f"SQLite 表 {table.name} 主键结构不匹配，请先备份并检查数据库")
        for column in table.columns:
            if column.name not in actual_columns:
                _add_column(conn, table, column)
        _ensure_indexes(conn, table)


async def _seed_publish_addresses(conn: AsyncConnection) -> None:
    """补齐发布地址默认数据，只停用原系统初始化且已废弃的地址。"""
    table = PublishAddress.__table__
    defaults = build_default_publish_addresses()
    if REMOVED_PUBLISH_ADDRESS_PREFIXES:
        await conn.execute(update(table).where(
            table.c.account_id.is_(None), table.c.remark == _ADDRESS_REMARK, table.c.is_enabled == 1,
            or_(*(table.c.search_keyword.startswith(prefix, autoescape=True)
                  for prefix in REMOVED_PUBLISH_ADDRESS_PREFIXES)),
        ).values(is_enabled=False))
    existing = set((await conn.execute(select(table.c.search_keyword).where(table.c.account_id.is_(None)))).scalars())
    rows = [
        {"name": address, "search_keyword": address, "sort_order": order, "remark": _ADDRESS_REMARK}
        for order, address in enumerate(defaults, start=1) if address not in existing
    ]
    if rows:
        await conn.execute(table.insert(), rows)


async def _seed_application(conn: AsyncConnection, initializer: DatabaseInitializer) -> None:
    """复用 MySQL 启动使用的默认数据、系统字典和配置，不覆盖用户配置。"""
    await initializer.init_data_dictionaries(conn)
    await ensure_auth_security_schema(conn)
    await ensure_fund_flow_schema(conn)
    await ensure_registration_log_schema(conn)
    await ensure_sqlite_advertisement_defaults(conn)
    await ensure_monitor_email_operation(conn)
    await ensure_payment_order_dictionaries(conn)
    await ensure_self_unblock_dictionary(conn)
    await ensure_api_keyword_schema(conn)
    now = get_beijing_now_naive()
    await recover_expired_publish_events(conn, now)
    if await conn.scalar(select(User.id).where(User.username == "admin")) is None:
        await insert_defaults(conn, User.__table__, {
            "username": "admin", "email": "admin@example.com", "password_hash": get_password_hash("admin123"),
            "role": UserRole.ADMIN, "status": UserStatus.ACTIVE, "secret_key": generate_secret_key(),
            "created_at": now, "updated_at": now,
        }, ("username",))
        logger.info("SQLite 已创建系统默认管理员")
    for key, value, description in initializer.DEFAULT_SETTINGS:
        await insert_defaults(conn, SystemSetting.__table__, {
            "key": key, "value": value, "description": description, "updated_at": now,
        }, ("key",))
    for code, name, interval, enabled, description in initializer.DEFAULT_SCHEDULED_TASKS:
        await insert_defaults(conn, ScheduledTask.__table__, {
            "task_code": code, "task_name": name, "interval_seconds": interval,
            "enabled": enabled, "description": description, "created_at": now, "updated_at": now,
        }, ("task_code",))
    await _seed_publish_addresses(conn)


async def initialize_sqlite_database(engine: AsyncEngine, initializer: DatabaseInitializer) -> None:
    """串行初始化共享 SQLite 文件；单一事务保证建表与种子失败时全部回滚。"""
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            await conn.run_sync(_ensure_structure, initializer.TABLES_TO_RENAME)
            await _seed_application(conn, initializer)
    except Exception:
        logger.exception("SQLite 数据库初始化失败，本轮变更已回滚")
        raise
    logger.info("SQLite 数据库初始化完成，共核对 {} 张表", len(Base.metadata.tables))
