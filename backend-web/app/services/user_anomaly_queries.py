"""异常用户只读查询：同一 SQL 快照读取资金记录和提货订单保存的上级链。"""
from __future__ import annotations

from sqlalchemy import and_, case, desc, false, func, literal, null, select, union_all

from common.models.agent_order import AGENT_PICKUP_ORDER_PREFIX, AgentOrder
from common.models.fund_flow import FundFlow
from common.models.user import User
from common.models.user_setting import UserSetting
from common.services.settlement_service import BALANCE_KEY


def pickup_order_condition():
    """返回提货链接订单条件，按原始前缀大小写匹配，兼容 MySQL 5.7/8.0。"""
    prefix = AGENT_PICKUP_ORDER_PREFIX
    return and_(
        AgentOrder.order_no.like(f"{prefix}%"),
        func.hex(func.substr(AgentOrder.order_no, 1, len(prefix))) == prefix.encode("ascii").hex().upper(),
    )


def pickup_order_users():
    """返回提货发起人与卡券货主，每个用户一行，避免重复累计资金流水。"""
    condition = pickup_order_condition()
    requesters = select(AgentOrder.user_id.label("user_id")).where(condition)
    owners = select(AgentOrder.owner_user_id.label("user_id")).where(
        condition, AgentOrder.owner_user_id.is_not(None),
    )
    return requesters.union(owners).subquery("pickup_order_users")


def user_anomaly_snapshot(check_pickup: bool, check_upstream: bool):
    """构造资金和可选上级链快照；两类行 UNION ALL，订单不与流水做乘积关联。

    Args:
        check_pickup: 是否关联原提货发起人/货主检测。
        check_upstream: 是否追加提货发起人、直接上级及二级提货货主关系。
    Returns:
        先资金后关系的流式查询；资金行按用户倒序连续，关系行去重。
    """
    statement = select(
        User.id.label("user_id"), User.username, User.email,
        UserSetting.id.label("setting_id"), UserSetting.value.label("balance"),
        FundFlow.id.label("flow_id"), FundFlow.type.label("flow_type"), FundFlow.amount,
    ).select_from(User).outerjoin(UserSetting, and_(
        UserSetting.user_id == User.id, UserSetting.key == BALANCE_KEY,
    )).outerjoin(FundFlow, FundFlow.user_id == User.id)
    if check_pickup:
        pickup_users = pickup_order_users()
        statement = statement.outerjoin(pickup_users, pickup_users.c.user_id == User.id)
        has_pickup_order = pickup_users.c.user_id.is_not(None)
    else:
        has_pickup_order = false()
    statement = statement.add_columns(has_pickup_order.label("has_pickup_order"))
    if not check_upstream:
        return statement.order_by(User.id.desc())
    financial_rows = statement.add_columns(
        literal(0).label("row_kind"), null().label("upstream_user_id"), null().label("grandparent_user_id"),
    )
    # 一级提货的直接上级就是货主；二级提货的货主才是上上级，不从当前对接关系猜历史链。
    relationship_rows = select(
        AgentOrder.user_id.label("user_id"), null().label("username"), null().label("email"),
        null().label("setting_id"), null().label("balance"), null().label("flow_id"),
        null().label("flow_type"), null().label("amount"), false().label("has_pickup_order"),
        literal(1).label("row_kind"), AgentOrder.upstream_user_id,
        case((AgentOrder.dock_level == 2, AgentOrder.owner_user_id), else_=null()).label("grandparent_user_id"),
    ).where(pickup_order_condition()).distinct()
    return union_all(financial_rows, relationship_rows).order_by("row_kind", desc("user_id"))
