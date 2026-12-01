"""订单趋势接口，保留原路径和响应协议并在断开时取消数据库查询。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.services.order_trend_service import OrderTrendService
from common.db.error_messages import get_public_database_error_message
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.auth_scope import resolve_owner_scope
from common.utils.request_disconnect import run_until_disconnected

router = APIRouter(tags=["cookies"])


async def get_trend_owner_id(
    current_user: User = Depends(deps.get_current_active_user),
    session: AsyncSession = Depends(deps.get_db_session),
) -> int | None:
    """管理员统计全局，普通用户统计本人，确定范围后归还鉴权连接。"""
    owner_id, _ = resolve_owner_scope(current_user)
    await complete_before_cancellation(session.close(), operation="归还订单趋势鉴权连接")
    return owner_id


@router.get(
    "/stats/order-trend", response_model=ApiResponse,
    operation_id="get_order_amount_trend_api_v1_cookies_stats_order_trend_get",
)
async def get_order_amount_trend(
    request: Request, owner_id: int | None = Depends(get_trend_owner_id),
) -> ApiResponse:
    """获取最近三十天的金额趋势，失败与超时返回明确的业务错误。"""
    try:
        trend = await run_until_disconnected(
            request, lambda: OrderTrendService().get_trend(owner_id=owner_id, days=30),
        )
        if trend is None:
            return ApiResponse(success=False, code=499, message="订单趋势请求已断开")
        return ApiResponse(success=True, message="获取订单金额趋势成功", data={"trend": trend})
    except TimeoutError:
        return ApiResponse(success=False, code=504, message="订单趋势查询超时，请稍后刷新")
    except SQLAlchemyError as exc:
        return ApiResponse(
            success=False, code=503,
            message=get_public_database_error_message(exc) or "订单趋势数据库查询失败，请稍后刷新",
        )
    except Exception:
        logger.exception("订单趋势接口查询失败，owner_id={}", owner_id)
        return ApiResponse(success=False, code=500, message="订单趋势查询失败，请稍后刷新")
