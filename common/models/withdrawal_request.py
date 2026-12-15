"""提现请求回执，与结算记录和扣款在同一事务提交。"""
from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from sqlalchemy import JSON, BigInteger, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base


class WithdrawalRequestReceipt(Base):
    """保存一次已提交的提现结果，不依赖当前费率或提现开关。"""

    __tablename__ = "xy_withdrawal_requests"
    __table_args__: ClassVar[dict[str, str]] = {
        "comment": "提现请求回执表", "mysql_engine": "InnoDB", "mysql_charset": "utf8mb4",
    }

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="按用户与请求编号生成的UUID")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="提现用户ID")
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False, comment="已确认金额与费率摘要")
    response_data: Mapped[dict | None] = mapped_column(JSON, comment="已提交的提现结果")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="申请创建北京时间")
