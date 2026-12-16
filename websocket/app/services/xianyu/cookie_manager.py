"""
Cookie任务管理器

负责多账号任务调度、启停控制
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple
from weakref import WeakKeyDictionary, WeakValueDictionary

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.session import async_session_maker
from common.models import User, XYAccount
from common.models.account_relogin import XYAccountRelogin
from common.models.token_cache import TokenCache
from common.utils.time_utils import get_beijing_now_naive
from common.utils.xianyu_utils import extract_account_user_id_from_cookie

from .cookie_manager_lifecycle import CookieManagerLifecycle
from .utils import safe_str
from .xianyu_async import XianyuAsync


class CookieManager(CookieManagerLifecycle):
    """Cookie任务管理器
    
    负责：
    - 多账号任务调度
    - 账号启停控制
    - 任务状态监控
    - 账号关键词管理
    - 自动确认发货设置
    """
    
    _instance: Optional["CookieManager"] = None
    
    def __init__(self, loop: Optional[asyncio.AbstractEventLoop] = None):
        """初始化Cookie管理器
        
        Args:
            loop: 事件循环（可选，不传则在需要时获取）
        """
        self.loop = loop
        
        # 账号Cookie存储 {cookie_id: cookie_value}
        self.cookies: Dict[str, str] = {}
        
        # 账号状态 {cookie_id: enabled}
        self.cookie_status: Dict[str, bool] = {}
        
        # 账号关键词 {cookie_id: [(keyword, reply), ...]}
        self.keywords: Dict[str, List[Tuple[str, str]]] = {}
        
        # 自动确认发货设置 {cookie_id: auto_confirm}
        self.auto_confirm_settings: Dict[str, bool] = {}

        # 账号所属用户ID {cookie_id: owner_id}
        self.user_ids: Dict[str, Optional[int]] = {}
        
        # 运行中的任务 {cookie_id: asyncio.Task}
        self.tasks: Dict[str, asyncio.Task] = {}
        self._relogin_connections: WeakKeyDictionary[asyncio.Task, str] = WeakKeyDictionary()
        
        # XianyuLive实例 {cookie_id: XianyuLive}
        self.instances: Dict[str, Any] = {}
        
        # 每个cookie_id的任务锁，防止重复创建
        self._task_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        
        # 管理器锁
        self._lock = asyncio.Lock()

        # 后台启动调度进度（已处理数量不代表实际 WebSocket 连接成功数量）。
        self.startup_total = 0
        self.startup_processed = 0
        self._loading_account_changes: Optional[set[str]] = None
        
        logger.info("CookieManager初始化完成")
    
    @classmethod
    def get_instance(cls, loop: Optional[asyncio.AbstractEventLoop] = None) -> "CookieManager":
        """获取单例实例"""
        if cls._instance is None:
            cls._instance = CookieManager(loop)
        elif loop and cls._instance.loop is None:
            cls._instance.loop = loop
        return cls._instance
    
    def set_loop(self, loop: asyncio.AbstractEventLoop):
        """设置事件循环"""
        self.loop = loop
    
    def _get_loop(self) -> asyncio.AbstractEventLoop:
        """获取事件循环"""
        if self.loop:
            return self.loop
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            # 在新线程中无法获取事件循环时，直接抛出异常
            # 调用方应确保 self.loop 已设置
            raise RuntimeError("事件循环未设置，请确保 CookieManager.loop 已初始化")

    async def _get_task_lock(self, cookie_id: str) -> asyncio.Lock:
        """获取指定cookie_id的任务锁"""
        return self._task_locks.setdefault(cookie_id, asyncio.Lock())

    def _mark_account_change(self, cookie_id: str):
        """记录配置加载期间的账号操作，避免数据库快照覆盖最新内存状态。"""
        if self._loading_account_changes is not None:
            self._loading_account_changes.add(cookie_id)

    async def _check_user_expired_and_disable(
        self, cookie_id: str, user_id: Optional[int]
    ) -> bool:
        """检查账号所属用户是否已到期，已到期则禁用账号

        在为账号建立 WebSocket 连接前调用：
        - 查询 User.expire_at，若存在且早于当前北京时间则视为已到期；
        - 已到期时将该 XYAccount.status 置为 disabled、写入 disable_reason，
          同步内存 cookie_status，使后续不再建立连接。

        Args:
            cookie_id: 账号ID（XYAccount.account_id）
            user_id: 账号所属用户ID，为 None 时不做到期判断

        Returns:
            True 表示用户已到期（连接应被跳过）；False 表示未到期或无需判断
        """
        # 无所属用户（历史数据）则不做到期限制，按原逻辑连接
        if user_id is None:
            return False

        try:
            async with async_session_maker() as session:
                expire_at = (
                    await session.execute(
                        select(User.expire_at).where(User.id == user_id)
                    )
                ).scalar_one_or_none()

                # 到期日为空表示永不过期；未到期则放行
                now = get_beijing_now_naive()
                if not expire_at or expire_at > now:
                    return False

                # 已到期：禁用账号并写入禁用原因
                reason = f"账号所属用户已于 {expire_at:%Y-%m-%d %H:%M:%S} 到期，已自动禁用，请续期后重新启用"
                await session.execute(
                    update(XYAccount)
                    .where(XYAccount.account_id == cookie_id)
                    .values(status="disabled", disable_reason=reason)
                )
                await session.commit()

            # 同步内存状态，避免后续调度再次尝试连接
            self.cookie_status[cookie_id] = False
            logger.warning(
                f"【{cookie_id}】所属用户(ID:{user_id})已于 {expire_at} 到期，跳过 WebSocket 连接并自动禁用账号"
            )
            return True
        except Exception as e:
            # 到期检查失败不应阻断正常账号连接，记录后按未到期处理
            logger.error(f"【{cookie_id}】用户到期检查失败: {safe_str(e)}")
            return False

    async def _run_xianyu(
        self,
        cookie_id: str,
        cookie_value: str,
        user_id: Optional[int] = None,
    ):
        """在事件循环中启动 XianyuAsync.main

        Args:
            cookie_id: 账号ID
            cookie_value: Cookie值
            user_id: 用户ID
        """
        logger.info(f"【{cookie_id}】_run_xianyu方法开始执行...")

        try:
            # 建立连接前先判断账号所属用户是否已到期：
            # 已到期则不连接 WebSocket，并自动禁用账号（写入禁用原因）
            if await self._check_user_expired_and_disable(cookie_id, user_id):
                return

            logger.info(f"【{cookie_id}】正在创建XianyuAsync实例...")
            xianyu = XianyuAsync(
                cookies_str=cookie_value,
                cookie_id=cookie_id,
                user_id=user_id
            )
            
            # 保存实例引用
            self.instances[cookie_id] = xianyu
            
            logger.info(f"【{cookie_id}】正在启动XianyuAsync主程序...")
            await xianyu.main()
            
        except asyncio.CancelledError:
            logger.info(f"【{cookie_id}】XianyuAsync 任务已取消")
            raise
        except Exception as e:
            logger.error(f"【{cookie_id}】XianyuAsync 任务异常: {safe_str(e)}")
            raise
        finally:
            logger.info(f"【{cookie_id}】_run_xianyu方法执行结束")
            # 清理实例
            self.instances.pop(cookie_id, None)

    async def _add_cookie_async(
        self,
        cookie_id: str,
        cookie_value: str,
        user_id: Optional[int] = None,
        *,
        restart_existing: bool = True,
        expected_task: asyncio.Task | None = None,
    ):
        """添加账号任务；restart_existing=False 时跳过已运行或已禁用账号。"""
        lock = await self._get_task_lock(cookie_id)
        
        async with lock:
            if expected_task is not None and self.tasks.get(cookie_id) is not expected_task:
                return
            if restart_existing:
                self._mark_account_change(cookie_id)
            if not restart_existing and not self.cookie_status.get(cookie_id, False):
                return
            # 检查是否已存在任务
            if cookie_id in self.tasks:
                existing_task = self.tasks[cookie_id]
                if not existing_task.done():
                    if not restart_existing:
                        return
                    logger.warning(f"【{cookie_id}】任务已存在且正在运行，先停止旧任务...")
                    existing_task.cancel()
                    try:
                        await existing_task
                    except asyncio.CancelledError:
                        pass
                    except Exception as e:
                        logger.error(f"等待旧任务停止时出错: {cookie_id}, {safe_str(e)}")
                    self.tasks.pop(cookie_id, None)
                    logger.info(f"【{cookie_id}】旧任务已停止")
                else:
                    self.tasks.pop(cookie_id, None)
                    logger.info(f"【{cookie_id}】旧任务已完成，已移除")
            
            self._start_cookie_task(cookie_id, cookie_value, user_id)

    def _start_cookie_task(self, cookie_id: str, cookie_value: str, user_id: int | None) -> asyncio.Task:
        self.cookies[cookie_id] = cookie_value
        if user_id is not None:
            self.user_ids[cookie_id] = user_id
        else:
            self.user_ids.setdefault(cookie_id, None)

        task = self._get_loop().create_task(self._run_xianyu(cookie_id, cookie_value, user_id))
        self.tasks[cookie_id] = task
        logger.info(f"已启动账号任务: {cookie_id} (用户ID: {user_id})")
        return task

    @staticmethod
    async def _read_relogin_cookie(
        db: AsyncSession, cookie_id: str, user_id: int, session_id: str, *, lock: bool = False,
    ) -> tuple[str, str] | None:
        query = (
            select(XYAccount.account_id, XYAccount.cookie, XYAccount.unb, XYAccountRelogin.session_id)
            .join(XYAccountRelogin, XYAccountRelogin.account_pk == XYAccount.id)
            .where(
                XYAccount.account_id == cookie_id,
                XYAccount.owner_id == user_id,
                XYAccount.status == "active",
                XYAccountRelogin.session_id == session_id,
                XYAccountRelogin.status == "reconnecting",
                XYAccountRelogin.lease_until > get_beijing_now_naive(),
            )
        )
        account = (await db.execute(query.with_for_update() if lock else query)).one_or_none()
        if account is None or account.account_id != cookie_id or account.session_id != session_id:
            return None
        unb = extract_account_user_id_from_cookie(account.cookie)
        if not unb or (account.unb and account.unb != unb):
            return None
        return account.cookie, unb

    async def reconnect_after_relogin(self, cookie_id: str, user_id: int, session_id: str) -> bool:
        """使用已提交的重登 Cookie 接替旧连接，重复请求复用已启动的任务。"""
        lock = await self._get_task_lock(cookie_id)
        async with lock:
            if not self.get_cookie_status(cookie_id):
                return False
            async with async_session_maker() as db:
                if await self._read_relogin_cookie(db, cookie_id, user_id, session_id) is None:
                    return False

            task = self.tasks.get(cookie_id)
            if task is not None and not task.done() and self._relogin_connections.get(task) == session_id:
                return True
            self._mark_account_change(cookie_id)
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                self.tasks.pop(cookie_id, None)

            # 旧连接退出前仍可能写回 Token，退出后再次清理才不会将其交给新连接。
            async with async_session_maker.begin() as db:
                current = await self._read_relogin_cookie(db, cookie_id, user_id, session_id, lock=True)
                if current is None or not self.get_cookie_status(cookie_id):
                    return False
                cookie_value, unb = current
                now = get_beijing_now_naive()
                await db.execute(update(TokenCache).where(TokenCache.user_id == unb).values(
                    token="", device_id="", expire_at=now, renew_expire_at=now, updated_at=now,
                ))

            if not self.get_cookie_status(cookie_id):
                return False
            self.cookie_status.setdefault(cookie_id, True)
            self.keywords.setdefault(cookie_id, [])
            self.auto_confirm_settings.setdefault(cookie_id, True)
            task = self._start_cookie_task(cookie_id, cookie_value, user_id)
            self._relogin_connections[task] = session_id
            return True

    async def _remove_cookie_async(self, cookie_id: str):
        """异步移除Cookie"""
        self._mark_account_change(cookie_id)
        lock = await self._get_task_lock(cookie_id)
        
        async with lock:
            task = self.tasks.pop(cookie_id, None)
            if task:
                # 任务可能此前已自行结束（例如启动时Cookie为空抛出异常）：
                # 此时不再视为清理错误，避免误导性的 ERROR 噪音日志
                if task.done():
                    prev_exc = None
                    try:
                        prev_exc = task.exception()
                    except asyncio.CancelledError:
                        prev_exc = None
                    if prev_exc is not None:
                        logger.info(
                            f"【{cookie_id}】任务此前已结束(原因: {safe_str(prev_exc)})，直接清理"
                        )
                else:
                    task.cancel()
                    try:
                        await asyncio.wait_for(task, timeout=10.0)
                    except asyncio.TimeoutError:
                        logger.warning(f"【{cookie_id}】等待任务停止超时（10秒），强制继续")
                    except asyncio.CancelledError:
                        pass
                    except Exception as e:
                        logger.error(f"等待任务清理时出错: {cookie_id}, {safe_str(e)}")
            
            # 清理内存
            self.cookies.pop(cookie_id, None)
            self.keywords.pop(cookie_id, None)
            self.cookie_status.pop(cookie_id, None)
            self.auto_confirm_settings.pop(cookie_id, None)
            self.user_ids.pop(cookie_id, None)
            self.instances.pop(cookie_id, None)
            
            logger.info(f"已移除账号: {cookie_id}")

    async def _stop_task_async(self, cookie_id: str):
        """异步停止任务"""
        try:
            task = self.tasks.get(cookie_id)
            if task and not task.done():
                task.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=3.0)
                except asyncio.TimeoutError:
                    logger.warning(f"等待任务取消超时: {cookie_id}")
                except asyncio.CancelledError:
                    pass
                except Exception as e:
                    logger.exception(f"等待任务清理时出错: {cookie_id}, {safe_str(e)}")
                logger.info(f"已取消Cookie任务: {cookie_id}")
            
            self.tasks.pop(cookie_id, None)
            self.instances.pop(cookie_id, None)
            logger.info(f"成功停止Cookie任务: {cookie_id}")
        except Exception as e:
            logger.error(f"停止Cookie任务失败: {cookie_id}, {safe_str(e)}")

    def _run_in_loop(self, coro):
        """在事件循环中运行协程"""
        loop = self._get_loop()
        
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            # 当前线程没有事件循环，使用run_coroutine_threadsafe
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            return future.result(timeout=30)
        
        if current_loop == loop:
            # 同一事件循环中，直接创建任务
            return loop.create_task(coro)
        else:
            # 不同事件循环，使用run_coroutine_threadsafe
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            return future.result(timeout=30)

    # ==================== 对外线程安全接口 ====================
    
    def add_cookie(
        self,
        cookie_id: str,
        cookie_value: str,
        *,
        kw_list: Optional[List[Tuple[str, str]]] = None,
        user_id: Optional[int] = None,
    ):
        """线程安全新增Cookie并启动任务"""
        self._mark_account_change(cookie_id)
        if kw_list is not None:
            self.keywords[cookie_id] = kw_list
        else:
            self.keywords.setdefault(cookie_id, [])
        
        self.cookie_status[cookie_id] = True
        self.auto_confirm_settings.setdefault(cookie_id, True)
        
        return self._run_in_loop(self._add_cookie_async(cookie_id, cookie_value, user_id))

    def remove_cookie(self, cookie_id: str):
        """线程安全移除Cookie"""
        self._mark_account_change(cookie_id)
        return self._run_in_loop(self._remove_cookie_async(cookie_id))

    def update_cookie(self, cookie_id: str, cookie_value: str, user_id: Optional[int] = None):
        """更新Cookie并重启任务
        
        Args:
            cookie_id: Cookie ID
            cookie_value: 新的Cookie值
            user_id: 用户ID（可选）
        """
        self._mark_account_change(cookie_id)
        # 更新内存中的Cookie值
        self.cookies[cookie_id] = cookie_value
        
        # 先停止旧任务，再启动新任务
        async def _update_and_restart():
            await self._stop_task_async(cookie_id)
            await self._add_cookie_async(cookie_id, cookie_value, user_id)
        
        return self._run_in_loop(_update_and_restart())

    def update_cookie_status(self, cookie_id: str, enabled: bool):
        """更新Cookie的启用/禁用状态"""
        if cookie_id not in self.cookies:
            raise ValueError(f"Cookie ID {cookie_id} 不存在")
        self._mark_account_change(cookie_id)
        
        old_status = self.cookie_status.get(cookie_id, True)
        self.cookie_status[cookie_id] = enabled
        logger.info(f"更新Cookie状态: {cookie_id} -> {'启用' if enabled else '禁用'}")

    def list_cookies(self) -> List[str]:
        """获取所有Cookie ID列表"""
        return list(self.cookies.keys())

    def get_cookie_status(self, cookie_id: str) -> bool:
        """获取Cookie的启用状态"""
        return self.cookie_status.get(cookie_id, True)

    def get_task_status(self, cookie_id: str) -> Dict[str, Any]:
        """获取任务状态"""
        if cookie_id not in self.tasks:
            return {"status": "not_started", "running": False, "is_connected": False}
        
        task = self.tasks[cookie_id]
        instance = self.instances.get(cookie_id)
        
        connection_state = "unknown"
        is_connected = False
        
        if instance:
            # 优先从 connection_manager 获取连接状态
            if hasattr(instance, 'connection_manager') and instance.connection_manager:
                connection_state = instance.connection_manager.connection_state.value
                is_connected = connection_state == "connected"
            # 兼容旧的 connection_state 属性
            elif hasattr(instance, 'connection_state'):
                connection_state = instance.connection_state.value
                is_connected = connection_state == "connected"
        
        status = {
            "status": "running" if not task.done() else "stopped",
            "running": not task.done(),
            "connection_state": connection_state,
            "is_connected": is_connected,
        }
        if not task.done():
            relogin_session_id = self._relogin_connections.get(task)
            if relogin_session_id is not None:
                status["relogin_session_id"] = relogin_session_id
        return status

    def get_connection_stats(self) -> dict:
        """统计真实 WebSocket 连接状态

        遍历所有运行中的账号实例，按 connection_manager 的连接状态分类计数。
        其中 connected 表示真正建立了 WebSocket 连接的账号数量。

        Returns:
            包含总实例数、各状态计数、已连接账号ID列表的字典
        """
        by_state: dict = {}
        connected_ids = []
        total = 0
        for cookie_id, instance in list(self.instances.items()):
            total += 1
            conn_mgr = getattr(instance, 'connection_manager', None)
            if conn_mgr and getattr(conn_mgr, 'connection_state', None):
                state = conn_mgr.connection_state.value
            else:
                state = "unknown"
            by_state[state] = by_state.get(state, 0) + 1
            if state == "connected":
                connected_ids.append(cookie_id)

        return {
            "total_instances": total,           # 运行中的账号实例总数
            "connected": by_state.get("connected", 0),  # 真实 WebSocket 已连接数
            "by_state": by_state,               # 各连接状态明细
            "connected_account_ids": connected_ids,
        }


# 全局管理器实例
_manager: Optional[CookieManager] = None


def get_manager(loop: Optional[asyncio.AbstractEventLoop] = None) -> CookieManager:
    """获取全局Cookie管理器"""
    global _manager
    if _manager is None:
        _manager = CookieManager.get_instance(loop)
    elif loop and _manager.loop is None:
        _manager.set_loop(loop)
    return _manager
