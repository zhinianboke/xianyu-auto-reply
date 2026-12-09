"""密码修改统一事务：当前行锁下验证旧密码并更换哈希，旧登录标记随提交失效。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_password_hash
from common.models.user import User
from common.services.user_auth_service import UserAuthService


async def replace_user_password(
    session: AsyncSession, user_id: int, new_password: str, *, current_password: str | None = None,
) -> None:
    """替换真实用户密码；可验证当前密码，失败回滚，成功一次提交，不影响其他用户。"""
    if len(new_password) < 6:
        raise ValueError("新密码长度不能少于6位")
    try:
        user = (await session.execute(select(User).where(User.id == user_id)
            .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
        if user is None:
            raise ValueError("用户不存在")
        if current_password is not None and not UserAuthService(session)._verify_user_password(user, current_password):
            raise ValueError("当前密码不正确")
        user.password_hash = get_password_hash(new_password)
        await session.commit()
    except BaseException:
        await session.rollback()
        raise
