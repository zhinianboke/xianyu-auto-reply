"""统一读取并验证登录会话，HTTP、刷新、签名文件和聊天长连接复用同一当前读。"""
from __future__ import annotations

import secrets
from typing import Any

from fastapi import HTTPException, status
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.login_session import login_session_claims, require_current_login_session
from app.core.security import decode_token
from common.db.shared_row_lock import lock_exclusive_read, lock_shared_read
from common.db.session_recovery import rollback_session
from common.models.user import User, UserRole, UserStatus
from common.utils.async_cleanup import complete_before_cancellation


def invalid_login_credentials() -> HTTPException:
    """构造统一的认证失败异常，不回传令牌或会话凭据。"""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_active_login_user(user: User) -> User:
    """确认数据库用户当前启用，返回通过检查的用户。"""
    if user.status != UserStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Inactive user")
    return user


def require_admin_login_role(user: User) -> User:
    """确认已启用用户具有管理员角色，返回通过检查的用户。"""
    if user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required")
    return user


async def load_login_session_user(
    session: AsyncSession, payload: dict[str, Any], *, lock: bool = False, shared_lock: bool = False,
) -> User:
    """按可信会话声明读取用户并校验密码和会话版本；按调用方选择行锁。"""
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
        # 刷新和退出按用户行串行；短暂的事务争用不是凭证失效。
        statement = lock_exclusive_read(statement, session, nowait=False)
    elif shared_lock:
        statement = lock_shared_read(statement, session)
    user = (await session.execute(statement)).scalar_one_or_none()
    if user is None:
        raise ValueError("用户不存在，请重新登录")
    require_current_login_session(user, payload)
    return user


async def revoke_login_sessions(session: AsyncSession, token: str) -> None:
    """锁内轮换本人的会话版本并提交，撤销全部旧访问、刷新及文件签名令牌。

    Args:
        session: 请求独占的统一数据库会话。
        token: 访问或刷新令牌；身份只取自验签并通过当前会话校验的声明。
    Returns:
        None；提交失败先回滚再传播异常，不报告退出成功。
    """
    try:
        payload = decode_token(token)
        if payload.get("type", "access") not in ("access", "refresh"):
            raise ValueError("登录令牌类型无效")
    except ValueError:
        raise invalid_login_credentials() from None

    try:
        try:
            current = await load_login_session_user(session, payload, lock=True)
        except ValueError:
            raise invalid_login_credentials() from None
        user_id = current.id
        current.login_session_version = secrets.token_hex(32)
        await session.commit()
    except BaseException:
        await complete_before_cancellation(
            rollback_session(session, operation="退出登录"), operation="退出登录事务恢复",
        )
        raise
    logger.info("退出登录完成：user_id={} operation=撤销登录会话 result=成功", user_id)


class AdminWriteAuthorization:
    """保存入口验证时的身份；在敏感写事务中校验当前管理员并持有用户行共享锁。"""

    def __init__(self, session: AsyncSession, authenticated_user: User) -> None:
        """从后端已认证用户保留会话标记；事务回滚后也不依赖旧 ORM 对象。"""
        self._session = session
        self._user_id = authenticated_user.id
        self._claims = {"sub": str(self._user_id), **login_session_claims(authenticated_user)}

    async def lock_current(self) -> int:
        """返回事务内确认的管理员 ID；拒绝已失效会话、停用和降权，锁持续至事务结束。"""
        try:
            current = await load_login_session_user(self._session, self._claims, shared_lock=True)
        except ValueError:
            raise invalid_login_credentials() from None
        return require_admin_login_role(require_active_login_user(current)).id
