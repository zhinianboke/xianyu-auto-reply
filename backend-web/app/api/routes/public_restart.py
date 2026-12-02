"""使用个人设置中的管理员分销秘钥重启三个主系统服务。"""
from __future__ import annotations

from fastapi import APIRouter, Header, Query, Request, Response

from app.api.public_service_access import check_public_service_access
from app.services.service_restart_service import request_service_restart
from common.schemas.common import ApiResponse

router = APIRouter(prefix="/public", tags=["公开服务重启"])


@router.post("/restart/", include_in_schema=False)
@router.post("/restart", include_in_schema=False)
async def restart_without_service(response: Response) -> ApiResponse:
    """重启路径缺少服务标识时，返回中文业务错误，不触发重启。"""
    response.headers["Cache-Control"] = "no-store"
    return ApiResponse(success=False, code=40001, message="服务标识不能为空", data=None)


@router.post("/restart/{service_key}/", include_in_schema=False)
@router.post("/restart/{service_key}")
async def public_restart(
    service_key: str, request: Request, response: Response,
    secret_key: str | None = Query(default=None, description="个人设置-分销管理中的管理员秘钥"),
    api_key: str | None = Header(default=None, alias="X-API-Key", description="未传 secret_key 时使用的管理员秘钥"),
) -> ApiResponse:
    """校验管理员秘钥及请求频率，然后按运行维护流程重启指定服务。

    Args:
        service_key: websocket、backend-web 或 scheduler（定时任务服务）。
        request: 当前 HTTP 请求。
        response: 设置禁止缓存及限流响应头。
        secret_key: 查询参数中的管理员分销秘钥。
        api_key: 查询参数缺失时使用的 X-API-Key 请求头。
    Returns:
        HTTP 200 业务响应；成功表示已触发，失败不返回业务数据。
    """
    rejected = await check_public_service_access(
        request, response, secret_key, api_key, operation="public_restart", action="重启服务",
    )
    if rejected is not None:
        return rejected
    log = request.state.public_service_log
    log.info(f"[公开重启] 请求执行：service={service_key}")
    result = await request_service_restart(service_key, is_public=True)
    if not result.success:
        result = ApiResponse(success=False, code=result.code, message=result.message, data=None)
    log.info(f"[公开重启] 执行结果：service={service_key} response={result.model_dump()}")
    return result


@router.api_route(
    "/restart/{service_key}/", methods=["GET", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"],
    include_in_schema=False,
)
@router.api_route(
    "/restart/{service_key}", methods=["GET", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"],
    include_in_schema=False,
)
async def unsupported_restart_method(
    service_key: str, request: Request, response: Response,
    secret_key: str | None = Query(default=None),
    api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> ApiResponse:
    """错误请求方法也校验秘钥并计数，返回业务错误且不触发重启。"""
    rejected = await check_public_service_access(
        request, response, secret_key, api_key, operation="public_restart", action="重启服务",
    )
    if rejected is not None:
        return rejected
    request.state.public_service_log.warning(f"[公开重启] 方法不支持：method={request.method} service={service_key}")
    return ApiResponse(success=False, code=40501, message="请求方法不支持，请使用POST请求", data=None)
