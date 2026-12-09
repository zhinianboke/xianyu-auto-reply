"""统一读取并验证登录会话，HTTP、刷新、签名文件和聊天长连接复用同一当前读。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.login_session import require_current_login_session
from common.models.user import User


async def load_login_session_user(
    session: AsyncSession, payload: dict[str, Any], *, lock: bool = False,
) -> User:
    """按签名声明读取真实用户并校验密码标记；刷新时加行锁，失败抛 ValueError。"""
    try:
        if not isinstance(payload.get("sub"), str):
            raise TypeError("用户标识格式错误")
        user_id = int(payload.get("sub", ""))
    except (ValueError, TypeError) as exc:
        raise ValueError("登录令牌无效，请重新登录") from exc
    if user_id <= 0:
        raise ValueError("登录令牌无效，请重新登录")
    statement = select(User).where(User.id == user_id).execution_options(populate_existing=True)
    if lock:
        statement = statement.with_for_update()
    user = (await session.execute(statement)).scalar_one_or_none()
    if user is None:
        raise ValueError("用户不存在，请重新登录")
    require_current_login_session(user, payload)
    return user
