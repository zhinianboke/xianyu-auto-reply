"""公开服务状态与重启接口共用的管理员分销秘钥鉴权。"""
from __future__ import annotations

from app.services.external_account_service import (
    ExternalAccountAccessError,
    ExternalAccountService,
)
from common.db.retry import with_db_retry
from common.db.session import async_session_maker
from common.models.user import UserStatus
from common.utils.auth_scope import is_admin_user


@with_db_retry(max_retries=1, initial_delay=0.2)
async def get_public_service_admin_id(secret_key: str, action: str) -> int:
    """校验当前管理员分销秘钥，数据库连接失败时使用全新会话有限重试。

    Args:
        secret_key: 已经公共字段校验、去除首尾空格的分销秘钥。
        action: 当前操作的中文名称，用于权限拒绝提示。
    Returns:
        秘钥所属的启用中管理员用户 ID。
    Raises:
        ExternalAccountAccessError: 秘钥无效、用户不可用或角色不是管理员。
    """
    async with async_session_maker() as session:
        user = await ExternalAccountService(session).get_user_by_secret(secret_key)
        # MySQL 可能忽略大小写；按原值再次确认，且不缓存秘钥与角色。
        if user is None or user.secret_key != secret_key or user.status == UserStatus.DELETED:
            raise ExternalAccountAccessError(40001, "秘钥不存在或已失效")
        if user.status != UserStatus.ACTIVE:
            raise ExternalAccountAccessError(40301, "秘钥对应的用户已停用")
        if not is_admin_user(user):
            raise ExternalAccountAccessError(40301, f"仅管理员秘钥可{action}")
        return user.id
