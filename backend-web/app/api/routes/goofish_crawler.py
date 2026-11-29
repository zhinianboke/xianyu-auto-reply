"""
Goofish 定时采集路由模块

提供 Goofish 定时采集任务的 CRUD、启动/停止、立即执行接口
前端API路径: /api/v1/goofish/crawler/jobs
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_browser_search_user_id, get_current_active_user, get_db_session as get_db
from app.services.goofish_crawler import GoofishRunOnceResult, get_goofish_crawl_manager
from common.models.goofish_crawl_item import GoofishCrawlItem
from common.models.goofish_crawl_job import GoofishCrawlJob
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.rate_limit_message import normalize_rate_limit_message
from common.utils.request_disconnect import run_until_disconnected
from common.utils.time_utils import safe_isoformat
router = APIRouter(prefix="/goofish/crawler", tags=["Goofish定时采集"])
goofish_crawl_manager = get_goofish_crawl_manager()


class GoofishCrawlJobCreate(BaseModel):
    """创建采集任务请求"""
    cookie_id: str = Field(..., description="账号ID")
    keyword: str = Field(..., description="搜索关键词")
    interval_seconds: int = Field(900, ge=60, le=86400, description="执行间隔（秒）")
    start_page: int = Field(1, ge=1, le=50, description="起始页码")
    pages: int = Field(1, ge=1, le=10, description="抓取页数")
    page_size: int = Field(20, ge=1, le=50, description="每页数量")
    fetch_detail: bool = Field(True, description="是否抓取详情")
    detail_limit: int = Field(20, ge=0, le=50, description="详情抓取数量限制")
    enabled: bool = Field(True, description="是否启用")


# ==================== 任务列表 ====================

@router.get("/jobs")
async def list_jobs(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """获取采集任务列表"""
    try:
        # 查询当前用户的任务
        stmt = (
            select(GoofishCrawlJob)
            .where(GoofishCrawlJob.owner_id == current_user.id)
            .order_by(desc(GoofishCrawlJob.created_at))
        )
        result = await db.execute(stmt)
        jobs = result.scalars().all()
        
        # 获取每个任务的采集数量和最新采集时间
        running_job_ids = set(goofish_crawl_manager.get_running_tasks())
        job_list = []
        for job in jobs:
            # 查询采集数量
            count_stmt = select(func.count(GoofishCrawlItem.id)).where(
                GoofishCrawlItem.job_id == job.id
            )
            count_result = await db.execute(count_stmt)
            item_count = count_result.scalar() or 0
            
            # 查询最新采集时间
            latest_stmt = (
                select(GoofishCrawlItem.fetched_at)
                .where(GoofishCrawlItem.job_id == job.id)
                .order_by(desc(GoofishCrawlItem.fetched_at))
                .limit(1)
            )
            latest_result = await db.execute(latest_stmt)
            latest_fetched = latest_result.scalar()
            
            job_list.append({
                "id": job.id,
                "cookie_id": job.cookie_id,
                "keyword": job.keyword,
                "interval_seconds": job.interval_seconds,
                "start_page": job.start_page,
                "pages": job.pages,
                "page_size": job.page_size,
                "fetch_detail": job.fetch_detail,
                "detail_limit": job.detail_limit,
                "enabled": job.enabled,
                "running": job.id in running_job_ids,
                "last_run_at": safe_isoformat(job.last_run_at),
                "last_error": normalize_rate_limit_message(job.last_error),
                "item_count": item_count,
                "latest_item_fetched_at": safe_isoformat(latest_fetched),
            })
        
        return {"jobs": job_list}
        
    except Exception as e:
        logger.error(f"获取采集任务列表失败: {e}")
        return {"jobs": []}


# ==================== 创建任务 ====================

@router.post("/jobs")
async def create_job(
    payload: GoofishCrawlJobCreate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """创建采集任务"""
    try:
        job = GoofishCrawlJob(
            owner_id=current_user.id,
            cookie_id=payload.cookie_id,
            keyword=payload.keyword,
            interval_seconds=payload.interval_seconds,
            start_page=payload.start_page,
            pages=payload.pages,
            page_size=payload.page_size,
            fetch_detail=payload.fetch_detail,
            detail_limit=payload.detail_limit,
            enabled=payload.enabled,
        )
        job_id = await complete_before_cancellation(
            goofish_crawl_manager.create_job(db, job), operation="保存 Goofish 采集任务并登记调度",
        )
        
        logger.info("创建采集任务成功: job_id={}, keyword={}", job_id, payload.keyword)
        return {"success": True, "job_id": job_id, "message": "创建成功"}
        
    except Exception as e:
        await db.rollback()
        logger.error(f"创建采集任务失败: {e}")
        return ApiResponse(success=False, message=f"创建失败: {str(e)}")


async def _change_job_state(job_id: int, user_id: int, enabled: bool) -> ApiResponse:
    """设置当前用户的采集任务状态并等待调度同步。"""
    operation = "启动" if enabled else "停止"
    try:
        found = await complete_before_cancellation(
            goofish_crawl_manager.set_job_enabled(job_id=job_id, owner_id=user_id, enabled=enabled),
            operation=f"{operation} Goofish 采集任务 {job_id}",
        )
        if not found:
            return ApiResponse(success=False, message="任务不存在")
        logger.info("{} Goofish 采集任务 {}", operation, job_id)
        return ApiResponse(success=True, message=f"任务已{operation}")
    except Exception as exc:
        logger.exception("{} Goofish 采集任务 {} 失败", operation, job_id)
        return ApiResponse(success=False, message=f"{operation}失败: {exc}")


@router.post("/jobs/{job_id}/start")
async def start_job(job_id: int, user_id: int = Depends(get_browser_search_user_id)) -> ApiResponse:
    """启用任务并开始定时采集。"""
    return await _change_job_state(job_id, user_id, True)


@router.post("/jobs/{job_id}/stop")
async def stop_job(job_id: int, user_id: int = Depends(get_browser_search_user_id)) -> ApiResponse:
    """停用定时任务并取消正在进行的自动采集。"""
    return await _change_job_state(job_id, user_id, False)


# ==================== 获取任务状态 ====================

@router.get("/jobs/{job_id}/status")
async def get_job_status(
    job_id: int,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """获取采集任务状态"""
    try:
        stmt = select(GoofishCrawlJob).where(
            GoofishCrawlJob.id == job_id,
            GoofishCrawlJob.owner_id == current_user.id,
        )
        result = await db.execute(stmt)
        job = result.scalar_one_or_none()
        
        if not job:
            return ApiResponse(success=False, message="任务不存在")

        return {
            "id": job.id,
            "enabled": job.enabled,
            "running": goofish_crawl_manager.is_running(job.id),
            "last_run_at": safe_isoformat(job.last_run_at),
            "last_error": normalize_rate_limit_message(job.last_error),
        }
        
    except Exception as e:
        logger.error(f"获取任务状态失败: {e}")
        return ApiResponse(success=False, message=f"获取失败: {str(e)}")



# ==================== 立即执行一次 ====================

@router.post("/jobs/{job_id}/run-once")
async def run_once_job(
    job_id: int,
    request: Request,
    user_id: int = Depends(get_browser_search_user_id),
):
    """手动执行采集。调用方断开后，结束内部 HTTP 请求并等待清理。"""
    result = await run_until_disconnected(
        request,
        lambda: goofish_crawl_manager.run_once(job_id=job_id, owner_id=user_id, manual=True),
    )
    if result is None:
        result = GoofishRunOnceResult(success=False, error="采集请求已断开")
    response = {"success": result.success, "upserted": result.upserted, "total": result.total}
    if result.error:
        response["error"] = normalize_rate_limit_message(result.error, result.code)
    return response


# ==================== 获取采集结果 ====================

@router.get("/jobs/{job_id}/items")
async def list_job_items(
    job_id: int,
    limit: int = Query(50, ge=1, le=200, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """获取任务的采集结果"""
    try:
        # 验证任务归属
        job_stmt = select(GoofishCrawlJob).where(
            GoofishCrawlJob.id == job_id,
            GoofishCrawlJob.owner_id == current_user.id,
        )
        job_result = await db.execute(job_stmt)
        job = job_result.scalar_one_or_none()
        
        if not job:
            return {"items": []}
        
        # 查询采集结果
        stmt = (
            select(GoofishCrawlItem)
            .where(GoofishCrawlItem.job_id == job_id)
            .order_by(desc(GoofishCrawlItem.fetched_at))
            .offset(offset)
            .limit(limit)
        )
        result = await db.execute(stmt)
        items = result.scalars().all()
        
        item_list = []
        for item in items:
            item_list.append({
                "job_id": item.job_id,
                "item_id": item.item_id,
                "title": item.title,
                "price": item.price,
                "area": item.area,
                "seller_name": item.seller_name,
                "item_url": item.item_url,
                "main_image": item.main_image,
                "publish_time": item.publish_time,
                "want_count": item.want_count,
                "view_count": item.view_count,
                "description": item.description,
                "detail_error": normalize_rate_limit_message(item.detail_error),
                "fetched_at": safe_isoformat(item.fetched_at),
            })
        
        return {"items": item_list}
        
    except Exception as e:
        logger.error(f"获取采集结果失败: {e}")
        return {"items": []}


# ==================== 删除任务 ====================

@router.delete("/jobs/{job_id}")
async def delete_job(
    job_id: int,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """删除采集任务（同时删除采集结果）"""
    try:
        # 查询任务
        stmt = select(GoofishCrawlJob).where(
            GoofishCrawlJob.id == job_id,
            GoofishCrawlJob.owner_id == current_user.id,
        )
        result = await db.execute(stmt)
        job = result.scalar_one_or_none()
        
        if not job:
            return ApiResponse(success=False, message="任务不存在")

        # 删除采集结果
        from sqlalchemy import delete
        delete_items_stmt = delete(GoofishCrawlItem).where(
            GoofishCrawlItem.job_id == job_id
        )
        await db.execute(delete_items_stmt)
        
        # 删除任务
        await db.delete(job)
        await db.commit()
        
        logger.info(f"删除采集任务: job_id={job_id}")
        return ApiResponse(success=True, message="删除成功")

    except Exception as e:
        await db.rollback()
        logger.error(f"删除采集任务失败: {e}")
        return ApiResponse(success=False, message=f"删除失败: {str(e)}")
