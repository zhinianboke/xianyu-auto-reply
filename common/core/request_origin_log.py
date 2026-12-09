"""透传 HTTP/WebSocket 消息，记录请求来源和 HTTP 参数日志。"""
# Ruff 按标准 logging 检查 bind 返回值，此处使用 Loguru 的花括号参数。
# ruff: noqa: PLE1205
from __future__ import annotations

import asyncio
from urllib.parse import urlencode
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from loguru import logger
from starlette.datastructures import URL, Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from common.core.http_parameter_log import (
    HttpBodyLog,
    compact_json,
    exception_parameters,
    header_parameters,
    parameter_pairs,
    route_parameters,
)
from common.core.request_meta import format_request_origin


class RequestOriginLoggingMiddleware:
    """在 ASGI 边界观察请求和响应，原样传递数据分片和连接事件。"""

    def __init__(self, app: ASGIApp) -> None:
        """保存下游 ASGI 应用，HTTP 和 WebSocket 使用各自的日志处理流程。"""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """为每个连接绑定请求 ID 并记录来源，其他 ASGI 消息直接转发。"""
        connection_type = scope["type"]
        if connection_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        request_id = state.setdefault("request_id", uuid4().hex)
        origin = format_request_origin(scope)
        query = parameter_pairs(scope.get("query_string", b""))
        metadata = "method={!r} path={!r} query={}".format(
            scope.get("method", "WEBSOCKET"), scope.get("path", ""), compact_json(query),
        )
        log = logger.bind(request_id=request_id, operation="request_origin")
        log.info("[来源访问] 开始 type={} request_id={} {} origin={}", connection_type, request_id, metadata, origin)
        with logger.contextualize(request_id=request_id):
            if connection_type == "http":
                await self._http(scope, receive, send, log, request_id, metadata, origin, query)
            else:
                await self._websocket(scope, receive, send, log, request_id, metadata, origin)

    async def _http(self, scope, receive, send, log, request_id, metadata, origin, query) -> None:
        """记录 HTTP 请求与返回参数，标明未消费请求体、未完成响应或文件直传。"""
        request_headers = Headers(scope=scope)
        request_body = HttpBodyLog(request_headers, request=True)
        response_body = None
        status = None
        direct_file = False
        direct_filename = None
        complete = False
        error = None

        async def receive_with_log() -> Message:
            """观察应用实际取得的正文分片，不额外读取或延迟传递断开事件。"""
            message = await receive()
            if message["type"] == "http.request":
                request_body.feed(message.get("body", b""), final=not message.get("more_body", False))
            return message

        async def send_with_log(message: Message) -> None:
            """发送原响应，再观察已成功交付给 ASGI 服务器的状态和字节。"""
            nonlocal status, response_body, direct_file, direct_filename, complete
            await send(message)
            message_type = message["type"]
            if message_type == "http.response.start":
                status = message["status"]
                response_body = HttpBodyLog(
                    Headers(raw=message.get("headers", [])), request=False, path=scope.get("path", ""),
                )
            elif message_type == "http.response.body" and response_body is not None:
                complete = not message.get("more_body", False)
                response_body.feed(message.get("body", b""), final=complete)
            elif message_type == "http.response.pathsend":
                direct_file = True
                direct_filename = str(message.get("path", "")).replace("\\", "/").rsplit("/", 1)[-1] or None
                complete = True

        try:
            await self.app(scope, receive_with_log, send_with_log)
        except asyncio.CancelledError:
            log.warning("[来源访问] 请求取消 request_id={} {} status={} origin={}", request_id, metadata, status, origin)
            raise
        except Exception as exc:
            error = exc
            raise
        finally:
            try:
                path_parameters = jsonable_encoder(scope.get("path_params", {}))
                setting_key = path_parameters.get("key") if scope.get("path", "").startswith(
                    ("/api/v1/user-settings/", "/api/v1/system-settings/"),
                ) else None
                request_parameters = {
                    "query": query,
                    "path": route_parameters(path_parameters),
                    "body": request_body.value(setting_key=setting_key),
                }
                response_parameters = response_body.value(
                    direct_file=direct_file, direct_filename=direct_filename,
                ) if response_body is not None else None
                business_failure = isinstance(response_parameters, dict) and response_parameters.get("success") is False
                capture_failure = request_body.capture_error is not None or (
                    response_body is not None and response_body.capture_error is not None
                )
                failed = (
                    error is not None or not complete or (status is not None and status >= 400)
                    or business_failure or capture_failure
                )
                level = "INFO"
                failure_headers = ""
                if failed:
                    level = "ERROR" if error is not None or capture_failure or (status is not None and status >= 500) else "WARNING"
                    url = URL(scope=scope).replace(query=urlencode([(key, value) for key, value in query]))
                    failure_headers = " url={} request_headers={} response_headers={}".format(
                        compact_json(str(url)),
                        compact_json(header_parameters(request_headers)),
                        compact_json(header_parameters(response_body.headers)) if response_body is not None else "null",
                    )
                log.log(
                    level,
                    "[HTTP来源] 返回 request_id={} {} status={} complete={} origin={} "
                    "request_parameters={} response_parameters={}{} exception={}",
                    request_id, metadata, status, complete, origin,
                    compact_json(request_parameters), compact_json(response_parameters), failure_headers,
                    compact_json(exception_parameters(error)),
                )
            except Exception as exc:  # noqa: BLE001 -- 日志生成失败不得改变原接口响应或掩盖原业务异常。
                log.error(
                    "HTTP 参数日志生成失败 request_id={} {} status={} exception={}",
                    request_id, metadata, status, compact_json(exception_parameters(exc)),
                )
            finally:
                for body in (request_body, response_body):
                    if body is not None:
                        try:
                            body.close()
                        except OSError as exc:
                            log.error(
                                "HTTP 参数日志缓冲关闭失败 request_id={} exception={}",
                                request_id, compact_json(exception_parameters(exc)),
                            )

    async def _websocket(self, scope, receive, send, log, request_id, metadata, origin) -> None:
        """记录 WebSocket 握手和连接结果，透传消息与断开事件。"""
        status = None
        accepted = False
        closed = False

        async def send_with_log(message: Message) -> None:
            """发送原消息并观察握手和关闭事件。"""
            nonlocal status, accepted, closed
            await send(message)
            message_type = message["type"]
            if message_type == "websocket.accept":
                accepted = True
                log.info("[WebSocket来源] 握手接受 request_id={} {} origin={}", request_id, metadata, origin)
            elif message_type == "websocket.http.response.start":
                status = message["status"]
                log.info("[WebSocket来源] 握手拒绝 request_id={} {} status={} origin={}", request_id, metadata, status, origin)
            elif message_type == "websocket.close":
                closed = True
                event = "关闭" if accepted else "握手拒绝"
                log.info(
                    "[WebSocket来源] {} request_id={} {} code={} reason={!r} origin={}",
                    event, request_id, metadata, message.get("code"), message.get("reason", ""), origin,
                )

        async def receive_with_log() -> Message:
            """记录客户端主动关闭，原样传递收到的事件。"""
            nonlocal closed
            message = await receive()
            if message["type"] == "websocket.disconnect" and not closed:
                closed = True
                log.info(
                    "[WebSocket来源] 客户端关闭 request_id={} {} code={} reason={!r} origin={}",
                    request_id, metadata, message.get("code"), message.get("reason", ""), origin,
                )
            return message

        try:
            await self.app(scope, receive_with_log, send_with_log)
        except asyncio.CancelledError:
            log.warning("[来源访问] 请求取消 type=websocket request_id={} {} status={} origin={}", request_id, metadata, status, origin)
            raise
        except Exception:
            log.exception("[来源访问] 未处理异常 type=websocket request_id={} {} status={} origin={}", request_id, metadata, status, origin)
            raise
        else:
            if not closed:
                log.info("[WebSocket来源] 应用返回 request_id={} {} accepted={} status={} origin={}", request_id, metadata, accepted, status, origin)
