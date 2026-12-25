"""在采集锁之外执行有界的商品监控通知，并保存真实结果。"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from collections.abc import AsyncIterator
from functools import partial
from urllib.parse import quote

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.query_conditions import not_deleted
from common.db.session import async_session_maker
from common.models.listing_monitor_log import ListingMonitorLog
from common.models.listing_monitor_task import ListingMonitorTask
from common.models.notification_channel import NotificationChannel
from common.services.notification_dispatcher import send_monitor_item_notification
from common.services.notification_types import resolve_stored_notification_types
from common.utils.notification_config import parse_notification_config
from common.utils.time_utils import get_beijing_now_naive

_MAX_PENDING_BATCHES = 64
_MAX_ACTIVE_BATCHES = 4
_LOG_MESSAGE_LENGTH = 1000
PENDING_NOTIFICATION_RESULT = "通知待发送"


class ListingMonitorNotificationsBusy(RuntimeError):
    """通知队列无容量。"""


class ListingMonitorNotificationLookupError(RuntimeError):
    """采集完成后仍无法确认通知渠道。"""


@dataclass(eq=False)
class ListingMonitorNotificationBatch:
    """保存本轮通知的真实进度，只在调度进程内传递。"""

    log_id: int | None = None
    confirmed: int = 0
    unconfirmed: int = 0
    skipped: int = 0
    finalizing: bool = False
    pending: asyncio.Task[None] | None = field(default=None, repr=False)


def format_monitor_notification_result(message: str, result: str) -> str:
    """保证通知状态不会被长采集原因截断。"""
    prefix = message[:_LOG_MESSAGE_LENGTH - len(result) - 1].rstrip("；")
    return f"{prefix}；{result}" if prefix else result


class ListingMonitorNotifications:
    """限制等待队列和发送并发，在采集开始前预留批次，避免采集后丢通知。"""

    def __init__(self) -> None:
        """初始化独立的通知发送并发控制。"""
        self._batches: set[ListingMonitorNotificationBatch] = set()
        self._workers = asyncio.Semaphore(_MAX_ACTIVE_BATCHES)
        self._closing = False

    @asynccontextmanager
    async def reserve(
        self, task: ListingMonitorTask, *, after_collection: bool = False,
    ) -> AsyncIterator[ListingMonitorNotificationBatch | None]:
        """按当前订阅预留批次；采集前查询出错时先采集，存在新增商品再重查。"""
        if task.owner_id is None:
            yield None
            return
        try:
            _, channels = await self._load_dispatch_state(task.id, task.owner_id)
        except Exception as exc:
            logger.exception("商品监控通知渠道查询失败：task_id={}，采集已完成={}", task.id, after_collection)
            if after_collection:
                raise ListingMonitorNotificationLookupError("通知渠道查询失败，本轮新增商品未发送通知") from exc
            channels = []
        if not channels:
            yield None
            return
        if self._closing or len(self._batches) >= _MAX_PENDING_BATCHES:
            if after_collection:
                reason = "通知服务正在关闭" if self._closing else "通知队列暂时积压"
                raise ListingMonitorNotificationsBusy(f"{reason}，本轮新增商品未发送通知")
            raise ListingMonitorNotificationsBusy("监控通知暂时积压，本轮未开始采集，请稍后重试")
        batch = ListingMonitorNotificationBatch()
        self._batches.add(batch)
        try:
            yield batch
        finally:
            if batch.pending is None:
                self._batches.discard(batch)

    def submit(
        self, batch: ListingMonitorNotificationBatch, task: ListingMonitorTask, items: list[dict], message: str,
    ) -> None:
        """将已提交的商品交给后台发送；排队不等同发送成功。"""
        batch.pending = asyncio.create_task(
            self._run(batch, task, items, message), name=f"listing-monitor-notify:{task.id}",
        )

    async def _run(
        self, batch: ListingMonitorNotificationBatch, task: ListingMonitorTask, items: list[dict], message: str,
    ) -> None:
        """发送后更新对应采集日志；关闭时保留已确认条数及结果未知的事实。"""
        result = "通知结果未确认"
        try:
            if self._closing:
                result = "服务关闭，通知未发送"
                return
            async with self._workers:
                if self._closing:
                    result = "服务关闭，通知未发送"
                    return
                skipped_reason = await self._send(batch, task, items)
            result = f"通知处理结束，确认成功{batch.confirmed}次，未确认成功{batch.unconfirmed}次"
            if batch.skipped:
                result += f"，渠道配置变化跳过{batch.skipped}次"
            if skipped_reason:
                result += f"；{skipped_reason}，剩余通知未发送"
        except asyncio.CancelledError:
            result = f"服务关闭，通知发送中断，已确认成功{batch.confirmed}次，其余结果未确认"
            raise
        except Exception:
            result = f"通知处理异常，已确认成功{batch.confirmed}次，其余结果未确认"
            logger.exception("商品监控通知处理异常：task_id={} log_id={}", task.id, batch.log_id)
        finally:
            batch.finalizing = True
            try:
                await self._record(batch.log_id, message, result)
                logger.info("商品监控通知结果：task_id={} log_id={} {}", task.id, batch.log_id, result)
            except Exception:
                logger.exception("保存商品监控通知结果失败：task_id={} log_id={} {}", task.id, batch.log_id, result)
            finally:
                self._batches.discard(batch)

    async def _record(self, log_id: int | None, message: str, result: str) -> None:
        """仅更新本轮监控执行记录；找不到记录时仍保留真实文件审计。"""
        if log_id is None:
            return
        async with async_session_maker() as session:
            log = await session.get(ListingMonitorLog, log_id)
            if log is not None:
                log.message = format_monitor_notification_result(message, result)
                await session.commit()

    @staticmethod
    async def _load_active_task(session: AsyncSession, task_id: int, owner_id: int) -> ListingMonitorTask | None:
        """按入队时的归属重新读取未删除且已启用的任务。"""
        return await session.scalar(select(ListingMonitorTask).where(
            ListingMonitorTask.id == task_id,
            ListingMonitorTask.owner_id == owner_id,
            ListingMonitorTask.is_enabled == 1,
            not_deleted(ListingMonitorTask),
        ))

    @staticmethod
    async def _select_channels(session: AsyncSession, task: ListingMonitorTask) -> list[NotificationChannel]:
        """查询现有任务的启用渠道，保留历史渠道失效时回退到同归属的行为。"""
        channel_ids = [int(value) for value in (task.notification_channel_ids or []) if str(value).isdigit()]
        owner_channels = select(NotificationChannel).where(
            NotificationChannel.enabled == 1,
            NotificationChannel.owner_id == task.owner_id,
            not_deleted(NotificationChannel),
        ).order_by(NotificationChannel.id)
        stmt = owner_channels.where(NotificationChannel.id.in_(channel_ids)) if channel_ids else owner_channels
        channels = list((await session.scalars(stmt)).all())
        if not channels and channel_ids:
            channels = list((await session.scalars(owner_channels)).all())
        return channels

    @staticmethod
    def _may_dispatch(channel: NotificationChannel) -> bool:
        """明确关闭监控的渠道不排队；无效配置交给实际分发器记录错误。"""
        try:
            config = parse_notification_config(channel.config_payload)
        except ValueError:
            return True
        return "monitor" in resolve_stored_notification_types(config.get("notify_types"))[0]

    async def _load_dispatch_state(
        self, task_id: int, owner_id: int,
    ) -> tuple[ListingMonitorTask | None, list[NotificationChannel]]:
        """读取最新任务和频道配置，退出连接会话后才进行外部通知调用。"""
        async with async_session_maker() as session:
            task = await self._load_active_task(session, task_id, owner_id)
            if task is None:
                return None, []
            channels = await self._select_channels(session, task)
            return task, [channel for channel in channels if self._may_dispatch(channel)]

    async def _can_retry_channel(self, task_id: int, owner_id: int, channel: NotificationChannel) -> bool:
        """退避结束后重新检查任务和渠道，不用旧配置或失效订阅重发。"""
        try:
            _, channels = await self._load_dispatch_state(task_id, owner_id)
        except Exception:
            logger.exception("商品监控通知重试校验失败：task_id={} channel_id={}", task_id, channel.id)
            return False
        return any(
            current.id == channel.id and current.channel_type == channel.channel_type
            and current.config_payload == channel.config_payload
            for current in channels
        )

    async def _send(
        self, batch: ListingMonitorNotificationBatch, task: ListingMonitorTask, items: list[dict],
    ) -> str | None:
        """按最新任务和渠道发送；每次外部调用之后重新读取，以免沿用已关闭的配置。"""
        if task.owner_id is None:
            return "监控任务没有归属用户"
        inactive = "监控任务已停用、删除或归属变更"

        for item in items:
            current_task, channels = await self._load_dispatch_state(task.id, task.owner_id)
            if current_task is None:
                return inactive
            candidate_ids = [channel.id for channel in channels]
            settings = {channel.id: channel for channel in channels}
            for index, channel_id in enumerate(candidate_ids):
                if index:
                    current_task, latest = await self._load_dispatch_state(task.id, task.owner_id)
                    if current_task is None:
                        return inactive
                    settings = {channel.id: channel for channel in latest}
                channel = settings.get(channel_id)
                if channel is None:
                    logger.info(
                        "商品监控通知跳过配置变化的渠道：task_id={} log_id={} channel_id={}",
                        task.id, batch.log_id, channel_id,
                    )
                    batch.skipped += 1
                    continue
                try:
                    confirmed = await send_monitor_item_notification(
                        channel, self._context(current_task, item), owner_id=task.owner_id,
                        before_retry=partial(self._can_retry_channel, task.id, task.owner_id, channel),
                    )
                except Exception:
                    logger.exception(
                        "商品监控通知分发异常：task_id={} log_id={} channel_id={}", task.id, batch.log_id, channel.id,
                    )
                    confirmed = False
                if confirmed:
                    batch.confirmed += 1
                else:
                    batch.unconfirmed += 1
        return None

    @staticmethod
    def _context(task: ListingMonitorTask, item: dict) -> dict:
        """构造与旧监控通知相同的上下文，优先使用标准商品详情链接。"""
        item_id = str(item.get("item_id") or "")
        item_url = (
            f"https://www.goofish.com/item?id={quote(item_id, safe='')}"
            if item_id else str(item.get("target_url") or "").strip()
        )
        return {
            "task_name": task.keyword,
            "task_id": task.id,
            "keyword": task.keyword,
            "item_id": item_id,
            "title": item.get("title") or "未知",
            "price": item.get("price") or "未知",
            "area": item.get("area") or "未知",
            "seller_nick": item.get("seller_nick") or "未知",
            "seller_credit": item.get("seller_credit_label") or "未知",
            "free_shipping": "是" if item.get("is_free_shipping") is True else "否/未知",
            "tags": item.get("tags") or "",
            "item_url": item_url,
            "time": get_beijing_now_naive().strftime("%Y-%m-%d %H:%M:%S"),
        }

    async def close(self) -> None:
        """终止通知任务并等待审计落库，之后才释放调度服务数据库。"""
        self._closing = True
        # 先让刚登记的协程进入 _run，保证即使未发出也能记录关闭结果。
        await asyncio.sleep(0)
        batches = tuple(batch for batch in self._batches if batch.pending is not None)
        tasks = [batch.pending for batch in batches]
        for batch in batches:
            if not batch.finalizing and not batch.pending.done():
                batch.pending.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
