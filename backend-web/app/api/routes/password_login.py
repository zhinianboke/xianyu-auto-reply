"""
密码登录路由 - Backend-Web服务

功能：
1. 账号密码登录入口：按模式分流——协议方式（本进程执行）/ 浏览器方式（代理 websocket）
2. 登录状态查询：pl_ 前缀→本地协议会话（校验归属）；否则→代理 websocket
3. 取消登录：同上双路

模式选择（password_login.mode）：
- browser：强制浏览器（代理 websocket，现状不变）
- protocol：强制协议（不做运行期回退）
- 历史 auto、缺失值或非法值：按 browser 处理，不再读取环境变量决定登录方式
"""
from __future__ import annotations

from datetime import time

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from loguru import logger
from pydantic import BaseModel, Field

from app.api import deps
from app.core.config import get_settings
from app.services.account_service import AccountService
from app.services.account_relogin import (
    MAX_INTERVAL_HOURS,
    SESSION_PREFIX as RELOGIN_PREFIX,
    ReloginError,
    account_relogin_service,
)
from app.services.face_screenshot_access import sign_face_screenshot_url
from app.services.password_login import password_login_manager
from app.services.password_login.manager import SESSION_PREFIX
from app.services.password_login.settings import use_protocol_login
from common.models.user import User
from common.services.account_limit_service import AccountLimitExceededError, AccountLimitService
from common.utils.internal_auth import (
    INTERNAL_AUTH_HEADER,
    build_internal_auth_headers,
    require_valid_internal_token,
)

router = APIRouter(prefix="/password-login", tags=["密码登录"])
relogin_internal_router = APIRouter(prefix="/internal/password-login/relogin", include_in_schema=False)

settings = get_settings()


# ==================== 请求模型 ====================

class PasswordLoginRequest(BaseModel):
    """密码登录请求"""
    account_id: str
    account: str
    password: str
    show_browser: bool = False


class ReloginSettingsRequest(BaseModel):
    enabled: bool
    interval_hours: int = Field(strict=True, ge=1, le=MAX_INTERVAL_HOURS)
    daily_time: str | None = Field(
        default=None, strict=True, min_length=5, max_length=5, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$",
    )


# ==================== 路由 ====================

@router.post("")
async def password_login(
    request: PasswordLoginRequest,
    current_user: User = Depends(deps.get_current_active_user),
    account_service: AccountService = Depends(deps.get_account_service),
):
    """账号密码登录入口：按模式分流协议/浏览器。"""
    if not request.account_id or not request.account or not request.password:
        return {"success": False, "message": "账号ID、登录账号和密码不能为空"}
    existing_global = await account_service.get_account_by_identifier(request.account_id)
    if existing_global is not None and existing_global.owner_id != current_user.id:
        return {"success": False, "message": "账号已被其他用户占用，无法发起登录"}

    # 新账号先做限额校验（快速失败）
    existing = await account_service.get_account_for_user(current_user.id, request.account_id)
    if not existing:
        try:
            await AccountLimitService(account_service.session).ensure_can_add_account(current_user.id)
        except AccountLimitExceededError as exc:
            return {"success": False, "message": str(exc)}

    use_protocol = await use_protocol_login(account_service.session)
    logger.info(
        f"【{current_user.username}】账号密码登录 {request.account_id}: "
        f"{'协议' if use_protocol else '浏览器'}模式"
    )

    if use_protocol:
        session_id = password_login_manager.start(
            account_id=request.account_id,
            account=request.account,
            password=request.password,
            show_browser=request.show_browser,
            owner_id=current_user.id,
        )
        return {
            "success": True,
            "session_id": session_id,
            "status": "processing",
            "message": "登录任务已启动，请等待...",
        }

    # 浏览器方式：代理到 websocket（现状不变）
    return await _proxy_ws_login(request, current_user.id)


async def _proxy_ws_login(request: PasswordLoginRequest, user_id: int) -> dict:
    """代理浏览器登录到 websocket 服务。"""
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{settings.websocket_service_url}/password-login",
                headers=build_internal_auth_headers(settings.internal_api_token),
                follow_redirects=False,
                json={
                    "account_id": request.account_id,
                    "account": request.account,
                    "password": request.password,
                    "show_browser": True,  # 浏览器方式强制有头
                    "user_id": user_id,
                },
            )
            if resp.status_code == 200:
                return resp.json()
            logger.error(f"WebSocket服务返回错误: {resp.status_code}")
            return {"success": False, "message": f"登录服务异常: {resp.status_code}"}
    except httpx.ConnectError:
        logger.error("无法连接到WebSocket服务")
        return {"success": False, "message": "登录服务不可用，请稍后重试"}
    except Exception as e:
        logger.error(f"账号密码登录异常: {e}")
        return {"success": False, "message": f"登录失败: {str(e)}"}


@router.post("/relogin/{account_id}")
async def start_account_relogin(
    account_id: str,
    current_user: User = Depends(deps.get_current_active_user),
):
    try:
        session_id = await account_relogin_service.start(current_user.id, account_id)
    except ReloginError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return {"success": True, "session_id": session_id, "status": "processing"}


@router.get("/relogin/{account_id}")
async def get_account_relogin(
    account_id: str,
    current_user: User = Depends(deps.get_current_active_user),
):
    try:
        return await account_relogin_service.get_settings(current_user.id, account_id)
    except ReloginError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.put("/relogin/{account_id}")
async def set_account_relogin(
    account_id: str,
    request: ReloginSettingsRequest,
    current_user: User = Depends(deps.get_current_active_user),
):
    changes = {}
    if "daily_time" in request.model_fields_set:
        changes["daily_time"] = time.fromisoformat(request.daily_time) if request.daily_time is not None else None
    try:
        return await account_relogin_service.set_settings(
            current_user.id, account_id, request.enabled, request.interval_hours, **changes,
        )
    except ReloginError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@relogin_internal_router.post("/dispatch")
async def dispatch_account_relogin(
    token: str | None = Header(default=None, alias=INTERNAL_AUTH_HEADER),
):
    require_valid_internal_token(token, settings.internal_api_token)
    return {"success": True, "count": await account_relogin_service.dispatch()}


@router.get("/check/{session_id}")
async def check_login_status(
    session_id: str,
    response: Response,
    current_user: User = Depends(deps.get_current_active_user),
):
    """查询登录状态：pl_ 前缀→本地协议会话（校验归属）；否则→代理 websocket。"""
    if session_id.startswith(RELOGIN_PREFIX):
        response.headers["Cache-Control"] = "no-store"
        result = await account_relogin_service.status(current_user.id, session_id)
        if result is None:
            return {"status": "not_found", "message": "会话不存在或已过期"}
        account_pk = result.pop("account_pk", None)
        screenshot = result.pop("screenshot_path", None)
        if screenshot:
            try:
                result["screenshot_path"] = sign_face_screenshot_url(
                    screenshot, current_user, result["account_id"], account_pk=account_pk,
                )
            except ValueError:
                logger.warning("账号重登验证截图不可用: account_pk={}", account_pk)
        return result

    # 本地协议会话
    if session_id.startswith(SESSION_PREFIX):
        result = password_login_manager.get_status(session_id, current_user.id)
        if result is None:
            return {"status": "not_found", "message": "会话不存在或已过期"}
        return result

    # 浏览器会话：代理 websocket
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{settings.websocket_service_url}/password-login/check/{session_id}",
                params={"user_id": current_user.id},
                headers=build_internal_auth_headers(settings.internal_api_token),
                follow_redirects=False,
            )
            if resp.status_code == 200:
                result = resp.json()
                if result.get("screenshot_path"):
                    result["screenshot_path"] = sign_face_screenshot_url(
                        result["screenshot_path"], current_user, result.get("account_id") or "",
                    )
                return result
            return {"status": "error", "message": f"查询服务异常: {resp.status_code}"}
    except httpx.ConnectError:
        return {"status": "error", "message": "登录服务不可用，请稍后重试"}
    except Exception as e:
        logger.error(f"检查登录状态异常: {e}")
        return {"status": "error", "message": str(e)}


@router.delete("/cancel/{session_id}")
async def cancel_login(
    session_id: str,
    current_user: User = Depends(deps.get_current_active_user),
):
    """取消登录会话：pl_ 前缀→本地协议会话（校验归属）；否则→代理 websocket。"""
    if session_id.startswith(RELOGIN_PREFIX):
        ok = await account_relogin_service.cancel(current_user.id, session_id)
        return {"success": ok, "message": "登录会话已取消" if ok else "会话不存在或已结束"}

    if session_id.startswith(SESSION_PREFIX):
        ok = password_login_manager.cancel(session_id, current_user.id)
        return {"success": ok, "message": "登录会话已取消" if ok else "会话不存在"}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.delete(
                f"{settings.websocket_service_url}/password-login/cancel/{session_id}",
                params={"user_id": current_user.id},
                headers=build_internal_auth_headers(settings.internal_api_token),
                follow_redirects=False,
            )
            if resp.status_code == 200:
                return resp.json()
            return {"success": False, "message": f"取消服务异常: {resp.status_code}"}
    except httpx.ConnectError:
        return {"success": False, "message": "登录服务不可用，请稍后重试"}
    except Exception as e:
        logger.error(f"取消登录会话异常: {e}")
        return {"success": False, "message": str(e)}
