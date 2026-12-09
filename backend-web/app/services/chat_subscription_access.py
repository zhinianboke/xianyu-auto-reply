"""聊天订阅实时授权：每次发送前检查令牌、当前密码与账号归属，失效立即关闭。"""
from __future__ import annotations

import asyncio

from loguru import logger
from sqlalchemy import select
from starlette.websockets import WebSocket, WebSocketState

from app.core.security import decode_access_token
from app.services.login_session_service import load_login_session_user
from common.db.session import async_session_maker
from common.models.user import UserStatus
from common.models.xy_account import XYAccount
from common.utils.auth_scope import is_admin_user


async def require_chat_subscription(websocket: WebSocket, account_id: str, token: str | None) -> bool:
    """校验当前会话及资源归属；授权返回 True，失败关闭且不下发业务数据。"""
    code = 4401
    try:
        payload = decode_access_token(token or "")
        async with async_session_maker() as session:
            user = await load_login_session_user(session, payload)
            if user.status != UserStatus.ACTIVE:
                raise ValueError("登录会话已失效")
            statement = select(XYAccount.id).where(XYAccount.account_id == account_id)
            if not is_admin_user(user):
                statement = statement.where(XYAccount.owner_id == user.id)
            code = 4403
            allowed = (await session.execute(statement)).scalar_one_or_none() is not None
        if allowed:
            return True
    except ValueError:
        code = 4401
    except Exception:  # noqa: BLE001 - 授权基础设施故障必须停止推送并记录堆栈。
        code = 4401
        logger.exception("聊天订阅授权检查失败：account_id={}", account_id)
    if websocket.application_state == WebSocketState.CONNECTED:
        try:
            await websocket.close(code=code, reason="登录或账号权限已失效，请重新登录")
        except RuntimeError:
            logger.info("聊天订阅已关闭：account_id={}", account_id)
    return False


class AuthorizedChatSocket:
    """包装单个前端连接，在每条推送前重新授权；不改变 IM 连接生命周期。"""

    def __init__(self, websocket: WebSocket, account_id: str, token: str | None):
        """保存已握手连接及凭证，并用发送锁串行化该连接的授权、发送和关闭。"""
        self.websocket, self.account_id, self.token = websocket, account_id, token
        self._send_lock = asyncio.Lock()

    async def send_text(self, data: str) -> None:
        """检查最新权限后发送；失效抛错供管理器移除订阅，不发送受限内容。"""
        async with self._send_lock:
            if not await require_chat_subscription(self.websocket, self.account_id, self.token):
                raise ValueError("聊天订阅已失效")
            await self.websocket.send_text(data)

    async def authorize(self) -> bool:
        """串行化接收/空闲检查与推送、关闭，避免多协程同时发送关闭帧。"""
        async with self._send_lock:
            return await require_chat_subscription(self.websocket, self.account_id, self.token)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        """转发管理器的主动关闭操作，保留现有关闭码及断线恢复行为。"""
        async with self._send_lock:
            if self.websocket.application_state == WebSocketState.CONNECTED:
                await self.websocket.close(code=code, reason=reason)
