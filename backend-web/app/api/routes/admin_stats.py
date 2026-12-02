"""按独立数据来源提供管理员仪表盘统计，保留旧聚合接口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.services.dashboard_stats_sections_service import DashboardStatsSectionsService
from app.services.dashboard_stats_service import DashboardStatsService
from common.db.error_messages import get_public_database_error_message
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.request_disconnect import run_until_disconnected

router = APIRouter(tags=["管理员统计"])
PUBLIC_SECTIONS = {
    "accounts", "keywords", "orders", "all-orders", "effective-orders", "users", "cards", "replies",
    "personal-replies", "limits", "online", "today-orders", "today-agent-orders",
}


async def get_stats_admin_id(
    user: User = Depends(deps.get_current_admin_user),
    session: AsyncSession = Depends(deps.get_db_session),
) -> int:
    """校验管理员权限并归还鉴权连接，返回用于本人统计的用户 ID。"""
    user_id = user.id
    await complete_before_cancellation(session.close(), operation="归还管理员统计鉴权连接")
    return user_id


@router.get("/stats/{section}", response_model=ApiResponse)
async def get_stats_section(
    section: str,
    request: Request,
    user_id: int = Depends(get_stats_admin_id),
) -> ApiResponse:
    """独立查询指定统计来源，断开时取消查询并返回统一业务响应。"""
    async def query() -> dict:
        if section not in PUBLIC_SECTIONS:
            raise ValueError("统计区块不存在")
        if section == "online":
            count = await DashboardStatsService.get_online_cookies_count()
            if count is None:
                raise RuntimeError("在线账号数量暂不可用，请稍后刷新")
            return {"online_cookies": count}
        owner_id = user_id if section in {"personal-replies", "limits"} else None
        return await DashboardStatsSectionsService().get_section(section, owner_id=owner_id)

    try:
        data = await run_until_disconnected(request, query)
        if data is None:
            return ApiResponse(success=False, code=499, message="统计请求已断开")
        return ApiResponse(success=True, code=200, message="查询成功", data=data)
    except TimeoutError:
        logger.exception("管理员统计查询超时，section={} user_id={}", section, user_id)
        return ApiResponse(success=False, code=504, message="该项统计查询超时，请稍后刷新")
    except ValueError as exc:
        logger.warning("管理员统计参数无效，section={} user_id={} error={}", section, user_id, exc)
        return ApiResponse(success=False, code=40001, message=str(exc))
    except SQLAlchemyError as exc:
        logger.exception("管理员统计数据库查询失败，section={} user_id={}", section, user_id)
        return ApiResponse(
            success=False, code=503,
            message=get_public_database_error_message(exc) or "该项统计数据库查询失败，请稍后刷新",
        )
    except RuntimeError as exc:
        logger.exception("管理员统计服务查询失败，section={} user_id={}", section, user_id)
        return ApiResponse(success=False, code=503, message=str(exc))
