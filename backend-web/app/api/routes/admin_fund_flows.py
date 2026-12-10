"""个人和用户管理资金流水查询：精确用户隔离与统一中文响应。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.services.fund_flow_service import FundFlowQueryError, FundFlowService
from common.core.request_meta import format_request_origin
from common.models.user import User
from common.schemas.common import ApiResponse


class FundFlowRoute(APIRoute):
    """将鉴权、参数及数据库故障转换为 HTTP 200 业务失败，不影响旧接口。"""

    forbidden_message = "当前账号无权查询个人资金流水"

    def get_route_handler(self):
        """返回专用错误边界；请求及响应由现有全局请求日志中间件完整记录。"""
        original = super().get_route_handler()

        async def handler(request: Request):
            """执行只读查询，拒绝时不返回任何流水，异常日志保留连接来源。"""
            try:
                response = await original(request)
            except Exception as exc:
                code, message = 50301, "资金流水服务暂不可用，请稍后重试"
                if isinstance(exc, HTTPException):
                    code = exc.status_code
                    message = {401: "请先登录", 403: self.forbidden_message}.get(code, str(exc.detail))
                elif isinstance(exc, RequestValidationError):
                    code, message = 40001, "资金流水查询参数不正确，请检查用户、页码及查询条件"
                elif isinstance(exc, FundFlowQueryError):
                    code, message = 40001, str(exc)
                response = JSONResponse(status_code=200, content=ApiResponse(
                    success=False, code=code, message=message, data=None,
                ).model_dump())
                logger.opt(exception=exc).error(
                    "用户资金流水查询失败：method={} url={} query={} origin={} response={}",
                    request.method, str(request.url), str(request.query_params),
                    format_request_origin(request.scope), response.body.decode("utf-8"),
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


class AdminFundFlowRoute(FundFlowRoute):
    """管理员路由保留专用的权限拒绝文案。"""

    forbidden_message = "仅管理员可查询用户资金流水"


router = APIRouter(tags=["管理员资金流水"], route_class=AdminFundFlowRoute)
personal_router = APIRouter(tags=["个人资金流水"], route_class=FundFlowRoute)

FlowPage = Annotated[int, Query(ge=1, description="页码")]
FlowPageSize = Annotated[int, Query(ge=1, le=100, description="每页条数")]
FlowType = Annotated[str, Query(alias="type", max_length=64, description="收支类型字典值")]
FlowDescription = Annotated[str, Query(max_length=500, description="流水描述字面包含查询")]
FlowScene = Annotated[str, Query(max_length=64, description="流水类型：触发场景字典值")]


@router.get("/users/{user_id}/fund-flows", response_model=ApiResponse)
async def list_user_fund_flows(
    user_id: int = Path(ge=1, le=2**63 - 1, description="目标用户编号"),
    page: FlowPage = 1,
    page_size: FlowPageSize = 20,
    flow_type: FlowType = "",
    description: FlowDescription = "",
    scene: FlowScene = "",
    _: User = Depends(deps.get_current_admin_user),
    session: AsyncSession = Depends(deps.get_db_session),
) -> ApiResponse:
    """按路径中的用户精确分页，管理员权限在读取目标及流水之前校验。"""
    data = await FundFlowService(session).get_user_fund_flows(
        user_id=user_id, page=page, page_size=page_size,
        flow_type=flow_type, description=description, scene=scene,
    )
    return ApiResponse(success=True, message="资金流水查询成功", data=data)


@personal_router.get("/me/fund-flows", response_model=ApiResponse)
async def list_my_fund_flows(
    page: FlowPage = 1,
    page_size: FlowPageSize = 20,
    flow_type: FlowType = "",
    description: FlowDescription = "",
    scene: FlowScene = "",
    current_user: User = Depends(deps.get_current_active_user),
    session: AsyncSession = Depends(deps.get_db_session),
) -> ApiResponse:
    """个人入口仅用已认证用户的编号查询；任何角色都不能通过这一入口指定其他用户。"""
    data = await FundFlowService(session).get_user_fund_flows(
        user_id=current_user.id, page=page, page_size=page_size,
        flow_type=flow_type, description=description, scene=scene,
    )
    return ApiResponse(success=True, message="资金流水查询成功", data=data)
