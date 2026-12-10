"""站内信批次回执：与通知同事务保存，用于识别相同发送请求的重试。"""
from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from sqlalchemy import BigInteger, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base


class SiteMessageBatch(Base):
    """批次回执表；批次UUID由服务端生成，不对用户展示。"""

    __tablename__ = "xy_site_message_batches"
    __table_args__: ClassVar[dict[str, str]] = {
        "comment": "站内信发送批次表", "mysql_engine": "InnoDB", "mysql_charset": "utf8mb4",
    }

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="发送批次UUID")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="发送管理员ID")
    selection_digest: Mapped[str] = mapped_column(String(64), nullable=False, comment="模板与接收用户选择摘要")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="发送北京时间")
