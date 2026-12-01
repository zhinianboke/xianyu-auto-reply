"""
自动发货消息超时检测任务

功能：
1. 扫描 send_status='unknown' 且 created_at 超过 5 分钟的自动发货日志
2. 将这些记录的 send_status 更新为 'timeout'

该任务定期清理因 WebSocket 发送后未收到服务端响应而滞留在 unknown 状态的记录，
避免发送状态长期显示为"未知"，同时不影响正在等待响应的最新记录。
"""
from __future__ import annotations

import asyncio
import time
from datetime import timedelta

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.query_limits import is_select_timeout_error, with_select_timeout
from common.db.session import async_engine, async_session_maker
from common.models.auto_reply_message_log import XYAutoReplyMessageLog
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.time_utils import get_beijing_now


class DeliveryTimeoutTask:
    """自动发货消息超时检测任务"""

    # 超过该时间阈值的 unknown 记录将被标记为 timeout
    TIMEOUT_MINUTES = 5
    # 单批更新上限：避免一次长事务锁住大量日志行，导致实时日志 INSERT 锁等待超时
    BATCH_SIZE = 500
    # 每条只读扫描限制十秒，整轮三十秒内停止发起新扫描，当前批次提交仍等待完成。
    SELECT_TIMEOUT_SECONDS = 10
    SCAN_TIMEOUT_SECONDS = 30

    def __init__(self) -> None:
        """同一调度实例的自动和手动执行共用互斥锁。"""
        self._execution_lock = asyncio.Lock()

    async def execute(self) -> str:
        """
        执行超时检测任务

        Returns:
            执行结果摘要
        """
        if self._execution_lock.locked():
            logger.warning("[发货超时检测] 拒绝重叠执行，上一轮仍在处理或关闭数据库会话")
            raise RuntimeError("发货超时检测任务正在执行，请稍后重试")
        async with self._execution_lock:
            started = time.monotonic()
            progress = {"committed_count": 0, "commit_unconfirmed": False}
            cancellation: asyncio.CancelledError | None = None
            logger.info("[发货超时检测] 开始执行")
            session = async_session_maker()
            try:
                count = await self._mark_unknown_as_timeout(session, progress=progress)
                summary = f"标记 {count} 条 unknown 记录为 timeout"
            except asyncio.CancelledError as exc:
                cancellation = exc
                logger.warning("[发货超时检测] 执行取消，已确认提交 {} 条，提交待确认={}，耗时={:.3f}秒",
                               progress["committed_count"], progress["commit_unconfirmed"], time.monotonic() - started)
                raise
            except Exception as exc:
                message = f"发货超时检测失败，已确认提交 {progress['committed_count']} 条"
                if progress["commit_unconfirmed"]:
                    message += f"，本批提交结果未确认，请核查日志，原因：{exc}"
                else:
                    message += f"，原因：{exc}"
                logger.exception("[发货超时检测] {}，耗时={:.3f}秒", message, time.monotonic() - started)
                progress["failure_message"] = message
                raise RuntimeError(message) from exc
            finally:
                try:
                    await complete_before_cancellation(session.close(), operation="关闭发货超时检测数据库会话")
                except Exception as exc:
                    logger.exception("[发货超时检测] 关闭数据库会话失败，已确认提交 {} 条，提交待确认={}",
                                     progress["committed_count"], progress["commit_unconfirmed"])
                    message = f"发货超时检测会话关闭失败，已确认提交 {progress['committed_count']} 条"
                    if progress.get("failure_message"):
                        message += f"，此前错误：{progress['failure_message']}"
                    if progress["commit_unconfirmed"]:
                        message += "，本批提交结果未确认，请核查日志"
                    if cancellation is not None:
                        raise cancellation from exc
                    raise RuntimeError(message) from exc
            logger.info("[发货超时检测] 执行完成，耗时={:.3f}秒: {}", time.monotonic() - started, summary)
            return summary

    async def _mark_unknown_as_timeout(self, session: AsyncSession, *, progress: dict | None = None) -> int:
        """
        将超时的 unknown 记录更新为 timeout

        Args:
            session: 数据库会话
            progress: 本轮已确认提交数量和提交状态，用于失败及取消日志。

        Returns:
            更新的记录数
        """
        # created_at 全链路按北京时间存储（server_default=func.now()，MySQL 会话时区为 +08:00），
        # 因此阈值也必须用北京时间（naive），否则与 UTC 比较会相差 8 小时导致超时判定严重滞后。
        threshold = get_beijing_now().replace(tzinfo=None) - timedelta(minutes=self.TIMEOUT_MINUTES)

        progress = progress if progress is not None else {"committed_count": 0, "commit_unconfirmed": False}
        deadline = time.monotonic() + self.SCAN_TIMEOUT_SECONDS
        last_id: int | None = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("发货超时检测已达到本轮扫描时限")
            query_timeout = min(self.SELECT_TIMEOUT_SECONDS, remaining)
            id_stmt = (
                select(XYAutoReplyMessageLog.id)
                .where(
                    XYAutoReplyMessageLog.send_status == "unknown",
                    XYAutoReplyMessageLog.reply_strategy == "auto_delivery",
                    XYAutoReplyMessageLog.created_at < threshold,
                )
                .order_by(XYAutoReplyMessageLog.id)
                .limit(self.BATCH_SIZE)
            )
            if last_id is not None:
                id_stmt = id_stmt.where(XYAutoReplyMessageLog.id > last_id)
            id_stmt = with_select_timeout(id_stmt, query_timeout)
            compiled = id_stmt.compile(dialect=async_engine.dialect, compile_kwargs={"render_postcompile": True})
            logger.info("[发货超时检测] 扫描开始，已确认提交 {} 条，读取时限={:.3f}秒，SQL={}，参数={}",
                        progress["committed_count"], query_timeout, str(compiled), compiled.params)
            try:
                async with asyncio.timeout(query_timeout):
                    log_ids = list((await session.execute(id_stmt)).scalars().all())
            except TimeoutError as exc:
                logger.opt(exception=exc).error("[发货超时检测] 扫描超时，已确认提交 {} 条，SQL={}，参数={}",
                                               progress["committed_count"], str(compiled), compiled.params)
                raise TimeoutError("发货超时检测读取待处理记录超时") from exc
            except Exception as exc:
                if is_select_timeout_error(exc):
                    logger.opt(exception=exc).error("[发货超时检测] MySQL 终止超时扫描，已确认提交 {} 条，SQL={}，参数={}",
                                                   progress["committed_count"], str(compiled), compiled.params)
                    raise TimeoutError("发货超时检测读取待处理记录超时") from exc
                raise
            if not log_ids:
                break

            update_stmt = (
                update(XYAutoReplyMessageLog)
                .where(
                    XYAutoReplyMessageLog.id.in_(log_ids),
                    XYAutoReplyMessageLog.send_status == "unknown",
                    XYAutoReplyMessageLog.reply_strategy == "auto_delivery",
                    XYAutoReplyMessageLog.created_at < threshold,
                )
                .values(send_status="timeout")
            )
            result = await session.execute(update_stmt)
            updated = max(int(result.rowcount or 0), 0)

            async def commit_batch() -> None:
                """提交本批后再记录确认数量，取消时等待同一提交完成且不重试。"""
                progress["commit_unconfirmed"] = True
                await session.commit()
                progress["committed_count"] += updated
                progress["commit_unconfirmed"] = False

            await complete_before_cancellation(commit_batch(), operation="提交发货超时检测当前批次")
            # 当前批次提交成功后向前扫描，避免从最小 ID 重复检查已处理的历史记录。
            last_id = int(log_ids[-1])

            # 即使本批全部被回执处理，ID 游标仍向前，可继续处理后续批次。
            if len(log_ids) < self.BATCH_SIZE:
                break

        return progress["committed_count"]


# 模块级单例，供调度器引用
delivery_timeout_task_service = DeliveryTimeoutTask()
