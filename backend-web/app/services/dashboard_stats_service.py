"""
仪表盘统计服务。

功能：
1. 统一普通用户与管理员仪表盘统计查询。
2. 减少重复 count、Python 层统计和多次扫描同一张表的开销。
3. 在不改变接口返回格式的前提下优化首页统计速度。
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.http_client import get_http_client
from app.services.dashboard_stats_config import DASHBOARD_QUERY_TIMEOUT_SECONDS
from app.services.dashboard_stats_sections_service import DashboardStatsSectionsService
from app.services.order_trend_service import OrderTrendService
from app.services.dashboard_stats_queries import (
    CLOSED_ORDER_STATUSES,
    SHIPPED_ORDER_STATUSES,
    PENDING_EXCLUDED_ORDER_STATUSES,
    INACTIVE_ACCOUNT_STATUSES,
    build_account_totals_statement,
    build_enabled_account_condition,
    build_today_order_summary_statement,
    build_today_start,
)
from common.utils.async_cleanup import complete_before_cancellation

logger = logging.getLogger(__name__)

class DashboardStatsService:
    """仪表盘统计聚合服务。"""

    # 在线账号数缓存和当前共享的 HTTP 查询，不持有数据库会话。
    _online_cookies_cache: tuple[float, int] | None = None
    _online_cookies_task: asyncio.Task[int | None] | None = None
    _ONLINE_COOKIES_CACHE_TTL = 10  # seconds

    # Online account-id set cache: (timestamp, frozenset[account_id])
    _online_ids_cache: tuple[float, frozenset[str]] | None = None
    _ONLINE_IDS_CACHE_TTL = 10  # seconds

    INACTIVE_ACCOUNT_STATUSES = INACTIVE_ACCOUNT_STATUSES
    CLOSED_ORDER_STATUSES = CLOSED_ORDER_STATUSES
    SHIPPED_ORDER_STATUSES = SHIPPED_ORDER_STATUSES
    PENDING_EXCLUDED_ORDER_STATUSES = PENDING_EXCLUDED_ORDER_STATUSES

    def __init__(self, session: AsyncSession):
        self.session = session

    @classmethod
    def _build_today_start(cls) -> datetime:
        """复用公共北京时间日期边界。"""
        return build_today_start()

    @classmethod
    def _build_enabled_account_condition(cls):
        """复用公共启用账号统计口径。"""
        return build_enabled_account_condition()

    @classmethod
    def _build_account_totals_statement(cls):
        """复用公共账号统计语句。"""
        return build_account_totals_statement()

    async def _get_today_order_summary_row(self, today_start: datetime, today_end: datetime):
        """复用公共真实下单时间的订单统计。"""
        return (await self.session.execute(build_today_order_summary_statement(today_start, today_end))).one()

    async def _collect_sections(self, sections: tuple[tuple[str, int | None], ...]) -> dict[str, dict]:
        """并行读取独立统计，任一失败时取消其余查询并等待会话退出。"""
        today = self._build_today_start().date()
        service = DashboardStatsSectionsService()
        try:
            async with asyncio.TaskGroup() as group:
                tasks = {
                    section: group.create_task(service.get_section(section, owner_id=owner_id, day=today))
                    for section, owner_id in sections
                }
        except ExceptionGroup as exc:
            # TaskGroup 已取消并排空同行查询，再传播真实首个错误供统一接口处理。
            raise exc.exceptions[0] from exc
        return {section: task.result() for section, task in tasks.items()}

    async def get_account_dashboard_stats(
        self,
        *,
        current_user_id: int,
        account_scope_owner_id: int | None,
        reply_scope_owner_id: int | None,
    ) -> dict[str, int | None]:
        """获取首页基础统计。"""
        # 等待缓存或并发查询前归还鉴权连接，各统计源自行创建独立会话。
        await complete_before_cancellation(self.session.close(), operation="归还仪表盘统计鉴权连接")
        account_sources = (
            (("accounts", None), ("keywords", None), ("all-orders", None))
            if account_scope_owner_id is None else (("account-totals", account_scope_owner_id),)
        )
        totals = await self._collect_sections((
            *account_sources, ("limits", current_user_id), ("replies", reply_scope_owner_id),
        ))
        limits, replies = totals["limits"], totals["replies"]
        account_totals = totals["account-totals"] if account_scope_owner_id is not None else {
            "total_accounts": totals["accounts"]["total_cookies"],
            "active_accounts": totals["accounts"]["active_cookies"],
            "total_keywords": totals["keywords"]["active_keywords"],
            "total_orders": totals["all-orders"]["all_orders"],
        }
        return {
            **account_totals,
            **replies,
            "account_limit": limits["account_limit"],
            "used_account_count": limits["used_count"],
            "remaining_account_count": limits["remaining_count"],
        }

    @classmethod
    async def get_online_cookies_count(cls) -> int | None:
        """读取真实在线账号数。同一进程并发请求共用查询，失败返回未知。"""
        now = time.monotonic()
        if cls._online_cookies_cache is not None:
            ts, count = cls._online_cookies_cache
            if now - ts < cls._ONLINE_COOKIES_CACHE_TTL:
                return count
        if cls._online_cookies_task is None:
            cls._online_cookies_task = asyncio.create_task(cls._fetch_online_cookies_count())
        # 某个 HTTP 客户端取消等待时，其他请求仍可收到共同的查询结果。
        return await asyncio.shield(cls._online_cookies_task)

    @classmethod
    async def _fetch_online_cookies_count(cls) -> int | None:
        """向消息服务发送一次限时请求，只缓存真实且有效的账号数。"""
        try:
            settings = get_settings()
            url = f"{settings.websocket_service_url.rstrip('/')}/internal/accounts/connection-stats"
            response = await get_http_client().request(
                "GET", url, timeout=DASHBOARD_QUERY_TIMEOUT_SECONDS, max_retries=1,
            )
            if isinstance(response, dict) and response.get("success"):
                count = (response.get("data") or {}).get("connected")
                if type(count) is not int or count < 0:
                    raise ValueError("消息服务返回的在线账号数量无效")
                cls._online_cookies_cache = (time.monotonic(), count)
                return count
            raise ValueError(f"消息服务查询失败：{response}")
        except Exception:
            logger.exception("获取仪表盘在线账号数失败")
            return None
        finally:
            cls._online_cookies_task = None

    async def get_online_account_ids(self) -> frozenset[str]:
        """实时获取真实 WebSocket 在线账号 ID 集合（10 秒 TTL 缓存）。

        口径与仪表盘“在线账号”一致：取 websocket 服务 connection-stats 的
        connected_account_ids（真正建立 WebSocket 连接的账号）。失败返回空集合。
        """
        now = time.time()
        if self.__class__._online_ids_cache is not None:
            ts, ids = self.__class__._online_ids_cache
            if now - ts < self._ONLINE_IDS_CACHE_TTL:
                return ids

        try:
            settings = get_settings()
            url = f"{settings.websocket_service_url.rstrip('/')}/internal/accounts/connection-stats"
            # 加 3 秒超时上限：websocket 慢/不可达时也不会拖慢账号列表（最多等 3 秒即按离线处理）
            response = await asyncio.wait_for(get_http_client().get(url), timeout=3.0)
            if isinstance(response, dict) and response.get("success"):
                raw_ids = (response.get("data") or {}).get("connected_account_ids") or []
                ids = frozenset(str(x) for x in raw_ids)
                self.__class__._online_ids_cache = (now, ids)
                return ids
        except Exception as e:
            logger.warning(f"获取在线账号ID列表失败: {e}")
        # 失败也缓存（空集合，10 秒）：避免 websocket 异常时每次账号列表请求都重试拖慢响应
        self.__class__._online_ids_cache = (now, frozenset())
        return frozenset()

    async def get_admin_dashboard_stats(self, *, current_user_id: int) -> dict[str, int | None]:
        """从数据库读取管理员全局统计和当前用户的账号额度。"""
        await complete_before_cancellation(self.session.close(), operation="归还管理员统计鉴权连接")
        values = await self._collect_sections((
            ("accounts", None), ("keywords", None), ("effective-orders", None),
            ("users", None), ("cards", None), ("replies", None), ("limits", current_user_id),
        ))
        limits = values["limits"]
        return {
            "total_users": values["users"]["total_users"],
            "total_cookies": values["accounts"]["total_cookies"],
            "active_cookies": values["accounts"]["active_cookies"],
            "password_configured": values["accounts"]["password_configured"],
            "total_keywords": values["keywords"]["total_keywords"],
            "total_orders": values["effective-orders"]["total_orders"],
            "total_cards": values["cards"]["total_cards"],
            **values["replies"],
            "current_user_account_limit": limits["account_limit"],
            "current_user_used_account_count": limits["used_count"],
            "current_user_remaining_account_count": limits["remaining_count"],
        }

    async def get_admin_today_stats(self) -> dict[str, int | float]:
        """独立查询今日来源，保留旧聚合接口的字段。"""
        await complete_before_cancellation(self.session.close(), operation="归还今日统计鉴权连接")
        values = await self._collect_sections((
            ("today-users", None), ("today-accounts", None),
            ("today-orders", None), ("today-agent-orders", None),
        ))
        return {
            "today_users": values["today-users"]["today_users"],
            "today_accounts": values["today-accounts"]["today_accounts"],
            **values["today-orders"],
            **values["today-agent-orders"],
        }

    async def get_order_amount_trend(self, *, owner_id: int | None, days: int = 30) -> list[dict[str, int | float | str]]:
        """兼容既有服务调用，归还鉴权会话后复用独立趋势缓存和查询。"""
        await complete_before_cancellation(self.session.close(), operation="归还订单趋势鉴权连接")
        return await OrderTrendService().get_trend(owner_id=owner_id, days=days)
