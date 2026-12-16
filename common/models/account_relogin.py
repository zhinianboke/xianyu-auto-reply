"""已有账号的账密重登计划和最近一次任务。"""
from __future__ import annotations

from datetime import datetime, time
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, JSON, String, Time
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base


class XYAccountRelogin(Base):
    __tablename__ = "xy_account_relogin"
    __table_args__ = (
        Index("idx_account_relogin_due", "enabled", "next_due_at"),
        Index("idx_account_relogin_lease", "status", "lease_until"),
    )

    account_pk: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("xy_accounts.id", ondelete="CASCADE"),
        primary_key=True, autoincrement=False,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    interval_hours: Mapped[int] = mapped_column(Integer, default=24)
    daily_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime)
    paused_reason: Mapped[str | None] = mapped_column(String(255))
    last_result: Mapped[str | None] = mapped_column(String(255))

    session_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    claim_id: Mapped[str | None] = mapped_column(String(32))
    trigger: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str | None] = mapped_column(String(32))
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
