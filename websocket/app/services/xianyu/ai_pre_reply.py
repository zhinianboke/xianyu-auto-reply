"""发送 AI 生成前的确认消息，管理冷却并记录真实发送回执。"""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from hashlib import sha256
from time import monotonic
from typing import Any, Callable
from uuid import uuid4

from loguru import logger

from common.db.redis_client import DistributedLock
from common.utils.xianyu_message_parser import extract_send_rejection, extract_sent_message_id
from common.utils.xianyu_official_accounts import normalize_goofish_user_id

COOLDOWN_OPERATION_TIMEOUT_SECONDS = 1.0
WEBSOCKET_SEND_TIMEOUT_SECONDS = 2.0
RECEIPT_TIMEOUT_SECONDS = 10.0
ECHO_RETENTION_SECONDS = 60
MAX_TRACKED_CONFIRMATIONS = 1024


class _AiPreReplyCooldown(DistributedLock):
    """保留既有冷却键，以便与仍在运行的 Redis 版进程共享冷却。"""

    LOCK_PREFIX = ""


class AIPreReplyReceipts:
    """短期关联本账号的确认消息回执与卖家侧聊天推送。"""

    def __init__(self) -> None:
        self._receipts: OrderedDict[str, tuple[str, str, float, asyncio.Future[str | None]]] = OrderedDict()

    def track(self, token: str, chat_id: str, text: str) -> asyncio.Future[str | None]:
        """发送前登记确认标识、会话及后续补充的服务端消息 ID。"""
        future = asyncio.get_running_loop().create_future()
        now = monotonic()
        while self._receipts and next(iter(self._receipts.values()))[2] <= now:
            self._receipts.popitem(last=False)
        self._receipts[token] = (chat_id, text, now + ECHO_RETENTION_SECONDS, future)
        if len(self._receipts) > MAX_TRACKED_CONFIRMATIONS:
            self._receipts.popitem(last=False)
        return future

    async def contains_message(self, chat_id: str, text: str, *message_ids: str, token: str = "") -> bool:
        """按确认标识或服务端消息 ID 识别卖家侧推送。"""
        now = monotonic()
        entry = self._receipts.get(token)
        if entry and entry[0] == chat_id and entry[2] > now:
            return True
        ids = {message_id for message_id in message_ids if message_id}
        if not chat_id or not ids:
            return False
        text = text.strip() if isinstance(text, str) else ""
        candidates = {
            future for sent_chat, sent_text, expires_at, future in self._receipts.values()
            if sent_chat == chat_id and expires_at > now and (future.done() or sent_text == text)
        }
        if any(future.done() and future.result() in ids for future in candidates):
            return True
        pending = {future for future in candidates if not future.done()}
        deadline = now + WEBSOCKET_SEND_TIMEOUT_SECONDS + RECEIPT_TIMEOUT_SECONDS
        while pending:
            ready, pending = await asyncio.wait(
                pending, timeout=max(0, deadline - monotonic()), return_when=asyncio.FIRST_COMPLETED,
            )
            if not ready:
                break
            if any(future.result() in ids for future in ready):
                return True
        return False


async def _wait_for_receipt(
    instance,
    send_future: asyncio.Future,
    mid: str | None,
    result: dict[str, str],
    echo_id: asyncio.Future[str | None],
) -> None:
    """消费本次确认消息的回执，并在共享结果中记录确认、拒绝或超时。"""
    message_id = None
    try:
        response = await instance.wait_message_send_response(send_future, mid, RECEIPT_TIMEOUT_SECONDS)
        code, reason = extract_send_rejection(response)
        if reason:
            result.update(status="failed", message=reason)
            result["code"] = code
            logger.warning("【{}】AI 生成前确认消息被拒绝: mid={}, response={}", instance.cookie_id, mid, response)
        else:
            message_id = extract_sent_message_id(response) or None
            transport_code = response.get("code") if isinstance(response, dict) else None
            if transport_code in (200, "200") or message_id:
                result.update(status="success")
            else:
                result.update(status="unknown", message="闲鱼回执未确认发送结果")
                logger.warning("【{}】AI 生成前确认消息回执缺少发送结果: mid={}, response={}", instance.cookie_id, mid, response)
    except TimeoutError:
        result.update(status="timeout", message="等待闲鱼确认消息回执超时")
        logger.warning("【{}】AI 生成前确认消息回执超时: mid={}", instance.cookie_id, mid)
    except asyncio.CancelledError:
        result.update(status="unknown", message="等待闲鱼确认消息回执已取消")
        raise
    except ConnectionError as exc:
        result.update(status="unknown", message=str(exc))
        logger.warning("【{}】等待 AI 生成前确认消息回执时断开: mid={}, error={}", instance.cookie_id, mid, exc)
    except Exception:
        result.update(status="unknown", message="获取闲鱼确认消息回执失败")
        logger.exception("【{}】获取 AI 生成前确认消息回执失败: mid={}", instance.cookie_id, mid)
    finally:
        echo_id.set_result(message_id)


async def send_ai_pre_reply(
    receipts: AIPreReplyReceipts,
    instance,
    websocket,
    chat_id: str,
    buyer_id: str,
    item_id: str,
    reply_trace: dict[str, Any] | None,
    settings: dict[str, Any],
    is_paused: Callable[[], bool],
) -> None:
    """按账号、买家和商品取得冷却占位，发送确认并让回执与模型调用并行。"""
    buyer_id = normalize_goofish_user_id(buyer_id)
    if not chat_id or buyer_id.lower() in ("", "unknown", "0", "-1") or is_paused():
        return

    scope = json.dumps([str(instance.cookie_id), buyer_id, str(item_id or "").strip()], ensure_ascii=False)
    key = f"ai_pre_reply:cooldown:{sha256(scope.encode('utf-8')).hexdigest()}"
    try:
        async with asyncio.timeout(COOLDOWN_OPERATION_TIMEOUT_SECONDS):
            cooldown = _AiPreReplyCooldown(
                key, expire=settings["ai_pre_reply_cooldown_minutes"] * 60,
            )
            claimed = await cooldown.acquire(blocking=False)
    except Exception:
        logger.exception("【{}】获取 AI 生成前确认消息冷却失败: chat_id={}", instance.cookie_id, chat_id)
        if reply_trace is not None:
            reply_trace.setdefault("context_snapshot", {})["ai_pre_reply"] = {
                "status": "unknown", "message": "冷却服务不可用，已跳过确认消息",
            }
        return

    if not claimed:
        return
    if is_paused():
        try:
            async with asyncio.timeout(COOLDOWN_OPERATION_TIMEOUT_SECONDS):
                await cooldown.release()
        except Exception:
            logger.exception("【{}】释放未发送的 AI 前置确认冷却失败: chat_id={}", instance.cookie_id, chat_id)
        return

    result = {"status": "unknown", "text": settings["ai_pre_reply_text"]}
    if reply_trace is not None:
        reply_trace.setdefault("context_snapshot", {})["ai_pre_reply"] = result
    token = uuid4().hex
    echo_id = receipts.track(token, chat_id, result["text"])
    try:
        async with asyncio.timeout(WEBSOCKET_SEND_TIMEOUT_SECONDS):
            sent = await instance.send_msg(websocket, chat_id, buyer_id, result["text"], pre_reply_token=token)
    except TimeoutError:
        echo_id.set_result(None)
        result.update(status="timeout", message="闲鱼确认消息发送超时")
        logger.warning("【{}】AI 生成前确认消息发送超时: chat_id={}", instance.cookie_id, chat_id)
        return
    except asyncio.CancelledError:
        echo_id.set_result(None)
        result.update(message="确认消息发送被取消")
        raise
    except Exception:
        echo_id.set_result(None)
        result.update(status="failed", message="发送确认消息发生异常")
        logger.exception("【{}】AI 生成前确认消息发送异常: chat_id={}", instance.cookie_id, chat_id)
        return
    if not sent.get("success"):
        echo_id.set_result(None)
        result.update(status="failed", message=sent.get("error_message") or "发送确认消息失败")
        logger.warning("【{}】AI 生成前确认消息发送失败: chat_id={}, result={}", instance.cookie_id, chat_id, sent)
        return

    send_future = sent.get("send_future")
    if send_future is None:
        echo_id.set_result(None)
        result.update(message="未登记闲鱼发送回执")
        return

    mid = sent.get("mid")
    if send_future.done():
        await _wait_for_receipt(instance, send_future, mid, result, echo_id)
        return

    def discard_unread_receipt() -> None:
        """回执处理尚未启动时，释放已登记的等待对象并记录未知结果。"""
        instance.discard_message_send_response(send_future, mid)
        if not echo_id.done():
            echo_id.set_result(None)
            result.update(message="未能读取闲鱼确认消息回执")

    receipt = _wait_for_receipt(instance, send_future, mid, result, echo_id)
    try:
        task = instance._create_tracked_task(receipt)
    except Exception:
        receipt.close()
        discard_unread_receipt()
        logger.exception("【{}】启动 AI 前置确认回执任务失败: mid={}", instance.cookie_id, mid)
        return

    def on_receipt_done(completed: asyncio.Task) -> None:
        """处理等待任务首次运行前就被取消的情况。"""
        if completed.cancelled() and not echo_id.done():
            discard_unread_receipt()

    task.add_done_callback(on_receipt_done)
    if reply_trace is not None:
        reply_trace["_ai_pre_reply_receipt"] = task
