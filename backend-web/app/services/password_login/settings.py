"""系统级账密登录方式。"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models.system_setting import SystemSetting


async def use_protocol_login(db: AsyncSession) -> bool:
    value = await db.scalar(
        select(SystemSetting.value).where(SystemSetting.key == "password_login.mode")
    )
    return (value or "").strip().lower() == "protocol"
