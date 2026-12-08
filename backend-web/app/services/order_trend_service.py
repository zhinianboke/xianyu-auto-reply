"""独立查询订单金额趋势，按权限范围、日期和天数合并并发查询。"""
from __future__ import annotations

import asyncio
import time
from datetime import date, timedelta
from typing import Any

from loguru import logger
from sqlalchemy import func, null, select

from app.services.dashboard_stats_cache_service import DashboardStatsCacheService
from app.services.dashboard_stats_config import DASHBOARD_QUERY_TIMEOUT_SECONDS
from app.services.dashboard_stats_queries import CLOSED_ORDER_STATUSES, build_today_start
from common.db.account_query_conditions import order_has_account
from common.db.query_limits import is_select_timeout_error, with_select_timeout
from common.db.retry import with_db_retry
from common.db.session import async_engine, async_session_maker
from common.models.xy_order import XYOrder
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.date_filters import next_day_start

def _add_request_id(record: dict[str, Any]) -> None:
    """将日志上下文中的请求编号写入消息，便于在现有文本日志中关联各阶段。"""
    record["message"] = f"request_id={record['extra'].get('request_id', '-')} {record['message']}"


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
        diagnostics: dict[str, Any] = {
            "stage": "cache_wait", "load_started": False, "attempt": 0,
            "deadline": started + DASHBOARD_QUERY_TIMEOUT_SECONDS,
        }
        log = logger.patch(_add_request_id).bind(
            operation="order_trend", owner_id=owner_id, days=days, day=today.isoformat(), cache_key=key,
        )

        async def load() -> dict:
            """缓存未命中时记录实际加载开始，保留等待时间与重试阶段。"""
            diagnostics.update(load_started=True, cache_wait_seconds=time.monotonic() - started)
            return await self._load_trend(owner_id=owner_id, today=today, days=days, diagnostics=diagnostics)

        log.info("订单趋势开始，owner_id={} days={} day={} cache_key={} pool={}",
                 owner_id, days, today, key, async_engine.pool.status())
        try:
            async with asyncio.timeout(DASHBOARD_QUERY_TIMEOUT_SECONDS):
                result = await DashboardStatsCacheService.get_snapshot(
                    key, load,
                    snapshot_day=today,
                )
        except asyncio.CancelledError:
            diagnostics["stage_elapsed_seconds"] = time.monotonic() - diagnostics.get("stage_started", started)
            log.info("订单趋势查询取消，owner_id={} days={} day={} elapsed={:.3f} diagnostics={} pool={}",
                     owner_id, days, today, time.monotonic() - started, diagnostics, async_engine.pool.status())
            raise
        except Exception as exc:
            diagnostics["stage_elapsed_seconds"] = time.monotonic() - diagnostics.get("stage_started", started)
            log.exception("订单趋势查询失败，owner_id={} days={} day={} elapsed={:.3f} diagnostics={} pool={}",
                          owner_id, days, today, time.monotonic() - started, diagnostics, async_engine.pool.status())
            if is_select_timeout_error(exc):
                raise TimeoutError("订单趋势数据库执行超时") from exc
            raise
        log.info("订单趋势查询完成，owner_id={} days={} day={} elapsed={:.3f} cache_result={} diagnostics={} rows={}",
                 owner_id, days, today, time.monotonic() - started,
                 "loaded" if diagnostics["load_started"] else "cached", diagnostics, len(result["trend"]))
        return result["trend"]

    @with_db_retry(max_retries=1, initial_delay=0.2)
    async def _load_trend(
        self, *, owner_id: int | None, today: date, days: int, diagnostics: dict[str, Any] | None = None,
    ) -> dict:
        """使用新会话查询日期范围，连接重试和取消均完整关闭原会话。"""
        diagnostics = diagnostics if diagnostics is not None else {"attempt": 0}
        diagnostics.setdefault("deadline", time.monotonic() + DASHBOARD_QUERY_TIMEOUT_SECONDS)
        attempt = diagnostics["attempt"] + 1
        previous_attempt = {}
        for field in (
            "stage", "stage_started", "stage_elapsed_seconds", "acquire_seconds", "query_seconds",
            "row_count", "failed_stage", "failed_stage_seconds", "interrupted_stage", "interrupted_stage_seconds",
            "close_seconds", "assemble_seconds",
        ):
            if field in diagnostics:
                previous_attempt[field] = diagnostics.pop(field)
        if attempt > 1:
            diagnostics.setdefault("previous_attempts", []).append(previous_attempt)
        diagnostics.update(attempt=attempt, stage="prepare")
        log = logger.patch(_add_request_id).bind(
            operation="order_trend", owner_id=owner_id, days=days, day=today.isoformat(), attempt=attempt,
        )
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
            order_has_account(),
        ).group_by(func.date(XYOrder.placed_at)).order_by(null())
        if owner_id is not None:
            statement = statement.where(XYOrder.owner_id == owner_id)

        session = async_session_maker()
        try:
            stage_started = time.monotonic()
            diagnostics.update(stage="acquire_connection", stage_started=stage_started)
            log.info("订单趋势阶段开始，owner_id={} days={} day={} attempt={} stage=acquire_connection pool={}",
                     owner_id, days, today, attempt, async_engine.pool.status())
            await session.connection()
            diagnostics["acquire_seconds"] = time.monotonic() - stage_started
            log.info("订单趋势阶段完成，owner_id={} days={} day={} attempt={} stage=acquire_connection elapsed={:.3f} pool={}",
                     owner_id, days, today, attempt, diagnostics["acquire_seconds"], async_engine.pool.status())

            stage_started = time.monotonic()
            diagnostics.update(stage="execute_fetch", stage_started=stage_started)
            remaining = diagnostics["deadline"] - stage_started
            if remaining <= 0:
                raise TimeoutError("订单趋势查询预算已耗尽")
            # MySQL 也限制只读聚合执行时间，避免客户端取消后服务端继续长时间扫描。
            statement = with_select_timeout(statement, remaining)
            compiled = statement.compile(dialect=async_engine.dialect, compile_kwargs={"render_postcompile": True})
            log.info("订单趋势阶段开始，owner_id={} days={} day={} attempt={} stage=execute_fetch sql={} parameters={}",
                     owner_id, days, today, attempt, str(compiled), compiled.params)
            rows = (await session.execute(statement)).all()
            diagnostics.update(query_seconds=time.monotonic() - stage_started, row_count=len(rows))
            log.info("订单趋势阶段完成，owner_id={} days={} day={} attempt={} stage=execute_fetch elapsed={:.3f} rows={}",
                     owner_id, days, today, attempt, diagnostics["query_seconds"], len(rows))
        except asyncio.CancelledError:
            diagnostics["interrupted_stage"] = diagnostics["stage"]
            diagnostics["interrupted_stage_seconds"] = time.monotonic() - diagnostics["stage_started"]
            log.warning("订单趋势加载取消，owner_id={} days={} day={} attempt={} diagnostics={} pool={}",
                        owner_id, days, today, attempt, diagnostics, async_engine.pool.status())
            raise
        except Exception:
            diagnostics["failed_stage"] = diagnostics["stage"]
            diagnostics["failed_stage_seconds"] = time.monotonic() - diagnostics["stage_started"]
            log.exception("订单趋势加载失败，owner_id={} days={} day={} attempt={} diagnostics={} pool={}",
                          owner_id, days, today, attempt, diagnostics, async_engine.pool.status())
            raise
        finally:
            stage_started = time.monotonic()
            diagnostics.update(stage="close_session", stage_started=stage_started)
            log.info("订单趋势阶段开始，owner_id={} days={} day={} attempt={} stage=close_session", owner_id, days, today, attempt)
            try:
                await complete_before_cancellation(session.close(), operation="关闭订单趋势统计会话")
            except asyncio.CancelledError:
                diagnostics["interrupted_stage"] = diagnostics.get("interrupted_stage", "close_session")
                diagnostics["close_seconds"] = time.monotonic() - stage_started
                log.warning("订单趋势关闭等待被取消，owner_id={} days={} day={} attempt={} diagnostics={}",
                            owner_id, days, today, attempt, diagnostics)
                raise
            except Exception:
                diagnostics["failed_stage"] = "close_session"
                diagnostics["close_seconds"] = time.monotonic() - stage_started
                log.exception("订单趋势关闭失败，owner_id={} days={} day={} attempt={} diagnostics={}",
                              owner_id, days, today, attempt, diagnostics)
                raise
            finally:
                diagnostics["close_seconds"] = time.monotonic() - stage_started
                log.info("订单趋势关闭等待结束，owner_id={} days={} day={} attempt={} elapsed={:.3f} pool={}",
                         owner_id, days, today, attempt, diagnostics["close_seconds"], async_engine.pool.status())

        stage_started = time.monotonic()
        diagnostics.update(stage="assemble", stage_started=stage_started)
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
        diagnostics.update(stage="complete", assemble_seconds=time.monotonic() - stage_started)
        log.info("订单趋势整理完成，owner_id={} days={} day={} attempt={} elapsed={:.3f} rows={}",
                 owner_id, days, today, attempt, diagnostics["assemble_seconds"], len(trend))
        return {"trend": trend}
