"""
SQLAlchemy基类定义

功能：
1. 定义所有模型的基类Base
2. 提供时间戳混入类TimestampMixin
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, func
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql.functions import now


class Base(DeclarativeBase):
    """Base declarative class."""


@compiles(BigInteger, "sqlite")
def _compile_sqlite_big_integer(element, compiler, **kwargs) -> str:
    """SQLite INTEGER 是 64 位，且只有声明为 INTEGER 的主键可由 rowid 自增。"""
    return "INTEGER"


@compiles(now, "sqlite")
def _compile_sqlite_now(element, compiler, **kwargs) -> str:
    """数据库默认值与 ORM 更新时间均写入带六位小数的北京时间。"""
    return "(strftime('%Y-%m-%d %H:%M:%f', 'now', '+8 hours') || '000')"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

