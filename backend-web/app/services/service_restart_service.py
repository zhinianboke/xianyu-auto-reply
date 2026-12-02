"""运行维护页面与公开重启接口共用的三服务重启流程。"""
from __future__ import annotations

import asyncio
import json

import aiohttp
from loguru import logger

from app.core.config import get_settings
from app.core.http_client import get_http_client
from common.schemas.common import ApiResponse
from common.services.redis_rate_limit_service import check_sliding_window_limit
from common.utils.internal_auth import build_internal_auth_headers
from common.utils.rate_limit_message import normalize_rate_limit_message
from common.utils.service_restart import SERVICE_META, detect_runtime, restart_service

PUBLIC_RESTART_WINDOW_SECONDS = 10


async def _check_public_restart_interval(service_key: str) -> ApiResponse | None:
    """跨实例为公开重启保留短暂执行窗口；参数为目标服务，拒绝时返回业务错误。"""
    try:
        async with asyncio.timeout(3):
            limit = await check_sliding_window_limit(
                "public_restart:service", service_key,
                window_seconds=PUBLIC_RESTART_WINDOW_SECONDS, max_requests=1,
            )
    except Exception:
        logger.exception(f"[服务重启] 无法检查重复请求：service={service_key}")
        return ApiResponse(success=False, code=50301, message="重启频率校验暂不可用，请稍后重试", data=None)
    if not limit.allowed:
        logger.warning(f"[服务重启] 重复请求被拒绝：service={service_key} retry_after={limit.retry_after}")
        return ApiResponse(success=False, code=42901, message=normalize_rate_limit_message(None, 429), data=None)
    return None


async def _remote_self_restart(service_key: str) -> tuple[bool, str]:
    """单次通知 Docker 消息或定时任务服务重启，不重试或跟随重定向。

    Args:
        service_key: websocket 或 scheduler。
    Returns:
        是否已接受重启，以及真实业务结果或请求失败说明。
    """
    settings = get_settings()
    base_url = settings.websocket_service_url if service_key == "websocket" else settings.scheduler_service_url
    url = f"{base_url.rstrip('/')}/internal/system/self-restart"
    request_context = {"method": "POST", "url": url, "query": {}, "headers": {}, "body": None}
    response_context = None
    try:
        headers = build_internal_auth_headers(settings.internal_api_token)
        request_context["headers"] = headers
        # 复用统一 HTTP 连接池，单次请求保留完整请求/响应详情，不自动重试副作用。
        session = await get_http_client().get_session()
        async with session.request(
            "POST", url, headers=headers, timeout=aiohttp.ClientTimeout(total=5), allow_redirects=False,
        ) as upstream:
            request_context.update(
                url=str(upstream.url), query=dict(upstream.url.query), headers=dict(upstream.request_info.headers),
            )
            response_context = {"status": upstream.status, "headers": dict(upstream.headers), "body": None}
            body = await upstream.text()
            response_context["body"] = body
            if not 200 <= upstream.status < 300:
                logger.error(f"[服务重启] 内部HTTP请求失败：request={request_context} response={response_context}")
                return False, f"服务重启响应未确认，请查询服务状态；内部接口返回 HTTP {upstream.status}"
            response = json.loads(body)
        if not isinstance(response, dict) or type(response.get("success")) is not bool:
            raise ValueError("服务重启响应格式不正确")
        success = response["success"]
        if success and (type(response.get("code")) is not int or response["code"] != 200):
            raise ValueError("服务重启响应缺少有效成功业务码")
        if not success:
            logger.error(f"[服务重启] 内部请求被拒绝：request={request_context} response={response_context}")
        return success, str(response.get("message") or "")
    except Exception as exc:
        logger.exception(f"[服务重启] 内部请求失败：request={request_context} response={response_context}")
        if isinstance(exc, asyncio.TimeoutError):
            reason = "等待响应超时"
        elif isinstance(exc, ValueError):
            reason = "内部服务响应格式不正确"
        elif isinstance(exc, aiohttp.ClientError):
            reason = "内部服务连接失败"
        else:
            reason = "无法发送或读取内部重启请求"
        return False, f"服务重启响应未确认，请查询服务状态；原因：{reason}"


async def request_service_restart(service_key: str, *, is_public: bool = False) -> ApiResponse:
    """复用运行维护流程触发指定服务重启，成功仅表示已接受请求。

    Args:
        service_key: backend-web、websocket 或 scheduler。
        is_public: 公开入口额外限制同一个目标的短期重复触发。
    Returns:
        统一业务响应，保留运行维护原有 data.mode 字段。
    """
    if service_key not in SERVICE_META:
        return ApiResponse(success=False, code=40001, message=f"未知服务：{service_key}", data=None)
    if is_public:
        rejected = await _check_public_restart_interval(service_key)
        if rejected is not None:
            return rejected
    label = SERVICE_META[service_key]["label"]
    try:
        runtime = detect_runtime()
        if service_key != "backend-web" and runtime == "docker":
            success, message = await _remote_self_restart(service_key)
            mode = runtime
        else:
            # 自身重启及本机/打包模式沿用延迟退出或独立协调进程。
            result = restart_service(service_key)
            success = result.get("success") is True
            message = result.get("message") or ""
            mode = result.get("mode")
        response = ApiResponse(
            success=success, code=200 if success else 50001,
            message=message or (f"{label}正在重启" if success else f"{label}重启失败"),
            data={"mode": mode},
        )
        logger.info(f"[服务重启] 操作完成：service={service_key} response={response.model_dump()}")
        return response
    except Exception:
        logger.exception(f"[服务重启] 操作异常：service={service_key}")
        return ApiResponse(success=False, code=50001, message=f"{label}重启失败，请稍后查询服务状态", data=None)
