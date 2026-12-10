"""管理员付款订单查询接口：统一权限依赖、中文错误响应和只读服务调用。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from common.core.request_meta import format_request_origin
from common.models.user import User
from common.schemas.common import ApiResponse
from common.services.payment_order_query_service import (
    MAX_PAYMENT_QUERY_PAGE,
    PaymentOrderQueryService,
)


class PaymentOrderRoute(APIRoute):
    """将查询、参数和鉴权失败统一为HTTP 200业务响应；完整访问日志沿用全局中间件。"""

    def get_route_handler(self):
        """返回本模块错误边界；异常记录完整堆栈与真实请求来源。"""
        original = super().get_route_handler()

        async def handler(request: Request):
            """处理一次只读请求，任何拒绝均不返回订单或内部异常详情。"""
            try:
                response = await original(request)
            except Exception as exc:  # noqa: BLE001 -- 接口边界统一处理业务、鉴权及数据库异常。
                code, message = 50301, "付款订单查询服务暂不可用，请稍后重试"
                if isinstance(exc, HTTPException):
                    code = exc.status_code
                    message = {401: "请先登录", 403: "仅管理员可查询付款订单"}.get(code, "付款订单请求失败")
                elif isinstance(exc, RequestValidationError):
                    code, message = 40001, "付款订单查询参数不正确，请检查页码、日期及条件长度"
                elif isinstance(exc, ValueError):
                    code, message = 40001, str(exc)
                response = JSONResponse(status_code=200, content=ApiResponse(
                    success=False, code=code, message=message, data=None,
                ).model_dump())
                logger.opt(exception=exc).error(
                    "付款订单查询失败：method={} url={} query={} origin={} response={}",
                    request.method, str(request.url), str(request.query_params),
                    format_request_origin(request.scope), response.body.decode("utf-8"),
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


router = APIRouter(tags=["管理员付款订单"], route_class=PaymentOrderRoute)


@router.get("/payment-orders", response_model=ApiResponse)
async def list_payment_orders(
    _: Annotated[User, Depends(deps.get_current_admin_user)],
    session: Annotated[AsyncSession, Depends(deps.get_db_session)],
    page: int = Query(1, ge=1, le=MAX_PAYMENT_QUERY_PAGE, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页条数"),
    start_date: str | None = Query(None, max_length=10, description="创建开始日期，默认当天"),
    end_date: str | None = Query(None, max_length=10, description="创建结束日期，包含当天"),
    keyword: str = Query("", max_length=255, description="订单号、交易号、用户名或邮箱"),
    order_type: str = Query("", max_length=64, description="订单类型字典值"),
    channel: str = Query("", max_length=64, description="支付渠道字典值"),
    pay_type: str = Query("", max_length=64, description="码支付方式字典值"),
    status: str = Query("", max_length=64, description="支付状态字典值"),
) -> ApiResponse:
    """管理员分页查询全部用户的付款订单；不触发下单、支付查询或结算副作用。"""
    data = await PaymentOrderQueryService(session).list_orders(
        page=page, page_size=page_size, start_date=start_date, end_date=end_date,
        keyword=keyword, order_type=order_type, channel=channel, pay_type=pay_type, status=status,
    )
    return ApiResponse(success=True, message="付款订单查询成功", data=data)
