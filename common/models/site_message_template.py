"""站内信模板模型：管理员共享模板，UUID 主键、北京时间和软删除。"""
from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import BigInteger, Boolean, DateTime, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base
from common.utils.time_utils import get_beijing_now_naive


class SiteMessageTemplate(Base):
    """系统级站内信模板表；owner_id 记录创建管理员，不向普通用户开放。"""

    __tablename__ = "xy_site_message_templates"
    __table_args__ = (
        Index("idx_site_template_deleted_created_id", "is_deleted", "created_at", "id"),
        {"comment": "站内信模板表", "mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()), comment="模板UUID")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="创建管理员ID")
    title: Mapped[str] = mapped_column(String(200), nullable=False, comment="模板标题，最多200字")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="模板正文，最多2000字，普通文本")
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"), comment="是否已删除")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=get_beijing_now_naive, comment="创建北京时间")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=get_beijing_now_naive, onupdate=get_beijing_now_naive, comment="更新北京时间")
