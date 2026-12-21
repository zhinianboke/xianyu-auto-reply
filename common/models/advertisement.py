"""
广告模型

功能：
1. 定义广告表结构（xy_advertisements）
2. 支持广告申请和管理
3. 广告类型：仪表盘轮播图、仪表盘文字广告、首页轮播图、首页文字广告
4. 审核状态：待付款、待复核、已复核
"""
from __future__ import annotations

from datetime import date
from enum import Enum

from sqlalchemy import BigInteger, Boolean, Integer, String, Text, Date, Enum as SQLEnum
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base, TimestampMixin


class AdType(str, Enum):
    """广告类型"""
    CAROUSEL = "carousel"  # 仪表盘轮播图，保留历史类型值
    TEXT = "text"  # 仪表盘文字广告，保留历史类型值
    HOME_CAROUSEL = "home_carousel"  # 首页轮播图
    HOME_TEXT = "home_text"  # 首页文字广告


class AdStatus(str, Enum):
    """审核状态"""
    UNPAID = "unpaid"  # 待付款
    PENDING = "pending"  # 待复核
    APPROVED = "approved"  # 已复核


class Advertisement(TimestampMixin, Base):
    """广告表"""
    __tablename__ = "xy_advertisements"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="广告ID")
    user_id: Mapped[int] = mapped_column(BigInteger, index=True, comment="申请用户ID")
    title: Mapped[str] = mapped_column(String(200), comment="广告标题")
    content: Mapped[str | None] = mapped_column(Text, nullable=True, comment="广告正文")
    link: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="广告链接")
    expire_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="到期日期")
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="图片URL")
    ad_type: Mapped[AdType] = mapped_column(
        SQLEnum(AdType, values_callable=lambda x: [e.value for e in x]),
        default=AdType.TEXT,
        comment="广告类型"
    )
    months: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="购买月数")
    total_amount: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="广告总费用")
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", comment="是否删除：0-正常，1-已删除")
    status: Mapped[AdStatus] = mapped_column(
        SQLEnum(AdStatus, values_callable=lambda x: [e.value for e in x]),
        default=AdStatus.UNPAID,
        comment="审核状态"
    )
    legacy_payment_pending: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="未关联旧订单的待付款口径：空=未人工切换，1=待付款，0=非待付款",
    )
    admin_expire_date_override: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", comment="管理员是否手动指定到期日期",
    )
