"""分销接口统一访问门禁。"""
from __future__ import annotations

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from common.services.distribution_policy import (
    DISTRIBUTION_DISABLED_MESSAGE,
    is_distribution_enabled,
)


async def require_distribution_access(
    session: AsyncSession = Depends(deps.get_db_session),
) -> None:
    """在分销接口处理前检查总开关，不改变各路由原有认证契约。"""
    if not await is_distribution_enabled(session, lock=True):
        raise HTTPException(status_code=403, detail=DISTRIBUTION_DISABLED_MESSAGE)
