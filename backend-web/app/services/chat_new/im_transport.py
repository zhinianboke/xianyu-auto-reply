"""
在线聊天 IM 协议收发。

功能：注册连接、匹配请求响应、处理重连、推送消息及心跳。
由 GoofishImClient 继承，所有后台任务仍由客户端连接生命周期管理。
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import aiohttp
from loguru import logger

from common.utils.xianyu_utils import generate_mid
from .push_message_parser import PushMessageParser

REQUEST_TIMEOUT = 20
HEARTBEAT_INTERVAL = 15
SUCCESS_LWP_CODES = (200, "200")
IM_RATE_LIMIT_CODE = "400600001"
# Token/注册状态失效时，服务器返回没有业务原因的 400 响应。
TOKEN_INVALID_LWP_CODES = (400, "400")


class ImConnectionClosed(ConnectionError):
    """等待请求响应时，承载该请求的 IM 连接已关闭。"""


class ImRequestRejected(Exception):
    """IM LWP 请求被服务端拒绝，携带响应 code 供调用方分类处理。

    继承 Exception，原有 `except Exception` 的调用方行为不变。
    """

    def __init__(self, message: str, code: Any, *, body_code: Any = None):
        super().__init__(message)
        self.code = code
        self.body_code = body_code

    @property
    def is_rate_limited(self) -> bool:
        """区分上游流控与需要刷新 Token 的拒绝。"""
        return IM_RATE_LIMIT_CODE in (str(self.code), str(self.body_code))


class ImTransportMixin:
    """供在线聊天客户端复用的 LWP 协议收发流程。"""

    async def _register(self):
        """发送注册消息 (/reg) 并等待服务器确认，然后发送 ackDiff"""
        # 发送 /reg 并等待响应
        reg_mid = generate_mid()
        reg_msg = {
            "lwp": "/reg",
            "headers": {
                "cache-header": "app-key token ua wv",
                "app-key": "444e9908a51d1cb236a27862abc769c9",
                "token": self.token,
                "ua": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/146.0.0.0 Safari/537.36 "
                    "DingTalk(2.1.5) OS(Windows/10) "
                    "Browser(Chrome/146.0.0.0) DingWeb/2.1.5 "
                    "IMPaaS DingWeb/2.1.5"
                ),
                "dt": "j",
                "wv": "im:3,au:3,sy:6",
                "sync": "0,0;0;0;",
                "did": self.device_id,
                "mid": reg_mid,
            },
        }

        reg_response = await self._send_and_wait(reg_mid, reg_msg, timeout=5)
        reg_code = reg_response.get("code", 0)
        logger.info(
            f"【{self.account_id}】注册响应: code={reg_code}, "
            f"body={json.dumps(reg_response.get('body', {}), ensure_ascii=False)[:200]}"
        )
        if reg_code not in SUCCESS_LWP_CODES:
            logger.warning(f"【{self.account_id}】注册返回非200: {reg_code}")
            raise ImRequestRejected(f"IM注册返回非200: {reg_code}", reg_code)

        # 发送 ackDiff
        current_time = int(time.time() * 1000)
        ack_mid = generate_mid()
        ack_msg = {
            "lwp": "/r/SyncStatus/ackDiff",
            "headers": {"mid": ack_mid},
            "body": [
                {
                    "pipeline": "sync",
                    "tooLong2Tag": "PNM,1",
                    "channel": "sync",
                    "topic": "sync",
                    "highPts": 0,
                    "pts": current_time * 1000,
                    "seq": 0,
                    "timestamp": current_time,
                }
            ],
        }
        await self._send_raw(ack_msg)

        # 等待同步完成
        await asyncio.sleep(1)

    async def _send_raw(self, msg: dict):
        """直接发送消息（不等待响应）"""
        if not self._ws or self._ws.closed:
            raise Exception("WebSocket未连接")
        await self._ws.send_json(msg)

    async def _send_and_wait(
        self, mid: str, msg: dict, timeout: float = REQUEST_TIMEOUT
    ) -> dict:
        """
        发送消息并等待匹配mid的响应

        Args:
            mid: 消息ID
            msg: 消息内容
            timeout: 超时秒数

        Returns:
            响应消息字典
        """
        if not self._ws or self._ws.closed:
            raise ImConnectionClosed("WebSocket未连接")

        loop = asyncio.get_event_loop()
        future: asyncio.Future = loop.create_future()
        self._pending[mid] = future

        try:
            await self._ws.send_json(msg)
            result = await asyncio.wait_for(future, timeout=timeout)
            return result
        except asyncio.TimeoutError:
            raise Exception(f"请求超时: {msg.get('lwp', 'unknown')}")
        finally:
            self._pending.pop(mid, None)

    async def _reconnect_with_new_token(self, seen_generation: int, *, reuse_only: bool = False) -> bool:
        """Token/连接失效时：标记 Token 缓存过期 → 断开 → 用新 Token 重新连接并注册

        Token 只在建连的 /reg 头里使用一次，因此换 Token 必须重建连接才生效。
        条件作废旧 Token；若其他请求已经替换缓存，则重连时复用其新凭据。

        Args:
            seen_generation: 调用方发起请求时记录的连接代次，用于并发去重
            reuse_only: 仅等待并复用已由其他请求重建的连接，不主动刷新 Token
        Returns:
            是否已具备可用连接（已由其它请求完成重连时也返回 True）
        """
        async with self._reconnect_lock:
            # 已停止的客户端可能仍被旧 HTTP 请求持有，不允许重建游离于管理器的连接。
            if not self.reconnect_enabled:
                return False
            # 已有其它并发请求完成重连：直接复用新连接，不重复断连
            if self._conn_generation != seen_generation:
                logger.info(f"【{self.account_id}】IM 连接已被其它请求重建，直接复用")
                return self.is_connected
            if reuse_only:
                return False

            logger.warning(
                f"【{self.account_id}】IM 请求被拒(code=400)，判定 Token/连接失效，"
                f"标记 Token 缓存过期并重连"
            )
            rejected_credentials = (self.token, self.device_id)
            try:
                invalidated = await self._mark_cached_token_expired()
            except Exception:
                logger.exception("【{}】标记 Token 缓存过期异常，停止重连", self.account_id)
                invalidated = False
            if not invalidated:
                await self.disconnect()
                return False

            self.token = ""
            await self.disconnect()
            if not self.reconnect_enabled:
                return False
            ok = await self.connect(rejected_credentials=rejected_credentials)
            if not self.reconnect_enabled:
                await self.disconnect()
                return False
            ok = ok and self.is_connected
            if ok:
                self._conn_generation += 1
                logger.info(f"【{self.account_id}】IM 已用新 Token 重连成功")
            else:
                logger.error(f"【{self.account_id}】IM 重连失败，请稍后在界面重新连接该账号")
            return ok

    async def _send_and_wait_with_retry(
        self,
        build_msg,
        *,
        timeout: float = REQUEST_TIMEOUT,
        retry_after_reconnect: bool = True,
    ) -> dict:
        """发送 LWP 请求；遇到 code=400（Token/连接失效）时刷新 Token 重连

        只有明确的 Token 拒绝才主动重连；被断连中断的请求可等待并复用其他请求的新连接。
        超时和业务拒绝不因连接代次变化而重放。

        Args:
            build_msg: 无参回调，返回 (mid, msg)。重试时会重新调用以生成新的 mid
            timeout: 单次请求等待响应的超时秒数
            retry_after_reconnect: 重连成功后是否自动重试。
                幂等查询（会话列表/聊天记录）传 True；
                发送/撤回等非幂等操作传 False，只重连不重发，避免重复发送
        Returns:
            响应消息字典
        Raises:
            ImRequestRejected: 非 400 拒绝、重连失败、或不允许自动重试时抛出
            Exception: 与连接失效无关的错误（超时等）原样抛出
        """
        seen_generation = self._conn_generation
        mid, msg = build_msg()
        try:
            return await self._send_and_wait(mid, msg, timeout=timeout)
        except (ImRequestRejected, ImConnectionClosed) as e:
            is_token_400 = (
                isinstance(e, ImRequestRejected) and not e.is_rate_limited and
                e.code in TOKEN_INVALID_LWP_CODES
            )
            if not is_token_400 and not isinstance(e, ImConnectionClosed):
                raise
            if not await self._reconnect_with_new_token(seen_generation, reuse_only=not is_token_400):
                raise
            if not retry_after_reconnect:
                code = e.code if isinstance(e, ImRequestRejected) else None
                raise ImRequestRejected(
                    f"连接已失效，已自动重连（原因: {e}），请重新操作一次", code
                ) from e
            logger.info(f"【{self.account_id}】重连完成，重试 {msg.get('lwp', 'unknown')}")
            mid, msg = build_msg()
            return await self._send_and_wait(mid, msg, timeout=timeout)

    async def _recv_loop(self):
        """后台消息接收循环"""
        unexpected_disconnect = True
        try:
            async for ws_msg in self._ws:
                if ws_msg.type == aiohttp.WSMsgType.TEXT:
                    await self._handle_message(ws_msg.data)
                elif ws_msg.type in (
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.ERROR,
                ):
                    logger.warning(
                        f"【{self.account_id}】WebSocket连接异常关闭"
                    )
                    self._connected = False
                    break
            else:
                # async for 正常结束（服务端优雅关闭/网络中断，迭代器自然终止，
                # 不产生 CLOSED/ERROR 帧）时同步连接状态，避免标志位卡在 True
                if self._connected:
                    logger.warning(f"【{self.account_id}】WebSocket连接已关闭")
                    self._connected = False
        except asyncio.CancelledError:
            unexpected_disconnect = False
        except Exception as e:
            logger.error(f"【{self.account_id}】消息接收异常: {e}")
            self._connected = False
        finally:
            if unexpected_disconnect:
                self._connected = False
                self._registered = False
                for future in list(self._pending.values()):
                    if not future.done():
                        future.set_exception(ImConnectionClosed("连接已断开"))
                if self.on_disconnect is not None:
                    try:
                        await self.on_disconnect()
                    except Exception:
                        logger.exception(f"【{self.account_id}】通知聊天订阅离线失败")

    def add_push_callback(self, callback):
        """注册推送消息回调（用于向前端转发实时消息）

        Args:
            callback: 异步回调函数，接收解析后的推送消息 dict
        """
        if callback not in self._push_callbacks:
            self._push_callbacks.append(callback)

    def remove_push_callback(self, callback):
        """注销推送消息回调"""
        if callback in self._push_callbacks:
            self._push_callbacks.remove(callback)

    async def _handle_message(self, data: str):
        """处理收到的WebSocket消息"""
        try:
            message = json.loads(data)
        except json.JSONDecodeError:
            return

        # 发送ACK
        headers = message.get("headers", {})
        mid = headers.get("mid", generate_mid())
        ack = {
            "code": 200,
            "headers": {
                "mid": mid,
                "sid": headers.get("sid", ""),
            },
        }
        # 复制需要回传的header字段
        for key in ("app-key", "ua", "dt"):
            if key in headers:
                ack["headers"][key] = headers[key]

        try:
            await self._send_raw(ack)
        except Exception:
            pass

        # 匹配等待中的请求
        # 兼容无 code 的旧数据响应和有 reason 的业务拒绝；普通 body 不能覆盖显式错误码。
        if mid in self._pending:
            future = self._pending[mid]
            if not future.done():
                code = message.get("code", 200)
                body = message.get("body", {})
                has_business_error = isinstance(body, dict) and bool(body.get("reason"))
                if has_business_error:
                    logger.warning(
                        f"【{self.account_id}】IM请求响应含错误, "
                        f"code={code}, body={json.dumps(body, ensure_ascii=False)[:300]}"
                    )
                if code in SUCCESS_LWP_CODES or has_business_error:
                    future.set_result(message)
                else:
                    logger.warning("【{}】IM 请求失败：code={}", self.account_id, code)
                    future.set_exception(
                        ImRequestRejected(
                            "闲鱼 IM 请求未成功，请稍后重试",
                            code,
                            body_code=body.get("code") if isinstance(body, dict) else None,
                        )
                    )
            return

        # 非请求响应 —— 服务器主动推送的消息，解密并记录日志
        await self._handle_push_message(message)

    async def _handle_push_message(self, message: dict):
        """
        处理服务器主动推送的消息

        参照自动回复 message_handler.py 的解密和解析逻辑：
        1. 检查是否为 syncPushPackage（同步推送包）
        2. 解密每条消息（base64 -> JSON 或 decrypt）
        3. 解析聊天消息内容并打印完整日志
        4. 触发已注册的回调，将解析后的消息推送给前端
        """
        try:
            body = message.get("body", {})
            sync_pkg = body.get("syncPushPackage") if isinstance(body, dict) else None
            if not sync_pkg:
                return
            data_list = sync_pkg.get("data", [])
            if not data_list:
                return

            # 延迟初始化解析器
            if not hasattr(self, "_push_parser"):
                self._push_parser = PushMessageParser(self.account_id, self.myid)

            for sync_data in data_list:
                if not isinstance(sync_data, dict) or "data" not in sync_data:
                    continue
                decrypted = self._push_parser.decrypt_push_data(sync_data["data"])
                if decrypted is None:
                    continue
                parsed = self._push_parser.parse(decrypted)
                if parsed is None:
                    continue
                for cb in self._push_callbacks:
                    try:
                        await cb(parsed)
                    except Exception as cb_e:
                        logger.warning(f"【{self.account_id}】推送回调异常: {cb_e}")
        except Exception as e:
            logger.warning(f"【{self.account_id}】处理推送消息异常: {e}")

    async def _heartbeat_loop(self):
        """心跳保活循环"""
        try:
            while self._connected:
                await asyncio.sleep(HEARTBEAT_INTERVAL)
                if not self._connected or not self._ws or self._ws.closed:
                    break
                try:
                    heartbeat = {
                        "lwp": "/!",
                        "headers": {"mid": generate_mid()},
                    }
                    await self._send_raw(heartbeat)
                except Exception as e:
                    logger.warning(
                        f"【{self.account_id}】心跳发送失败: {e}"
                    )
                    break
        except asyncio.CancelledError:
            pass
