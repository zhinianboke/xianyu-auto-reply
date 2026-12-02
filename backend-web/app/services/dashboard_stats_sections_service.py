"""按查询来源独立加载、缓存和限时执行仪表盘统计。"""
from __future__ import annotations

import asyncio
import time
from datetime import date, datetime

from loguru import logger
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.auto_reply_stats_service import AutoReplyStatsService
from app.services.dashboard_stats_cache_service import DashboardStatsCacheService
from app.services.dashboard_stats_queries import (
    build_account_totals_statement,
    build_active_keyword_count,
    build_order_count_statement,
    build_today_account_count,
    build_today_order_summary_statement,
    build_today_start,
    build_today_user_count,
)
from app.services.dashboard_totals_service import build_dashboard_user_count
from common.db.query_conditions import not_deleted
from common.db.query_limits import is_select_timeout_error, with_select_timeout
from common.db.retry import with_db_retry
from common.db.session import async_session_maker
from common.models.agent_order import AgentOrder
from common.models.card import Card
from common.models.user import User
from common.models.xy_account import XYAccount
from common.models.xy_keyword_rule import XYKeywordRule
from common.models.xy_order import XYOrder
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.date_filters import next_day_start

SECTION_QUERY_TIMEOUT = 20
EFFECTIVE_ORDERS_TIMEOUT = 60
ORDER_COUNT_FIELDS = {"all-orders": "all_orders", "effective-orders": "total_orders"}


class DashboardStatsSectionsService:
    """无请求会话的统计服务，每个来源使用独立只读数据库会话。"""

    SECTION_LABELS = {
        "accounts": "账号统计", "keywords": "关键词统计", "orders": "订单总数",
        "all-orders": "全部订单", "effective-orders": "有效订单",
        "users": "用户统计", "cards": "卡券统计", "replies": "回复统计",
        "personal-replies": "个人回复统计", "limits": "账号额度",
        "today-orders": "今日订单", "today-agent-orders": "今日代理订单",
        "today-users": "今日用户", "today-accounts": "今日账号",
        "account-totals": "个人基础统计",
    }
    DATED_SECTIONS = {
        "accounts", "users", "replies", "personal-replies", "today-orders", "today-agent-orders",
        "today-users", "today-accounts",
    }

    async def get_section(
        self, section: str, owner_id: int | None = None, day: date | None = None,
    ) -> dict[str, int | float | None]:
        """按来源、所属用户和日期返回真实统计，失败抛出异常供接口展示。"""
        if section not in self.SECTION_LABELS:
            raise ValueError("统计区块不存在")
        if section in {"limits", "personal-replies", "account-totals"} and owner_id is None:
            raise ValueError("统计用户不能为空")
        if owner_id is not None and owner_id <= 0:
            raise ValueError("统计用户不正确")
        if owner_id is not None and section in {"users", "cards", "today-agent-orders", "today-users"}:
            raise ValueError("该统计区块仅支持全局统计")

        if section == "orders":
            # 旧接口继续返回两个字段，并与独立接口共用各自的缓存与查询时限。
            all_orders = await self.get_section("all-orders", owner_id=owner_id, day=day)
            effective_orders = await self.get_section("effective-orders", owner_id=owner_id, day=day)
            return {**all_orders, **effective_orders}

        today_start = build_today_start(day)
        snapshot_day = today_start.date() if section in self.DATED_SECTIONS else None
        scope_key = str(owner_id) if owner_id is not None else "global"
        date_key = snapshot_day.isoformat() if snapshot_day is not None else "all"
        key = f"dashboard:{section}:{scope_key}:{date_key}"
        started = time.monotonic()
        timeout = EFFECTIVE_ORDERS_TIMEOUT if section == "effective-orders" else SECTION_QUERY_TIMEOUT
        log = logger.bind(operation="dashboard_stats", section=section, owner_id=owner_id)
        log.info("仪表盘{}开始，owner_id={}，day={}", self.SECTION_LABELS[section], owner_id, snapshot_day)
        try:
            async with asyncio.timeout(timeout):
                result = await DashboardStatsCacheService.get_snapshot(
                    key, lambda: self._load_section(section, owner_id, today_start, started + timeout),
                    snapshot_day=snapshot_day,
                )
        except TimeoutError as exc:
            log.opt(exception=exc).error(
                "仪表盘{}超时，owner_id={}，耗时={:.3f}秒", self.SECTION_LABELS[section], owner_id,
                time.monotonic() - started,
            )
            raise TimeoutError(f"{self.SECTION_LABELS[section]}查询超时，请稍后重试") from exc
        except asyncio.CancelledError:
            log.warning("仪表盘{}取消，owner_id={}，耗时={:.3f}秒", self.SECTION_LABELS[section], owner_id,
                        time.monotonic() - started)
            raise
        except Exception:
            log.exception("仪表盘{}失败，owner_id={}，耗时={:.3f}秒", self.SECTION_LABELS[section], owner_id,
                          time.monotonic() - started)
            raise
        log.info("仪表盘{}完成，owner_id={}，耗时={:.3f}秒，结果={}", self.SECTION_LABELS[section], owner_id,
                 time.monotonic() - started, result)
        return result

    @with_db_retry(max_retries=1, initial_delay=0.2)
    async def _load_section(
        self, section: str, owner_id: int | None, today_start: datetime, deadline: float,
    ) -> dict[str, int | float | None]:
        """每次加载或连接重试创建独立会话，关闭后才返回缓存结果。"""
        loaders = {
            "accounts": self._load_accounts, "keywords": self._load_keywords,
            "users": self._load_users, "cards": self._load_cards, "replies": self._load_replies,
            "personal-replies": self._load_replies, "limits": self._load_limits,
            "today-orders": self._load_today_orders, "today-agent-orders": self._load_today_agent_orders,
            "today-users": self._load_today_users, "today-accounts": self._load_today_accounts,
            "account-totals": self._load_account_totals,
        }
        session = async_session_maker()
        try:
            if section in ORDER_COUNT_FIELDS:
                return await self._load_order_count(session, owner_id, section, deadline)
            return await loaders[section](session, owner_id, today_start)
        finally:
            # close 会回滚未提交的只读事务；重复取消也必须等待连接完整归还。
            await complete_before_cancellation(session.close(), operation=f"关闭仪表盘统计会话 {section}")

    async def _load_accounts(self, session: AsyncSession, owner_id: int | None, today_start: datetime) -> dict:
        """同次读取账号总数、启用数、密码配置数和当天新增数。"""
        today_count = build_today_account_count(today_start, owner_id)
        statement = build_account_totals_statement().add_columns(
            func.coalesce(func.sum(case(
                (and_(XYAccount.login_password.isnot(None), XYAccount.login_password != ""), 1), else_=0,
            )), 0).label("password_configured"),
        )
        if owner_id is not None:
            statement = statement.where(XYAccount.owner_id == owner_id)
        statement = statement.add_columns(today_count.correlate(None).scalar_subquery().label("today_accounts"))
        row = (await session.execute(statement)).one()
        return {
            "total_cookies": int(row.total_accounts),
            "active_cookies": int(row.active_accounts),
            "password_configured": int(row.password_configured),
            "today_accounts": int(row.today_accounts),
        }

    async def _load_keywords(self, session: AsyncSession, owner_id: int | None, _today_start: datetime) -> dict:
        """全量规则数单独计数，启用规则数仅关联实际存在的账号。"""
        total = select(func.count()).select_from(XYKeywordRule)
        active = build_active_keyword_count(owner_id)
        if owner_id is not None:
            total = total.where(XYKeywordRule.owner_id == owner_id)
        statement = select(
            total.scalar_subquery().label("total_keywords"), active.scalar_subquery().label("active_keywords"),
        )
        row = (await session.execute(statement)).one()
        return {"total_keywords": int(row.total_keywords), "active_keywords": int(row.active_keywords)}

    async def _load_order_count(
        self, session: AsyncSession, owner_id: int | None, section: str, deadline: float,
    ) -> dict[str, int]:
        """按统计区块执行独立计数，并为 MySQL 留出返回超时错误的时间。"""
        field = ORDER_COUNT_FIELDS[section]
        statement = build_order_count_statement(owner_id, effective_only=section == "effective-orders")
        await session.connection()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("订单统计查询预算已耗尽")
        # 数据库支持执行时限时，优先在服务端结束查询；应用层仍保留总超时。
        statement = with_select_timeout(statement, remaining - min(1, remaining / 2))
        try:
            return {field: int((await session.execute(statement)).scalar_one())}
        except Exception as exc:
            if is_select_timeout_error(exc):
                raise TimeoutError("订单统计数据库执行超时") from exc
            raise

    async def _load_users(self, session: AsyncSession, _owner_id: int | None, today_start: datetime) -> dict:
        """使用独立日期范围计数查询新增用户，保留全量用户统计口径。"""
        total = build_dashboard_user_count()
        today = build_today_user_count(today_start)
        statement = select(total.scalar_subquery().label("total_users"), today.scalar_subquery().label("today_users"))
        row = (await session.execute(statement)).one()
        return {"total_users": int(row.total_users), "today_users": int(row.today_users)}

    async def _load_cards(self, session: AsyncSession, _owner_id: int | None, _today_start: datetime) -> dict:
        """统计尚未软删除的真实卡券。"""
        statement = select(func.count()).select_from(Card).where(not_deleted(Card))
        return {"total_cards": int((await session.execute(statement)).scalar() or 0)}

    async def _load_replies(self, session: AsyncSession, owner_id: int | None, today_start: datetime) -> dict:
        """复用成功回复统计，日期与区块缓存使用同一北京时间零点。"""
        return await AutoReplyStatsService(session).get_today_and_yesterday_success_reply_counts(
            owner_id, today_start=today_start,
        )

    async def _load_limits(self, session: AsyncSession, owner_id: int | None, _today_start: datetime) -> dict:
        """只读取用户额度和账号总数，用户不存在时明确报错。"""
        used_count = select(func.count()).select_from(XYAccount).where(XYAccount.owner_id == owner_id)
        statement = select(User.account_limit, used_count.scalar_subquery().label("used_count")).where(User.id == owner_id)
        row = (await session.execute(statement)).one_or_none()
        if row is None:
            raise ValueError("用户不存在")
        limit = int(row.account_limit) if row.account_limit is not None else None
        used = int(row.used_count)
        return {
            "account_limit": limit,
            "used_count": used,
            "remaining_count": max(limit - used, 0) if limit is not None else None,
        }

    async def _load_today_orders(self, session: AsyncSession, owner_id: int | None, today_start: datetime) -> dict:
        """复用真实下单时间聚合，保留当天有效、发货、待处理数和金额。"""
        statement = build_today_order_summary_statement(today_start, next_day_start(today_start))
        if owner_id is not None:
            statement = statement.where(XYOrder.owner_id == owner_id)
        row = (await session.execute(statement)).one()
        return {
            "today_orders": int(row.today_orders),
            "today_shipped": int(row.today_shipped),
            "today_pending": int(row.today_pending),
            "today_amount": round(float(row.today_amount), 2),
        }

    async def _load_today_agent_orders(self, session: AsyncSession, _owner_id: int | None, today_start: datetime) -> dict:
        """按发生时间统计当天代理订单，不附加状态或金额推测。"""
        statement = select(func.count()).select_from(AgentOrder).where(
            AgentOrder.created_at >= today_start, AgentOrder.created_at < next_day_start(today_start),
        )
        return {"today_agent_orders": int((await session.execute(statement)).scalar() or 0)}

    async def _load_today_users(self, session: AsyncSession, _owner_id: int | None, today_start: datetime) -> dict:
        """仅按日期范围读取新增用户数，供旧今日统计入口使用。"""
        return {"today_users": int((await session.execute(build_today_user_count(today_start))).scalar() or 0)}

    async def _load_today_accounts(self, session: AsyncSession, owner_id: int | None, today_start: datetime) -> dict:
        """仅按日期范围读取新增账号数，供旧今日统计入口使用。"""
        statement = build_today_account_count(today_start, owner_id)
        return {"today_accounts": int((await session.execute(statement)).scalar() or 0)}

    async def _load_account_totals(self, session: AsyncSession, owner_id: int | None, _today_start: datetime) -> dict:
        """沿用个人基础统计查询，仅读取账号、关联启用关键词和全部订单数。"""
        keywords = build_active_keyword_count(owner_id)
        orders = build_order_count_statement(owner_id)
        statement = build_account_totals_statement().where(XYAccount.owner_id == owner_id).add_columns(
            keywords.correlate(None).scalar_subquery().label("total_keywords"),
            orders.scalar_subquery().label("total_orders"),
        )
        row = (await session.execute(statement)).one()
        return {
            "total_accounts": int(row.total_accounts),
            "active_accounts": int(row.active_accounts),
            "total_keywords": int(row.total_keywords),
            "total_orders": int(row.total_orders),
        }
