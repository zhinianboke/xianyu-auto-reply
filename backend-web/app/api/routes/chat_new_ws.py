"""
在线聊天(新) WebSocket 路由

功能：
1. 前端通过 WebSocket 连接后端，订阅指定账号的 IM 实时消息推送
2. 当 IM 服务器推送新消息时，后端解密后实时转发给前端
3. 支持心跳保活（ping/pong）

与 chat_new.py 的 HTTP 接口配合使用：
- 前端先通过 HTTP 接口首次加载会话列表和消息
- 然后通过此 WebSocket 接收后续的实时更新
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from jose import JWTError
from loguru import logger
from sqlalchemy import select
from starlette.websockets import WebSocketState

from app.core.security import decode_access_token
from app.services.chat_new import ImSessionManager, get_im_session_manager
from app.services.chat_subscription_access import AuthorizedChatSocket
from app.services.login_session_service import load_login_session_user
from common.db.session import async_session_maker
from common.models import User, UserRole, UserStatus
from common.models.xy_account import XYAccount

router = APIRouter(prefix="/chat-new")

# WebSocket 自定义关闭码
WS_CLOSE_UNAUTHORIZED = 4401  # 未认证（token 缺失/无效/用户失效）
WS_CLOSE_FORBIDDEN = 4403  # 已认证但无权访问该账号
WS_CLOSE_IM_OFFLINE = 4404  # IM 客户端未连接，前端应稍后重试订阅
WS_CLOSE_IM_STOPPED = 4405  # 用户主动断开，必须显式连接后才能恢复订阅


async def _authenticate_ws_user(token: str | None) -> User | None:
    """
    校验 WebSocket 连接携带的 token，返回对应的活跃用户。

    校验失败（token 缺失/无效、用户不存在或非活跃）时返回 None。
    """
    if not token:
        return None
    try:
        payload = decode_access_token(token)
    except (JWTError, ValueError, TypeError):
        return None

    async with async_session_maker() as session:
        try:
            user = await load_login_session_user(session, payload)
        except ValueError:
            return None

    if not user or user.status != UserStatus.ACTIVE:
        return None
    return user


async def _user_can_access_account(user: User, account_id: str) -> bool:
    """
    校验用户是否有权订阅指定账号的实时消息。

    管理员可访问全部；普通用户只能访问自己名下的账号（owner_id 匹配）。
    """
    if user.role == UserRole.ADMIN:
        return True

    async with async_session_maker() as session:
        result = await session.execute(
            select(XYAccount).where(XYAccount.account_id == account_id)
        )
        account = result.scalar_one_or_none()

    return account is not None and account.owner_id == user.id


@router.websocket("/ws/{account_id}")
async def chat_new_websocket(
    websocket: WebSocket,
    account_id: str,
    token: str | None = Query(default=None, description="登录令牌"),
):
    """
    在线聊天(新) WebSocket 连接

    前端连接后，会自动将此 WebSocket 注册到 ImSessionManager，
    当 IM 推送消息到达时，会实时转发给前端。

    鉴权说明：
    - 连接需通过查询参数 `token` 携带登录令牌（浏览器 WebSocket 无法设置请求头）。
    - token 无效返回关闭码 4401；无权访问该账号返回关闭码 4403。

    推送消息格式示例：
    {
        "event": "new_message",
        "cid": "会话ID",
        "message": {
            "senderId": "发送者ID",
            "senderName": "发送者名称",
            "isSelf": false,
            "type": "text",
            "text": "消息内容",
            "images": [],
            "time": 1234567890000
        }
    }

    前端可发送的消息：
    - {"type": "ping"} 心跳检测

    Args:
        websocket: WebSocket 连接
        account_id: 账号ID
        token: 登录令牌（查询参数）
    """
    # 鉴权：先 accept 再校验，确保自定义关闭码（4401/4403）能通过 WebSocket 关闭帧
    # 可靠送达浏览器（若在 accept 前 close，握手会被以 HTTP 拒绝，客户端只会收到 1006）。
    # 校验未通过时立即关闭，全程不注册到消息管理器、不下发任何数据，无信息泄露。
    await websocket.accept()

    user = await _authenticate_ws_user(token)
    if user is None:
        logger.warning(f"【{account_id}】在线聊天 WebSocket 鉴权失败：token 无效或缺失，拒绝连接")
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
        return

    if not await _user_can_access_account(user, account_id):
        logger.warning(
            f"【{account_id}】用户 {user.id} 无权订阅该账号实时消息，拒绝连接"
        )
        await websocket.close(code=WS_CLOSE_FORBIDDEN)
        return

    logger.info(f"【{account_id}】在线聊天 WebSocket 已连接（用户 {user.id}）")

    manager = get_im_session_manager()
    subscription = AuthorizedChatSocket(websocket, account_id, token)
    try:
        # 权限已校验；重建上游 IM 后才确认订阅，不能只反复重连网页链路。
        client = await asyncio.wait_for(manager.ensure_im_connected(account_id), timeout=90)
        if client is None:
            await websocket.close(code=WS_CLOSE_IM_STOPPED)
            return
        # 注册到管理器，开始接收推送
        await manager.register_ws_client(account_id, subscription)

        # 发送连接成功消息
        await subscription.send_text(json.dumps({
            "event": "connected",
            "account_id": account_id,
            "message": "WebSocket 已连接，等待实时消息推送",
        }, ensure_ascii=False))

        # 持续接收前端消息（心跳等）
        await _receive_loop(websocket, account_id, manager, token, subscription)

    except WebSocketDisconnect:
        logger.info(f"【{account_id}】在线聊天 WebSocket 已断开")
    except Exception as e:
        logger.exception(f"【{account_id}】在线聊天 WebSocket 异常: {e}")
        if websocket.application_state == WebSocketState.CONNECTED:
            try:
                await subscription.close(
                    code=WS_CLOSE_IM_STOPPED if manager.is_stopped(account_id) else WS_CLOSE_IM_OFFLINE,
                    reason="聊天连接暂不可用，请稍后重试",
                )
            except (WebSocketDisconnect, RuntimeError) as close_error:
                logger.warning(f"【{account_id}】聊天订阅已关闭或连接已离开: {close_error}")
    finally:
        await manager.unregister_ws_client(account_id, subscription)
        logger.info(f"【{account_id}】在线聊天 WebSocket 已清理")


async def _receive_loop(
    websocket: WebSocket,
    account_id: str,
    manager: ImSessionManager,
    token: str | None,
    subscription: AuthorizedChatSocket | None = None,
):
    """
    接收前端 WebSocket 消息的循环

    目前支持：
    - ping: 心跳，回复 pong
    - 其他: 忽略

    Args:
        websocket: WebSocket 连接
        account_id: 账号ID（用于日志）
        manager: IM 会话管理器
        token: 登录访问令牌。
        subscription: 管理器注册的同一订阅包装，所有发送及关闭共用发送锁。
    """
    subscription = subscription or AuthorizedChatSocket(websocket, account_id, token)
    try:
        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=15)
            except asyncio.TimeoutError:
                if not await subscription.authorize():
                    return
                continue
            if not await subscription.authorize():
                return
            try:
                msg = json.loads(data)
            except json.JSONDecodeError:
                continue

            msg_type = msg.get("type", "")

            if msg_type == "ping":
                client = manager.clients.get(account_id)
                if not client or not client.is_connected:
                    logger.warning(
                        f"【{account_id}】IM 客户端已断开，关闭前端实时消息订阅"
                    )
                    await subscription.close(code=WS_CLOSE_IM_OFFLINE)
                    return
                await subscription.send_text(
                    json.dumps({"event": "pong"}, ensure_ascii=False)
                )
            else:
                logger.info(
                    f"【{account_id}】收到前端未知消息类型: {msg_type}"
                )
    except WebSocketDisconnect:
        raise
    except Exception as e:
        logger.error(f"【{account_id}】接收前端消息异常: {e}")
        raise
