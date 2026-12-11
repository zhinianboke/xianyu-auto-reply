"""管理员全用户异常检查：只读扫描、后端分页及统一中文业务失败响应。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.services.user_anomaly_service import UserAnomalyCheckError, UserAnomalyService
from common.core.request_meta import format_request_origin
from common.db.error_messages import get_public_database_error_message
from common.models.user import User
from common.schemas.common import ApiResponse


class UserAnomalyRoute(APIRoute):
    """本模块统一错误边界，检查失败不返回部分结果或内部数据库信息。"""

    def get_route_handler(self):
        """返回只读接口处理函数，实际请求/响应参数由公共请求日志记录。"""
        original = super().get_route_handler()

        async def handler(request: Request):
            """鉴权后执行检查，错误向用户明确展示并保留上下文和异常堆栈。"""
            try:
                response = await original(request)
            except Exception as exc:
                code, message = 50301, "异常用户检查失败，请稍后重试"
                if isinstance(exc, HTTPException):
                    code = exc.status_code
                    message = {401: "请先登录", 403: "仅管理员可检查异常用户"}.get(code, "异常用户请求失败")
                elif isinstance(exc, RequestValidationError):
                    code, message = 40001, "异常用户检查参数不正确，请检查页码及每页条数"
                elif isinstance(exc, UserAnomalyCheckError):
                    code, message = 40001, str(exc)
                else:
                    message = get_public_database_error_message(exc) or message
                response = JSONResponse(status_code=200, content=ApiResponse(
                    success=False, code=code, message=message, data=None,
                ).model_dump())
                logger.opt(exception=exc).error(
                    "异常用户检查失败：method={} url={} query={} origin={} response={}",
                    request.method, str(request.url), str(request.query_params),
                    format_request_origin(request.scope), response.body.decode("utf-8"),
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


router = APIRouter(tags=["异常用户检查"], route_class=UserAnomalyRoute)


@router.get("/users/anomalies", response_model=ApiResponse)
async def check_user_anomalies(
    page: int = Query(1, ge=1, description="异常结果页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页条数"),
    anomaly_type: str | None = Query(None, description="异常类型字典值，空值查询全部"),
    _: User = Depends(deps.get_current_admin_user),
    session: AsyncSession = Depends(deps.get_db_session),
) -> ApiResponse:
    """仅管理员可按异常类型分页核对全体用户的余额、流水和提货链接代销订单。"""
    selected_type = anomaly_type.strip() if anomaly_type else None
    data = await UserAnomalyService(session).scan(page, page_size, selected_type or None)
    logger.info("异常用户检查完成：checked_users={} anomalies={} page={} page_size={} anomaly_type={}",
                data["checked_users"], data["total"], page, page_size, selected_type or "全部")
    return ApiResponse(success=True, code=200, message="异常用户检查完成", data=data)
