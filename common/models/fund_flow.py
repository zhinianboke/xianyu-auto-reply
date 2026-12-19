"""
资金流水模型

存储用户的资金变动记录，包含发生额、余额变动、关联订单等信息
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from common.db.base_class import Base

FUND_FLOW_TYPE_DICTIONARY = "fund_flow_type"
FUND_FLOW_TYPES = ("income", "expense", "fee")
FUND_FLOW_SCENE_DICTIONARY = "fund_flow_scene"


class FundFlowScene(str, Enum):
    """资金变动触发场景；历史缺失值仅用于展示和筛选，不补造历史场景。"""

    RECHARGE = "recharge"
    ADMIN_ADJUSTMENT = "admin_adjustment"
    MEMBERSHIP_RENEWAL = "membership_renewal"
    WITHDRAWAL = "withdrawal"
    ADVERTISEMENT_INCOME = "advertisement_income"
    ADVERTISEMENT_EXPENSE = "advertisement_expense"
    CARD_COST = "card_cost"
    DOCK_COST = "dock_cost"
    DISTRIBUTION_FEE = "distribution_fee"
    LEGACY = "legacy"


FUND_FLOW_SCENE_ITEMS = (
    (FundFlowScene.RECHARGE.value, "余额充值"),
    (FundFlowScene.ADMIN_ADJUSTMENT.value, "管理员余额调整"),
    (FundFlowScene.MEMBERSHIP_RENEWAL.value, "账户续期"),
    (FundFlowScene.WITHDRAWAL.value, "余额提现"),
    (FundFlowScene.ADVERTISEMENT_INCOME.value, "广告申请收入"),
    (FundFlowScene.ADVERTISEMENT_EXPENSE.value, "广告申请支出"),
    (FundFlowScene.CARD_COST.value, "卡券成本结算"),
    (FundFlowScene.DOCK_COST.value, "对接成本结算"),
    (FundFlowScene.DISTRIBUTION_FEE.value, "分销手续费"),
    (FundFlowScene.LEGACY.value, "历史流水（场景未记录）"),
)


class FundFlow(Base):
    """资金流水表"""

    __tablename__ = "xy_fund_flows"
    __table_args__ = (
        Index("idx_ff_user_id_desc", "user_id", "id"),
        Index("idx_ff_user_type_id_desc", "user_id", "type", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True, comment="主键ID")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True, comment='用户ID')
    scene: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, comment='流水类型：资金变动触发场景字典值，历史未记录为空')
    type: Mapped[str] = mapped_column(String(32), nullable=False, comment='收支类型：income-收入，expense-支出，fee-手续费')
    amount: Mapped[str] = mapped_column(String(32), nullable=False, comment='发生额')
    balance_before: Mapped[str] = mapped_column(String(32), nullable=False, comment='发生前余额')
    balance_after: Mapped[str] = mapped_column(String(32), nullable=False, comment='发生后余额')
    order_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True, index=True, comment='关联订单ID')
    dock_record_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True, index=True, comment='关联对接记录ID')
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True, comment='流水描述')
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), comment='发生时间'
    )
