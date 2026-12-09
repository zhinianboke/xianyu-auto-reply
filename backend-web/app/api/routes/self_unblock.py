"""公开自助解封 API：参数白名单、按来源限流及订单查询凭证校验。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.services.self_unblock_service import SelfUnblockRejected, SelfUnblockService
from common.schemas.common import ApiResponse
from common.services.redis_rate_limit_service import check_sliding_window_limit
from common.utils.http_utils import get_client_ip


class SelfUnblockRoute(APIRoute):
    """参数与运行错误统一返回 HTTP 200 业务失败，禁止静默或假成功。"""

    def get_route_handler(self):
        """包装当前公开端点，不影响其他模块接口。"""
        original = super().get_route_handler()

        async def handler(request: Request):
            """始终关闭接口缓存，并只返回明确的业务错误。"""
            try:
                response = await original(request)
            except RequestValidationError:
                response = JSONResponse(content=ApiResponse(
                    success=False, code=40001, message="自助解封参数格式不正确，请检查填写内容",
                ).model_dump())
            except SelfUnblockRejected as exc:
                response = JSONResponse(content=ApiResponse(success=False, code=exc.code, message=str(exc)).model_dump())
            except Exception as exc:  # noqa: BLE001 - 公开接口将未预期故障转换为统一中文响应。
                logger.opt(exception=exc).error("自助解封请求失败：method={} path={}", request.method, request.url.path)
                response = JSONResponse(content=ApiResponse(
                    success=False, code=50001, message="自助解封暂不可用，请稍后重试或联系管理员",
                ).model_dump())
            response.headers["Cache-Control"] = "no-store"
            return response
        return handler


router = APIRouter(prefix="/payment/self-unblock", tags=["自助解封"], route_class=SelfUnblockRoute)
DatabaseSession = Annotated[AsyncSession, Depends(deps.get_db_session)]


class IdentityRequest(BaseModel):
    """单项身份不查询存在性，双项身份必须匹配；不接受目标ID、金额或用户状态。"""
    model_config = ConfigDict(extra="forbid")
    username: str = Field(default="", max_length=64)
    email: str = Field(default="", max_length=255)


class OrderRequest(IdentityRequest):
    """解封订单创建请求，金额由后端当前有效配置决定。"""
    pay_type: str | None = Field(default=None, max_length=16)


async def limit_request(request: Request) -> None:
    """复用全局Redis滑动窗口，创建与查询分开限流；不识别IP则拒绝。"""
    ip = get_client_ip(request)
    if not ip:
        raise SelfUnblockRejected("无法识别请求来源，请稍后重试")
    operation, limit = {
        "create_order": ("order", 10),
        "check_identity": ("check", 20),
    }.get(request.scope["route"].name, ("query", 120))
    result = await check_sliding_window_limit(
        f"self_unblock_{operation}", ip, window_seconds=60,
        max_requests=limit,
    )
    if not result.allowed:
        raise SelfUnblockRejected("请求过于频繁，请稍后重试", 42901)


@router.get("/options", response_model=ApiResponse, dependencies=[Depends(limit_request)])
async def get_options(session: DatabaseSession) -> ApiResponse:
    """无需登录读取启用状态、金额和支付选项，不返回完整系统设置。"""
    return ApiResponse(success=True, data=await SelfUnblockService(session).get_options())


@router.post("/check", response_model=ApiResponse, dependencies=[Depends(limit_request)])
async def check_identity(payload: IdentityRequest, session: DatabaseSession) -> ApiResponse:
    """仅双项输入校验用户匹配，结果不返回实际用户编号或状态。"""
    service = SelfUnblockService(session)
    await service.get_configured_amount()
    identity = await service.check_identity(payload.username, payload.email)
    return ApiResponse(success=True, data={"username": identity.username, "email": identity.email})


@router.post("/orders", response_model=ApiResponse, dependencies=[Depends(limit_request)])
async def create_order(payload: OrderRequest, session: DatabaseSession) -> dict:
    """用户确认后下单；不自动重试请求，不提前启用账号。"""
    return await SelfUnblockService(session).create_order(payload.username, payload.email, payload.pay_type)


@router.get("/orders/{order_no}", response_model=ApiResponse, dependencies=[Depends(limit_request)])
async def get_status(order_no: str, request: Request, session: DatabaseSession) -> ApiResponse:
    """凭订单号和独立查询凭证返回当前支付与解封结果，不能查询余额充值或广告订单。"""
    token = request.headers.get("X-Unblock-Token", "")
    if len(order_no) > 64 or len(token) != 43 or not token.isascii():
        raise SelfUnblockRejected("订单不存在或查询凭证无效")
    return ApiResponse(success=True, data=await SelfUnblockService(session).get_status(order_no, token))
