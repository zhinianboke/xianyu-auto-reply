"""读取仅用于 Backend-Web 分销提货链接的系统开关。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.pickup_resource_lock import lock_pickup_read
from common.models.system_setting import SystemSetting
from common.services.distribution_policy import is_distribution_enabled


AGENT_PICKUP_ENABLED_KEY = "distribution.pickup_link_enabled"
AGENT_PICKUP_DISABLED_MESSAGE = "代理提货链接已关闭"


async def is_agent_pickup_enabled(session: AsyncSession, *, lock: bool = False) -> bool:
    """读取当前开关，缺失或非法值按关闭处理。

    实际取卡前共享锁读最新已提交值，锁冲突立即退出，提货事务结束时释放锁。
    """
    stmt = select(SystemSetting.value).where(SystemSetting.key == AGENT_PICKUP_ENABLED_KEY)
    if lock:
        stmt = lock_pickup_read(stmt, session)
    return await session.scalar(stmt) == "true"


async def is_agent_pickup_available(session: AsyncSession, *, lock: bool = False) -> bool:
    """同时核对分销总开关和代理提货链接开关。"""
    if not await is_distribution_enabled(session, lock=lock):
        return False
    return await is_agent_pickup_enabled(session, lock=lock)
