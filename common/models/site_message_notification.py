"""站内信通知表：接收用户、标题正文快照、已读状态、UUID与北京时间。"""
from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import BigInteger, Boolean, DateTime, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base
from common.utils.time_utils import get_beijing_now_naive


class SiteMessageNotification(Base):
    """每行仅归属一位接收用户，正文为独立快照，模板修改不影响历史通知。"""

    __tablename__ = "xy_site_message_notifications"
    __table_args__ = (
        # 接收人、软删除为等值前缀，创建时间与主键支持倒序游标和同秒翻页。
        Index("idx_site_notice_owner_deleted_created", "owner_id", "is_deleted", "created_at", "id"),
        # 该窄索引覆盖未读统计所需字段，无需把标题、正文放进索引。
        Index("idx_site_notice_owner_deleted_read", "owner_id", "is_deleted", "is_read"),
        {"comment": "站内信通知表", "mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()), comment="通知UUID")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="通知接收用户ID")
    sender_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="发送管理员ID")
    title: Mapped[str] = mapped_column(String(200), nullable=False, comment="站内信标题，最多200字")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="站内信正文，最多2000字，普通文本")
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"), comment="是否已读")
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"), comment="是否已删除")
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="首次阅读北京时间")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=get_beijing_now_naive, comment="创建北京时间")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=get_beijing_now_naive, onupdate=get_beijing_now_naive, comment="更新北京时间")
