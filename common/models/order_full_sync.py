"""网页全量补单的持久请求回执和执行状态。"""
from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from sqlalchemy import JSON, BigInteger, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base


class OrderFullSyncRecord(Base):
    """同一账号和归属的请求号只登记一次；合并请求引用原任务，不产生第二次执行。"""

    __tablename__ = "xy_order_full_sync_records"
    __table_args__: ClassVar[tuple] = (
        Index("uk_order_full_sync_request", "account_pk", "owner_id", "request_id", unique=True),
        Index("idx_order_full_sync_active", "account_pk", "owner_id", "target_id", "created_at"),
        {"comment": "订单全量补单记录表", "mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, comment="补单记录UUID")
    account_pk: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="所属闲鱼账号行标识")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="所属用户ID")
    request_id: Mapped[str] = mapped_column(String(32), nullable=False, comment="客户端幂等请求UUID")
    target_id: Mapped[str | None] = mapped_column(String(32), comment="已合并请求所对应的执行任务UUID")
    claim_token: Mapped[str | None] = mapped_column(String(32), comment="执行器领取UUID")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, comment="排队或执行租约的北京时间截止时间")
    progress: Mapped[dict | None] = mapped_column(JSON, comment="最近一次已确认的订单同步计数")
    outcome: Mapped[dict | None] = mapped_column(JSON, comment="最终业务结果与已确认计数")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="登记北京时间")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, comment="最终结果写入北京时间")
