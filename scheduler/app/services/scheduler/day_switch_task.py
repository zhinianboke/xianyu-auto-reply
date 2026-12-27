"""
平台日切换任务服务

功能：
1. 每60秒执行一次
2. 平台日变化时重置商品擦亮状态
3. SQLite 模式在同一主库事务内更新商品和平台日
"""
from time import monotonic
from typing import Optional

from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from common.core.config import get_settings
from common.db.coordination import get_state_client
from common.db.redis_client import distributed_lock
from common.db.session import async_session_maker
from common.models.system_setting import SystemSetting
from common.utils.time_utils import get_beijing_now_naive


class DaySwitchTaskService:
    """平台日切换任务服务"""
    
    # 兼容既有 Redis 键及此前 SQLite 状态库中的同名键。
    PLATFORM_DAY_KEY = "platform:day"
    
    def __init__(self):
        self.task_name = "平台日切换"
    
    async def execute(self):
        """执行平台日切换任务"""
        logger.info(f"【{self.task_name}】开始执行")
        start_time = monotonic()
        
        try:
            reset_count = await (
                self._switch_sqlite_day() if get_settings().db_type == "sqlite" else self._switch_redis_day()
            )
            if reset_count is None:
                return
            elapsed = monotonic() - start_time
            logger.info(
                f"【{self.task_name}】日切换完成，"
                f"重置商品数: {reset_count}, "
                f"耗时: {elapsed:.2f}秒"
            )
            
        except Exception:
            logger.exception(f"【{self.task_name}】执行失败")
            raise

    async def _switch_sqlite_day(self) -> int | None:
        """SQLite 单写事务内重置商品和更新日期；首次兼容旧状态标记。"""
        async with async_session_maker.begin() as session:
            # SQLite 没有行锁，先取得写事务，避免两个调度进程读取到同一天的旧值。
            await session.execute(text("BEGIN IMMEDIATE"))
            current_day = get_beijing_now_naive().date().isoformat()
            setting = await session.get(SystemSetting, self.PLATFORM_DAY_KEY)
            previous_day = setting.value if setting is not None else await self._get_platform_day()
            if setting is not None and previous_day == current_day:
                return None
            reset_count = None
            if previous_day is not None and previous_day != current_day:
                reset_count = await self._reset_item_polish_status(session)
            if setting is None:
                session.add(SystemSetting(
                    key=self.PLATFORM_DAY_KEY, value=current_day,
                    description="调度器上次完成商品擦亮状态重置的平台日",
                ))
            else:
                setting.value = current_day
            return reset_count

    async def _switch_redis_day(self) -> int | None:
        """保留 Redis 状态模式：持分布式锁重置后更新已有共享日期键。"""
        async with distributed_lock("platform:day_switch", expire=300, blocking=False) as lock:
            if not lock.is_locked:
                return None
            current_day = get_beijing_now_naive().date().isoformat()
            previous_day = await self._get_platform_day()
            if previous_day == current_day:
                return None
            reset_count = None
            if previous_day is not None:
                async with async_session_maker.begin() as session:
                    reset_count = await self._reset_item_polish_status(session)
            await self._update_platform_day(current_day)
            return reset_count
    
    async def _get_platform_day(self) -> Optional[str]:
        """
        从共享状态存储获取平台日。
        
        Returns:
            平台日字符串（yyyy-MM-dd格式），如果不存在返回None
        """
        client = await get_state_client()
        return await client.get(self.PLATFORM_DAY_KEY)
    
    async def _update_platform_day(self, new_day: str) -> bool:
        """
        更新共享状态存储中的平台日，写入失败由任务报告。
        
        Args:
            new_day: 新的平台日（yyyy-MM-dd格式）
            
        Returns:
            是否更新成功
        """
        client = await get_state_client()
        if not await client.set(self.PLATFORM_DAY_KEY, new_day):
            raise RuntimeError("写入平台日失败")
        return True
    
    async def _reset_item_polish_status(self, session: AsyncSession) -> int:
        """
        重置所有商品的擦亮状态为False
        
        Returns:
            受影响的行数
        """
        result = await session.execute(text("""
            UPDATE xy_catalog_items
            SET is_polished = 0
            WHERE is_polished = 1
        """))
        return result.rowcount


# 创建全局实例
day_switch_task_service = DaySwitchTaskService()
