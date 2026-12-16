"""已有账号账密认证，共用现有协议与浏览器登录。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from loguru import logger

from app.core.config import get_settings
from app.services.password_login.flow import run_protocol_login
from common.utils.internal_auth import build_internal_auth_headers

_BROWSER_AUTHENTICATION_BUDGET = 720


async def authenticate_existing_account(
    *,
    use_protocol: bool,
    session: dict[str, Any],
    session_id: str,
    account_id: str,
    account: str,
    password: str,
    show_browser: bool,
    owner_id: int,
    on_authenticated: Callable[[str, str], Awaitable[None]],
) -> None:
    """更新登录进度，认证结束后交给调用方核对身份、持久化和接入。"""

    async def finish(cookies_str: str, unb: str) -> None:
        if session.get("cancelled"):
            return
        session.update(
            status="processing",
            face_qr_url=None,
            screenshot_path=None,
            verification_url=None,
            message="账号密码认证通过，正在更新登录状态…",
        )
        await on_authenticated(cookies_str, unb)

    if use_protocol:
        authenticated: tuple[str, str] | None = None

        async def capture(cookies_str: str, unb: str) -> None:
            nonlocal authenticated
            authenticated = (cookies_str, unb)

        await run_protocol_login(
            session=session,
            account_id=account_id,
            account=account,
            password=password,
            show_browser=show_browser,
            owner_id=owner_id,
            on_authenticated=capture,
        )
        if authenticated is not None:
            await finish(*authenticated)
        return

    settings = get_settings()
    endpoint = f"{settings.websocket_service_url.rstrip('/')}/password-login/authenticate"
    payload = {
        "session_id": session_id,
        "account_id": account_id,
        "account": account,
        "password": password,
        "show_browser": show_browser,
        "user_id": owner_id,
    }
    try:
        result = await _authenticate_in_browser(session, endpoint, payload)
    except TimeoutError:
        verification = session.get("status") == "verification_required"
        session.update(
            status="failed",
            error="人脸验证超时，请重新发起重登" if verification else "登录请求超时，请稍后重试",
            failure_reason="verification_timeout" if verification else "authentication_failed",
        )
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        logger.warning(f"【{account_id}】浏览器重登接口异常: {type(exc).__name__}")
        session.update(
            status="failed", error="浏览器登录服务不可用，请稍后重试", failure_reason="login_unavailable"
        )
    else:
        if result is not None:
            await finish(*result)


async def _authenticate_in_browser(
    session: dict[str, Any], endpoint: str, payload: dict[str, Any]
) -> tuple[str, str] | None:
    headers = build_internal_auth_headers(get_settings().internal_api_token)
    attempt_url = f"{endpoint}/{payload['session_id']}"
    params = {"user_id": payload["user_id"]}
    async with httpx.AsyncClient(headers=headers, timeout=10.0, follow_redirects=False, trust_env=False) as client:
        try:
            async with asyncio.timeout(_BROWSER_AUTHENTICATION_BUDGET):
                response = await client.post(endpoint, json=payload)
                response.raise_for_status()
                started = response.json()
                if not isinstance(started, dict):
                    raise ValueError("Invalid browser authentication response")
                if not started.get("success"):
                    session.update(
                        status="failed",
                        error=started.get("message") or "无法启动账号密码登录",
                        failure_reason=started.get("failure_reason") or "authentication_failed",
                    )
                    return None

                while not session.get("cancelled"):
                    response = await client.get(attempt_url, params=params)
                    response.raise_for_status()
                    result = response.json()
                    if not isinstance(result, dict):
                        raise ValueError("Invalid browser authentication result")
                    status = result.get("status")
                    if status == "authenticated":
                        cookies_str, unb = result.get("cookies_str"), result.get("unb")
                        if not isinstance(cookies_str, str) or not isinstance(unb, str):
                            raise ValueError("Invalid browser authentication cookies")
                        return cookies_str, unb
                    if status == "verification_required":
                        session.update(
                            status=status,
                            message=result.get("message"),
                            verification_url=result.get("verification_url"),
                            screenshot_path=result.get("screenshot_path"),
                        )
                    elif status != "processing":
                        session.update(
                            status="failed",
                            error=result.get("error") or "浏览器登录会话已结束，请重试",
                            failure_reason=result.get("failure_reason") or "authentication_failed",
                        )
                        return None
                    await asyncio.sleep(1.5)
        finally:
            # 请求超时也可能已经启动远端任务，始终回收对应的认证会话。
            try:
                await client.delete(attempt_url, params=params, timeout=3.0)
            except httpx.HTTPError:
                logger.debug("浏览器认证会话清理请求未送达")
    return None
