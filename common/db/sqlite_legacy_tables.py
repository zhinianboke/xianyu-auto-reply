"""主库历史原生 SQL 使用的两张表，字段与 MySQL 建表定义一致。"""
from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Table, UniqueConstraint, func

from common.db.base_class import Base


message_filters = Table(
    "xy_message_filters",
    Base.metadata,
    Column("id", Integer, primary_key=True, comment="规则ID"),
    Column("account_id", String(80), nullable=False, comment="账号标识"),
    Column("keyword", String(255), nullable=False, comment="过滤关键词"),
    Column("filter_type", String(20), nullable=False, comment="过滤类型"),
    Column("enabled", Boolean, server_default="1", comment="是否启用"),
    Column("created_at", DateTime, server_default=func.now(), comment="创建时间"),
    Column("updated_at", DateTime, server_default=func.now(), comment="更新时间"),
    Index("idx_message_filter_account", "account_id"),
    Index("idx_message_filter_keyword", "keyword"),
    UniqueConstraint("account_id", "keyword", "filter_type", name="uk_account_keyword_type"),
    comment="消息过滤规则表",
)

activation_logs = Table(
    "xy_activation_logs",
    Base.metadata,
    Column("id", Integer, primary_key=True, comment="记录ID"),
    Column("machine_id", String(32), nullable=False, comment="机器码"),
    Column("code_type", String(20), nullable=False, comment="激活码类型"),
    Column("generated_code", String(255), nullable=False, comment="生成的激活码"),
    Column("days", Integer, nullable=False, comment="有效天数"),
    Column("ip_address", String(64), comment="请求IP地址"),
    Column("created_at", DateTime, server_default=func.now(), comment="创建时间（北京时间）"),
    Index("idx_activation_machine_type_time", "machine_id", "code_type", "created_at"),
    comment="激活码生成日志表",
)
