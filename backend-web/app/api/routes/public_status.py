"""使用管理员分销秘钥查询状态，通过前端代理访问并按真实 IP 执行 Redis 限流。"""
from __future__ import annotations

from fastapi import APIRouter, Header, Query, Request, Response

from app.api.public_service_access import check_public_service_access
from app.services.public_status_service import get_public_status
from common.schemas.common import ApiResponse

router = APIRouter(prefix="/public", tags=["公开状态"])


@router.get("/status/", include_in_schema=False)
@router.get("/status")
async def public_status(
    request: Request, response: Response,
    secret_key: str | None = Query(default=None, description="个人设置-分销管理中的管理员秘钥"),
    api_key: str | None = Header(default=None, alias="X-API-Key", description="未传 secret_key 查询参数时使用的管理员秘钥"),
) -> ApiResponse:
    """校验请求 IP、限流和管理员秘钥，返回四服务、在线账号数及全局总数。"""
    rejected = await check_public_service_access(request, response, secret_key, api_key)
    if rejected is not None:
        return rejected
    log = request.state.public_service_log
    try:
        data = await get_public_status()
    except Exception:
        log.exception("[公开状态] 状态查询失败")
        return ApiResponse(success=False, code=50302, message="服务状态查询暂不可用，请稍后重试", data=None)
    log.info("[公开状态] 查询完成：data={}", data)
    unavailable = []
    if not data["online_accounts_available"]:
        unavailable.append("在线账号数量")
    if not data["totals_available"]:
        unavailable.append("用户和账号总数")
    return ApiResponse(
        success=True, code=200,
        message="查询成功" if not unavailable else f"状态查询完成，{'、'.join(unavailable)}暂不可用",
        data=data,
    )


@router.api_route(
    "/status/", methods=["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"],
    include_in_schema=False,
)
@router.api_route(
    "/status", methods=["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"],
    include_in_schema=False,
)
async def unsupported_status_method(
    request: Request, response: Response,
    secret_key: str | None = Query(default=None),
    api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> ApiResponse:
    """错误方法同样校验秘钥并计入限流，通过后返回 HTTP 200 中文方法错误。"""
    rejected = await check_public_service_access(request, response, secret_key, api_key)
    if rejected is not None:
        return rejected
    request.state.public_service_log.warning("[公开状态] 请求方法不支持：method={} path={}", request.method, request.url.path)
    return ApiResponse(success=False, code=40501, message="请求方法不支持，请使用GET请求", data=None)
