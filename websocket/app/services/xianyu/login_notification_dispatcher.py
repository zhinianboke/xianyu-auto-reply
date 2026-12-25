"""把浏览器线程的登录通知交回 WebSocket 主循环并管理附件寿命。"""
from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Lock

from loguru import logger

_MAX_LOGIN_NOTIFICATIONS = 64
_FACE_URL_PREFIX = "/static/uploads/face/"
_state_lock = Lock()


@dataclass(eq=False)
class _LoginNotification:
    """一次已接收的通知及仅供该次发送使用的可选截图副本。"""

    account_id: str
    loop: asyncio.AbstractEventLoop
    create_send: Callable[[str | None], Awaitable[object]]
    screenshot: TemporaryDirectory | None = None
    attachment: str | None = None
    scheduled: bool = False
    task: asyncio.Task[None] | None = None


_pending: set[_LoginNotification] = set()
# 记录停止接收的事件循环，而不是跨生命周期永久禁用该模块。
_closed_loop: asyncio.AbstractEventLoop | None = None


def _snapshot_screenshot(notification: _LoginNotification, screenshot_url: str) -> None:
    """按截图生成器使用的目录规则复制当前截图，以免被后续登录替换。"""
    name = screenshot_url.removeprefix(_FACE_URL_PREFIX)
    if (
        not screenshot_url.startswith(_FACE_URL_PREFIX)
        or not name.startswith("face_verify_")
        or not name.endswith(".jpg")
        or any(separator in name for separator in ("/", "\\", ":"))
    ):
        raise ValueError("人脸验证截图路径格式无效")
    static = os.environ.get("STATIC_DIR") or Path(__file__).resolve().parents[4] / "backend-web" / "static"
    root = (Path(static) / "uploads" / "face").resolve()
    source = root / name
    if source.resolve(strict=True) != source or not source.is_file():
        raise ValueError("人脸验证截图不是有效文件")
    notification.screenshot = TemporaryDirectory(prefix="xianyu_login_notice_")
    target = Path(notification.screenshot.name) / name
    copyfile(source, target)
    notification.attachment = str(target)


def _finish_notification(notification: _LoginNotification) -> None:
    """释放通知名额及临时副本；可安全处理关闭期的重复清理。"""
    with _state_lock:
        if notification not in _pending:
            return
        _pending.remove(notification)
    if notification.screenshot is not None:
        try:
            notification.screenshot.cleanup()
        except OSError:
            logger.exception("【{}】清理登录通知附件副本失败", notification.account_id)


async def _send_notification(notification: _LoginNotification) -> None:
    """发送登录通知；发送器负责记录各渠道的真实结果。"""
    await notification.create_send(notification.attachment)


def _task_finished(notification: _LoginNotification, task: asyncio.Task[None]) -> None:
    """消费任务异常并在发送完成、失败或取消后清理附件。"""
    try:
        if task.cancelled():
            logger.warning("【{}】登录通知任务已中断，发送结果未确认", notification.account_id)
        elif (error := task.exception()) is not None:
            logger.opt(exception=error).error("【{}】登录通知任务执行失败", notification.account_id)
    finally:
        _finish_notification(notification)


def _start_notification(notification: _LoginNotification) -> None:
    """在 WebSocket 循环接手任务，关闭时不再发起新的发送。"""
    if _closed_loop is notification.loop:
        _finish_notification(notification)
        return
    coro = _send_notification(notification)
    try:
        task = notification.loop.create_task(coro)
    except Exception:
        coro.close()
        logger.exception("【{}】无法启动登录通知任务", notification.account_id)
        _finish_notification(notification)
        return
    notification.task = task
    task.add_done_callback(lambda done: _task_finished(notification, done))


def submit_login_notification(
    loop: asyncio.AbstractEventLoop,
    account_id: str,
    screenshot_url: str | None,
    create_send: Callable[[str | None], Awaitable[object]],
) -> bool:
    """从浏览器线程提交发送；返回是否已提交，不表示渠道确认送达。"""
    notification = _LoginNotification(account_id, loop, create_send)
    with _state_lock:
        if _closed_loop is loop or len(_pending) >= _MAX_LOGIN_NOTIFICATIONS:
            logger.error("【{}】登录通知任务未接收：服务正在关闭或发送已达并发上限", account_id)
            return False
        _pending.add(notification)
    if screenshot_url:
        try:
            _snapshot_screenshot(notification, screenshot_url)
        except (OSError, ValueError):
            logger.exception("【{}】保留人脸验证截图失败，将继续发送不带附件的通知", account_id)
    try:
        with _state_lock:
            closing = _closed_loop is loop
            if not closing:
                loop.call_soon_threadsafe(_start_notification, notification)
                notification.scheduled = True
    except RuntimeError:
        logger.exception("【{}】提交登录通知失败，事件循环不可用", account_id)
        _finish_notification(notification)
        return False
    if closing:
        logger.warning("【{}】服务正在关闭，登录通知未发送", account_id)
        _finish_notification(notification)
        return False
    logger.info("【{}】登录通知已提交，等待渠道确认结果", account_id)
    return True


async def close_login_notification_dispatcher() -> None:
    """停止接收通知并清理已启动任务；线程提交中的任务在交接时清理。"""
    global _closed_loop
    loop = asyncio.get_running_loop()
    with _state_lock:
        _closed_loop = loop
        notifications = [notification for notification in _pending if notification.loop is loop]
        tasks = [notification.task for notification in notifications if notification.task is not None]
        queued = [notification for notification in notifications if notification.scheduled and notification.task is None]
    for notification in queued:
        logger.warning("【{}】服务正在关闭，登录通知未发送", notification.account_id)
        _finish_notification(notification)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
