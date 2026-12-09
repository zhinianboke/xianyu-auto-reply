"""主系统认证适配：共用账号认证与锁定逻辑，使用主系统配置签发令牌。"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.core.config import get_settings
from app.core.login_session import login_session_claims
from common.models.system_setting import SystemSetting
from common.models.user import User, UserStatus
from common.services.system_setting_validation import (
    RECHARGE_REGISTRATION_ENABLED_KEY,
    parse_boolean_setting,
)
from common.services.user_auth_service import UserAuthService


async def get_self_unblock_message(session: AsyncSession, user: User) -> str | None:
    """仅为充值待启用且当前开关开启的用户展示自助解封提示。"""
    if user.status != UserStatus.INACTIVE or not user.recharge_activation_pending:
        return None
    value = await session.scalar(
        select(SystemSetting.value).where(SystemSetting.key == RECHARGE_REGISTRATION_ENABLED_KEY)
    )
    if parse_boolean_setting(value):
        return "用户是禁用状态，请前往首页「自助解封」菜单进行解封"
    return None


class AuthService(UserAuthService):
    """复用公共用户认证逻辑，并保留当前服务的令牌签发行为。"""

    def __init__(self, session: AsyncSession):
        """参数为请求会话；初始化公共认证服务和本服务的令牌配置。"""
        super().__init__(session)
        self.settings = get_settings()

    async def _disabled_login_message(self, user: User) -> str:
        """返回主系统禁用提示；可自助解封时覆盖原登录文案。"""
        message = await get_self_unblock_message(self.session, user)
        return message or await super()._disabled_login_message(user)

    def create_access_token(self, user: User) -> str:
        """根据用户身份签发访问令牌；使用主系统配置，返回令牌文本。"""
        payload = {
            "sub": str(user.id),
            "username": user.username,
            "role": user.role.value,
            **login_session_claims(user),
        }
        return security.create_access_token(
            payload,
            expires_delta=timedelta(minutes=self.settings.access_token_expire_minutes),
        )

    def create_refresh_token(self, user: User) -> str:
        """根据用户身份签发刷新令牌；使用主系统配置，返回令牌文本。"""
        payload = {
            "sub": str(user.id),
            "username": user.username,
            "role": user.role.value,
            **login_session_claims(user),
        }
        return security.create_refresh_token(
            payload,
            expires_delta=timedelta(minutes=self.settings.refresh_token_expire_minutes),
        )
