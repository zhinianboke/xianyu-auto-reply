"""仪表盘统计共用的日期边界、状态口径和 SQL 构造方法。"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Select, case, func, or_, select

from app.services.dashboard_totals_service import build_dashboard_user_count
from common.db.account_query_conditions import order_has_account
from common.models.user import User
from common.models.xy_account import XYAccount
from common.models.xy_keyword_rule import XYKeywordRule
from common.models.xy_order import XYOrder
from common.utils.date_filters import next_day_start
from common.utils.time_utils import get_beijing_now_naive

INACTIVE_ACCOUNT_STATUSES = ("inactive", "disabled", "suspended", "deleted")
CLOSED_ORDER_STATUSES = ("cancelled", "已关闭", "refunded", "退款成功", "已退款")
SHIPPED_ORDER_STATUSES = ("shipped", "completed", "已发货", "已完成")
PENDING_EXCLUDED_ORDER_STATUSES = (*CLOSED_ORDER_STATUSES, *SHIPPED_ORDER_STATUSES)
TODAY_AMOUNT_EXCLUDED_ORDER_STATUSES = (*CLOSED_ORDER_STATUSES, "pending_payment", "待付款")


def build_today_start(day: date | None = None) -> datetime:
    """返回所选北京时间日期的零点，未传日期时使用当前日期。"""
    if day is None:
        return get_beijing_now_naive().replace(hour=0, minute=0, second=0, microsecond=0)
    return datetime.combine(day, datetime.min.time())


def build_enabled_account_condition():
    """保留空状态及未明确停用状态的账号为启用账号。"""
    return or_(
        XYAccount.status.is_(None),
        XYAccount.status == "",
        XYAccount.status.notin_(INACTIVE_ACCOUNT_STATUSES),
    )


def build_account_totals_statement() -> Select:
    """构造账号总数与启用数，可由调用者追加所属用户和其他聚合字段。"""
    return select(
        func.count().label("total_accounts"),
        func.coalesce(func.sum(case((build_enabled_account_condition(), 1), else_=0)), 0)
        .label("active_accounts"),
    ).select_from(XYAccount)


def build_today_account_count(today_start: datetime, owner_id: int | None = None) -> Select:
    """使用原时间列范围统计当天新增账号，可按所属用户限制。"""
    statement = select(func.count()).select_from(XYAccount).where(
        XYAccount.created_at >= today_start, XYAccount.created_at < next_day_start(today_start),
    )
    if owner_id is not None:
        statement = statement.where(XYAccount.owner_id == owner_id)
    return statement


def build_today_user_count(today_start: datetime) -> Select:
    """使用原时间列范围统计当天新增用户，保留既有全局口径。"""
    return build_dashboard_user_count().where(
        User.created_at >= today_start, User.created_at < next_day_start(today_start),
    )


def build_active_keyword_count(owner_id: int | None = None) -> Select:
    """统计启用且关联真实账号的关键词，所属范围沿用关联账号的用户。"""
    statement = select(func.count()).select_from(XYKeywordRule).join(
        XYAccount, XYKeywordRule.account_pk == XYAccount.id,
    ).where(XYKeywordRule.is_active.is_(True))
    if owner_id is not None:
        statement = statement.where(XYAccount.owner_id == owner_id)
    return statement


def build_order_count_statement(owner_id: int | None, *, effective_only: bool = False) -> Select:
    """统计所属账号仍存在的全部或有效订单；owner_id 为空时统计全局。"""
    statement = select(func.count()).select_from(XYOrder).where(order_has_account())
    if owner_id is not None:
        statement = statement.where(XYOrder.owner_id == owner_id)
    if effective_only:
        statement = statement.where(XYOrder.status.notin_(CLOSED_ORDER_STATUSES))
    return statement


def build_today_order_summary_statement(today_start: datetime, today_end: datetime) -> Select:
    """按下单时间统计有归属账号的订单；金额另排除待付款订单。"""
    return select(
        func.coalesce(func.sum(case(
            (XYOrder.status.notin_(CLOSED_ORDER_STATUSES), 1), else_=0,
        )), 0).label("today_orders"),
        func.coalesce(func.sum(case(
            (XYOrder.status.in_(SHIPPED_ORDER_STATUSES), 1), else_=0,
        )), 0).label("today_shipped"),
        func.coalesce(func.sum(case(
            (XYOrder.status.notin_(PENDING_EXCLUDED_ORDER_STATUSES), 1), else_=0,
        )), 0).label("today_pending"),
        func.coalesce(func.sum(case(
            (XYOrder.status.notin_(TODAY_AMOUNT_EXCLUDED_ORDER_STATUSES), XYOrder.amount), else_=0,
        )), 0).label("today_amount"),
    ).select_from(XYOrder).where(
        XYOrder.placed_at >= today_start, XYOrder.placed_at < today_end, order_has_account(),
    )
