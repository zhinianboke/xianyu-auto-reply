"""
Goofish 定时采集任务管理器

管理 Goofish 商品采集任务的创建、启动、停止和执行
"""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Dict, Optional

from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.idempotent_insert import conflict_upsert
from app.services.service_status_service import health_url, probe_health
from app.services.websocket_client import websocket_client
from common.db.session import async_session_maker
from common.models.goofish_crawl_item import GoofishCrawlItem
from common.models.goofish_crawl_job import GoofishCrawlJob
from common.schemas.browser_search import (
    COMPASS_SEARCH_TIMEOUT,
    INTERACTIVE_SEARCH_TIMEOUT,
    CompassBrowserSearchRequest,
)
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.time_utils import get_beijing_now_naive


@dataclass(frozen=True)
class GoofishRunOnceResult:
    """采集执行结果"""
    success: bool
    upserted: int = 0
    total: int = 0
    error: str | None = None
    code: int | None = None


class GoofishCrawlManager:
    """
    Goofish 采集任务管理器
    
    负责管理定时采集任务的生命周期，支持：
    - 启动/停止单个任务
    - 批量停止所有任务
    - 立即执行一次采集
    """
    
    _instance: Optional["GoofishCrawlManager"] = None
    
    def __init__(self, loop: asyncio.AbstractEventLoop | None = None):
        self.loop = loop
        self.tasks: Dict[int, asyncio.Task] = {}
        self._task_locks: Dict[int, asyncio.Lock] = {}
        self._executing: set[tuple[int, int]] = set()
        self._execution_tasks: set[asyncio.Task] = set()
        self._lifecycle_lock = asyncio.Lock()
        self._closing = False
        self._run_semaphore = asyncio.Semaphore(1)
        self._websocket_ready = asyncio.Event()
        self._websocket_start_lock = asyncio.Lock()
    
    @classmethod
    def get_instance(cls, loop: asyncio.AbstractEventLoop | None = None) -> "GoofishCrawlManager":
        """获取单例实例"""
        if cls._instance is None:
            cls._instance = GoofishCrawlManager(loop=loop)
        elif loop and cls._instance.loop is None:
            cls._instance.loop = loop
        return cls._instance
    
    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """设置事件循环"""
        self.loop = loop
    
    def _get_loop(self) -> asyncio.AbstractEventLoop:
        """获取事件循环"""
        if self.loop:
            return self.loop
        return asyncio.get_running_loop()
    
    def _get_task_lock(self, job_id: int) -> asyncio.Lock:
        """获取任务锁"""
        lock = self._task_locks.get(job_id)
        if lock is None:
            lock = asyncio.Lock()
            self._task_locks[job_id] = lock
        return lock
    
    def is_running(self, job_id: int) -> bool:
        """检查任务是否正在运行"""
        task = self.tasks.get(job_id)
        return bool(task and not task.done())
    
    async def start_job(self, *, job_id: int) -> None:
        """为启用的采集任务注册调度。"""
        self._ensure_open()
        async with self._lifecycle_lock:
            async with self._get_task_lock(job_id):
                self._start_worker(job_id)

    async def create_job(self, session: AsyncSession, job: GoofishCrawlJob) -> int:
        """保存新任务并为已启用的任务登记调度，返回任务 ID。"""
        self._ensure_open()
        async with self._lifecycle_lock:
            self._ensure_open()
            session.add(job)
            await session.commit()
            if job.enabled:
                self._start_worker(job.id)
            return job.id

    def _ensure_open(self) -> None:
        """关闭流程开始后，拒绝登记或修改新的采集工作。"""
        if self._closing:
            raise RuntimeError("采集任务管理器正在关闭，请稍后重试")

    def _start_worker(self, job_id: int) -> None:
        """在任务生命周期锁内登记调度，保留已在运行的循环。"""
        self._ensure_open()
        if not self.is_running(job_id):
            self.tasks[job_id] = self._get_loop().create_task(self._job_loop(job_id=job_id))

    async def set_job_enabled(self, *, job_id: int, owner_id: int, enabled: bool) -> bool:
        """按归属设置任务启停状态，确保持久状态和本进程调度按同一顺序更新。"""
        self._ensure_open()
        async with self._lifecycle_lock:
            self._ensure_open()
            async with self._get_task_lock(job_id):
                async with async_session_maker() as session:
                    statement = select(GoofishCrawlJob).where(
                        GoofishCrawlJob.id == job_id, GoofishCrawlJob.owner_id == owner_id,
                    ).with_for_update()
                    job = (await session.execute(statement)).scalar_one_or_none()
                    if job is None:
                        return False
                    job.enabled = enabled
                    await session.commit()

                if enabled:
                    self._start_worker(job_id)
                else:
                    await self._stop_worker(job_id)
                return True

    async def stop_job(self, *, job_id: int) -> None:
        """停止本进程的调度并等待请求退出，用于服务关闭。"""
        async with self._get_task_lock(job_id):
            await self._stop_worker(job_id)

    async def _stop_worker(self, job_id: int) -> None:
        """在任务生命周期锁内取消调度并等待收尾。"""
        worker = self.tasks.get(job_id)
        if worker is None:
            return
        if not worker.done():
            worker.cancel()
        outcome, = await asyncio.gather(worker, return_exceptions=True)
        self.tasks.pop(job_id, None)
        if isinstance(outcome, Exception):
            logger.opt(exception=outcome).error("关闭 Goofish 采集任务 {} 失败", job_id)

    async def stop_all(self) -> None:
        """停止接受新工作，取消自动和手动采集并等待全部收尾完成。"""
        await complete_before_cancellation(self._close(), operation="关闭全部 Goofish 采集任务")

    async def _close(self) -> None:
        """与创建和启停串行进入关闭状态，排空本进程的执行任务。"""
        async with self._lifecycle_lock:
            self._closing = True
            job_ids = tuple(self.tasks)
            await asyncio.gather(*(self.stop_job(job_id=job_id) for job_id in job_ids))
            executing = tuple(self._execution_tasks)
            for task in executing:
                task.cancel()
            await asyncio.gather(*executing, return_exceptions=True)

    async def _job_loop(self, *, job_id: int) -> None:
        """任务执行循环"""
        try:
            await self._wait_for_websocket_startup()
            while True:
                async with async_session_maker() as session:
                    row = await session.execute(
                        select(GoofishCrawlJob).where(GoofishCrawlJob.id == job_id)
                    )
                    job = row.scalars().first()
                    if not job or not bool(job.enabled):
                        return
                    interval = max(60, int(job.interval_seconds or 900))
                    owner_id = int(job.owner_id)
                
                await self.run_once(job_id=job_id, owner_id=owner_id)
                await asyncio.sleep(interval)
                
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning(f"Goofish 采集任务循环异常 job_id={job_id}: {exc}")

    async def _wait_for_websocket_startup(self) -> None:
        """等 WebSocket 完成初始化，避免启动顺序导致首次定时采集失败。"""
        if self._websocket_ready.is_set():
            return
        async with self._websocket_start_lock:
            if self._websocket_ready.is_set():
                return
            url = health_url("websocket")
            while not (await probe_health(url))["online"]:
                await asyncio.sleep(5)
            self._websocket_ready.set()
    
    async def run_once(
        self, *, job_id: int, owner_id: int, manual: bool = False,
    ) -> GoofishRunOnceResult:
        """执行一次采集。手动执行可运行已停用任务，同任务执行中明确返回。"""
        if self._closing:
            return GoofishRunOnceResult(success=False, error="采集任务管理器正在关闭，请稍后重试", code=503)
        key = (job_id, owner_id)
        if key in self._executing:
            return GoofishRunOnceResult(success=False, error="该任务正在采集，请稍后重试")
        self._executing.add(key)
        task = asyncio.current_task()
        self._execution_tasks.add(task)
        try:
            return await self._run_job(job_id=job_id, owner_id=owner_id, manual=manual)
        except Exception:
            logger.exception("采集任务 {} 读取或写入失败", job_id)
            return GoofishRunOnceResult(success=False, error="无法读取或保存采集结果，请查看服务日志")
        finally:
            self._executing.remove(key)
            self._execution_tasks.discard(task)

    async def _run_job(self, *, job_id: int, owner_id: int, manual: bool) -> GoofishRunOnceResult:
        """读取授权任务，委托搜索并在新事务写入本次结果。"""
        statement = select(GoofishCrawlJob).where(
            GoofishCrawlJob.id == job_id, GoofishCrawlJob.owner_id == owner_id,
        )
        async with nullcontext() if manual else self._run_semaphore:
            # 自动采集排队结束后再读取状态，停止的任务不再发送浏览器请求。
            async with async_session_maker() as session:
                job = (await session.execute(statement)).scalar_one_or_none()
                if job is None:
                    return GoofishRunOnceResult(success=False, error="任务不存在")
                if not manual and not job.enabled:
                    return GoofishRunOnceResult(success=False, error="采集任务已停止")
                # 保留历史任务曾由浏览器服务执行的参数归一化。
                payload = CompassBrowserSearchRequest(
                    user_id=owner_id,
                    account_id=job.cookie_id,
                    keyword=job.keyword,
                    start_page=max(1, min(job.start_page, 50)),
                    pages=max(1, min(job.pages, 10)),
                    page_size=max(1, min(job.page_size, 50)),
                    fetch_detail=bool(job.fetch_detail),
                    detail_limit=max(0, min(job.detail_limit, 50)),
                    timeout_seconds=INTERACTIVE_SEARCH_TIMEOUT if manual else COMPASS_SEARCH_TIMEOUT,
                )
            response = await websocket_client.search_compass(payload)

        async with async_session_maker() as session:
            job = (await session.execute(statement.with_for_update())).scalar_one_or_none()
            if job is None or (not manual and not job.enabled):
                return GoofishRunOnceResult(success=False, error="采集任务已停止或不存在")

            if response.success:
                items = response.data["items"]
                count = await self._upsert_items(session, job_id, items)
                result = GoofishRunOnceResult(success=True, upserted=count, total=response.data["total"])
            else:
                result = GoofishRunOnceResult(
                    success=False, error=response.message or "闲鱼商品采集失败", code=response.code,
                )
            job.last_run_at = get_beijing_now_naive()
            job.last_error = result.error
            await complete_before_cancellation(session.commit(), operation=f"提交采集任务 {job_id} 的执行结果")

        if result.success:
            logger.info("采集任务 {} 完成，抓取 {} 条，写入 {} 条", job_id, result.total, result.upserted)
        else:
            logger.warning("采集任务 {} 失败，原因 {}", job_id, result.error)
        return result

    async def _upsert_items(
        self,
        session: AsyncSession,
        job_id: int,
        items: list[Dict[str, Any]],
    ) -> int:
        """写入本轮采集结果，由调用者与任务状态一并提交。"""
        now = get_beijing_now_naive()
        values: list[Dict[str, Any]] = []
        
        for item in items:
            item_id = str(item.get("item_id") or "").strip()
            if not item_id:
                continue
            values.append({
                "job_id": job_id,
                "item_id": item_id,
                "title": item.get("title"),
                "price": item.get("price"),
                "area": item.get("area"),
                "seller_name": item.get("seller_name"),
                "item_url": item.get("item_url"),
                "main_image": item.get("main_image"),
                "publish_time": item.get("publish_time"),
                "want_count": item.get("want_count"),
                "view_count": item.get("view_count"),
                "description": item.get("description"),
                "detail_error": item.get("detail_error"),
                "fetched_at": now,
            })
        
        if not values:
            return 0
        
        stmt = conflict_upsert(
            session.get_bind().dialect.name,
            GoofishCrawlItem.__table__,
            values,
            ("job_id", "item_id"),
            lambda incoming: {
                "title": incoming.title,
                "price": incoming.price,
                "area": incoming.area,
                "seller_name": incoming.seller_name,
                "item_url": incoming.item_url,
                "main_image": incoming.main_image,
                "publish_time": incoming.publish_time,
                "want_count": incoming.want_count,
                "view_count": func.coalesce(incoming.view_count, GoofishCrawlItem.view_count),
                "description": func.coalesce(incoming.description, GoofishCrawlItem.description),
                "detail_error": incoming.detail_error,
                "fetched_at": incoming.fetched_at,
            },
        )
        await session.execute(stmt)
        return len(values)
    
    def get_running_tasks(self) -> list[int]:
        """获取正在运行的任务ID列表"""
        return [job_id for job_id, task in self.tasks.items() if not task.done()]


# 全局实例获取函数
def get_goofish_crawl_manager(
    loop: asyncio.AbstractEventLoop | None = None,
) -> GoofishCrawlManager:
    """获取全局 Goofish 采集任务管理器"""
    return GoofishCrawlManager.get_instance(loop=loop)
