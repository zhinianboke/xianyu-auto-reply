"""公开服务接口共用的请求日志、可信客户端 IP、限流及管理员秘钥校验。"""
from __future__ import annotations

import asyncio
from ipaddress import ip_address
from uuid import uuid4

from fastapi import Request, Response
from loguru import logger

from app.api.routes.external_shared import validate_secret_key
from app.services.external_account_service import ExternalAccountAccessError
from app.services.public_service_auth import get_public_service_admin_id
from common.schemas.common import ApiResponse
from common.services.redis_rate_limit_service import check_sliding_window_limit
from common.utils.http_utils import get_client_ip
from common.utils.rate_limit_message import normalize_rate_limit_message

WINDOW_SECONDS = 30
MAX_REQUESTS = 15


async def check_public_service_access(
    request: Request, response: Response, secret_key: str | None, api_key: str | None,
    *, operation: str = "public_status", action: str = "查询服务状态",
) -> ApiResponse | None:
    """校验可信 IP、操作限流及管理员秘钥；通过后记录真实管理员身份。

    Args:
        request: 前端代理转发的请求。
        response: 设置禁止缓存及限流响应头。
        secret_key: 查询参数秘钥，显式传入时优先使用。
        api_key: 查询参数缺失时使用的 X-API-Key 请求头。
        operation: 操作日志标识和 Redis 限流命名空间，查询与重启独立计数。
        action: 权限拒绝提示中的中文操作名称。
    Returns:
        失败的统一业务响应；全部校验通过时为 None。
    """
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-RateLimit-Limit"] = str(MAX_REQUESTS)
    response.headers["X-RateLimit-Window"] = str(WINDOW_SECONDS)
    client_ip = get_client_ip(request)
    request_id = getattr(request.state, "request_id", None) or uuid4().hex
    log = logger.bind(request_id=request_id, operation=operation, client_ip=client_ip)
    request.state.public_service_log = log
    log.info(f"[公开服务] 接口请求：method={request.method} path={request.url.path} query={request.query_params} headers={dict(request.headers)}")
    if client_ip is None:
        log.warning("[公开服务] 无法识别连接对端，拒绝请求")
        return ApiResponse(success=False, code=40001, message="无法识别客户端IP", data=None)
    try:
        address = ip_address(client_ip)
        client_ip = str(getattr(address, "ipv4_mapped", None) or address)
    except ValueError:
        log.warning(f"[公开服务] 无法识别客户端IP：{client_ip}")
        return ApiResponse(success=False, code=40001, message="无法识别客户端IP", data=None)
    secret_key, secret_error = validate_secret_key(secret_key if secret_key is not None else api_key)
    try:
        async with asyncio.timeout(5):
            limit = await check_sliding_window_limit(
                f"{operation}:ip", client_ip, window_seconds=WINDOW_SECONDS, max_requests=MAX_REQUESTS,
            )
    except Exception:
        log.exception("[公开服务] Redis限流检查失败，拒绝请求")
        return ApiResponse(success=False, code=50301, message="访问频率校验暂不可用，请稍后重试", data=None)
    response.headers["X-RateLimit-Remaining"] = str(limit.remaining)
    if not limit.allowed:
        response.headers["Retry-After"] = str(limit.retry_after)
        log.warning(f"[公开服务] 请求超过限制：retry_after={limit.retry_after}")
        return ApiResponse(
            success=False, code=42901,
            message=normalize_rate_limit_message(secret_error.message if secret_error else None, 429), data=None,
        )
    if secret_error is not None:
        log.warning(f"[公开服务] 秘钥参数校验失败：{secret_error.message}")
        return secret_error
    try:
        async with asyncio.timeout(5):
            admin_id = await get_public_service_admin_id(secret_key, action)
    except ExternalAccountAccessError as exc:
        log.warning(f"[公开服务] 管理员秘钥校验失败：{exc.message}")
        return ApiResponse(success=False, code=exc.code, message=exc.message, data=None)
    except Exception:
        log.exception("[公开服务] 管理员秘钥校验异常，拒绝请求")
        return ApiResponse(success=False, code=50302, message="秘钥校验暂不可用，请稍后重试", data=None)
    request.state.public_service_log = log.bind(owner_id=admin_id)
    request.state.public_service_log.info(f"[公开服务] 管理员秘钥校验通过：user_id={admin_id}")
    return None
