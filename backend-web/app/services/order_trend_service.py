"""独立查询订单金额趋势，按权限范围、日期和天数合并并发查询。"""
from __future__ import annotations

import asyncio
import time
from datetime import date, timedelta

from loguru import logger
from sqlalchemy import func, null, select

from app.services.dashboard_stats_cache_service import DashboardStatsCacheService
from app.services.dashboard_stats_queries import CLOSED_ORDER_STATUSES, build_today_start
from common.db.retry import with_db_retry
from common.db.session import async_session_maker
from common.models.xy_order import XYOrder
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.date_filters import next_day_start

TREND_QUERY_TIMEOUT = 20


class OrderTrendService:
    """在独立只读会话中读取趋势，不占用请求的鉴权连接。"""

    async def get_trend(
        self, *, owner_id: int | None, days: int = 30,
    ) -> list[dict[str, int | float | str]]:
        """返回连续日期的真实金额和订单数，成功结果使用仪表盘短缓存。"""
        if days <= 0:
            return []
        today = build_today_start().date()
        scope = str(owner_id) if owner_id is not None else "global"
        key = f"dashboard:order-trend:{scope}:{today.isoformat()}:{days}"
        started = time.monotonic()
        try:
            async with asyncio.timeout(TREND_QUERY_TIMEOUT):
                result = await DashboardStatsCacheService.get_snapshot(
                    key, lambda: self._load_trend(owner_id=owner_id, today=today, days=days),
                    snapshot_day=today,
                )
        except asyncio.CancelledError:
            logger.info("订单趋势查询取消，owner_id={} days={} elapsed={:.3f}",
                        owner_id, days, time.monotonic() - started)
            raise
        except Exception:
            logger.exception("订单趋势查询失败，owner_id={} days={} elapsed={:.3f}",
                             owner_id, days, time.monotonic() - started)
            raise
        logger.info("订单趋势查询完成，owner_id={} days={} elapsed={:.3f}",
                    owner_id, days, time.monotonic() - started)
        return result["trend"]

    @with_db_retry(max_retries=1, initial_delay=0.2)
    async def _load_trend(self, *, owner_id: int | None, today: date, days: int) -> dict:
        """使用新会话查询日期范围，连接重试和取消均完整关闭原会话。"""
        today_start = build_today_start(today)
        start_date = today_start - timedelta(days=days - 1)
        statement = select(
            func.date(XYOrder.placed_at).label("order_date"),
            func.coalesce(func.sum(XYOrder.amount), 0).label("daily_amount"),
            func.count().label("daily_count"),
        ).select_from(XYOrder).where(
            XYOrder.placed_at >= start_date,
            XYOrder.placed_at < next_day_start(today_start),
            XYOrder.status.notin_(CLOSED_ORDER_STATUSES),
        ).group_by(func.date(XYOrder.placed_at)).order_by(null())
        if owner_id is not None:
            statement = statement.where(XYOrder.owner_id == owner_id)

        session = async_session_maker()
        try:
            rows = (await session.execute(statement)).all()
        finally:
            await complete_before_cancellation(session.close(), operation="关闭订单趋势统计会话")

        placed_rows = {str(row.order_date): row for row in rows}
        trend = []
        for index in range(days):
            current_day = (start_date + timedelta(days=index)).date()
            row = placed_rows.get(current_day.isoformat())
            trend.append({
                "date": current_day.strftime("%m-%d"),
                "amount": round(float(row.daily_amount or 0), 2) if row else 0,
                "count": int(row.daily_count or 0) if row else 0,
            })
        return {"trend": trend}
