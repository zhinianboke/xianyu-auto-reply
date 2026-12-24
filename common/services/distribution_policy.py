"""读取允许分销总开关，供网页接口与闲鱼发货共用。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.shared_row_lock import lock_shared_read
from common.models.system_setting import SystemSetting

DISTRIBUTION_ENABLED_KEY = "distribution.enabled"
DISTRIBUTION_DISABLED_MESSAGE = "允许分销已关闭"


async def is_distribution_enabled(session: AsyncSession, *, lock: bool = False) -> bool:
    """读取允许分销开关；缺失或非 true 值均按关闭处理。"""
    statement = select(SystemSetting.value).where(SystemSetting.key == DISTRIBUTION_ENABLED_KEY)
    if lock:
        statement = lock_shared_read(statement, session)
    return (await session.scalar(statement)) == "true"
