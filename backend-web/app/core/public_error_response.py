"""网页 JSON 响应的数据库错误边界：保留内部原始日志，对外隐藏数据库实现细节。"""
from __future__ import annotations

import json
import re
import sys
import traceback
from contextlib import ExitStack
from tempfile import SpooledTemporaryFile
from typing import Any

from loguru import logger
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from common.db.error_messages import (
    DATABASE_OPERATION_ERROR_MESSAGE,
    get_public_database_error_message,
)
from common.utils.file_log_sink import record_file_log_failure

_DIAGNOSTIC_FIELDS = {
    "message", "msg", "detail", "details", "error", "errors", "exception",
    "traceback", "stack", "reason",
    "stacktrace", "stack_trace", "error_description",
}
_MEMORY_BYTES = 1024 * 1024
_DATABASE_INTERNAL_FIELDS = {
    "sql", "statement", "parameters", "params", "query", "host", "hostname", "port",
    "database", "schema", "table", "column", "driver", "connection", "connection_string", "dsn", "url",
    "db_host", "mysql_host", "database_host", "db_port", "mysql_port", "database_port",
    "db_name", "mysql_database", "database_name", "database_url",
    "sql_parameters", "sql_params", "sql_statement", "sql_query", "bound_parameters",
    "connection_args", "connection_kwargs",
    "args", "orig", "original_error",
}
_STACK_FIELDS = {"traceback", "stack", "stacktrace", "stack_trace", "exception_type", "error_type"}
_CONTEXT_FIELDS = {"description", "summary"}
_BUSINESS_MESSAGE_FIELDS = {"source_message", "skip_same_message"}
_SQL_STATEMENT = re.compile(r"^\s*(?:SELECT\b[\s\S]*\bFROM\b|INSERT\s+INTO\b|UPDATE\b[\s\S]*\bSET\b|"
                            r"DELETE\s+FROM\b|ALTER\s+TABLE\b|CREATE\s+TABLE\b|DROP\s+TABLE\b)", re.IGNORECASE)


def _field_name(key: str) -> str:
    """统一蛇形和驼峰字段名，供错误说明及数据库内部字段识别复用。"""
    return re.sub(r"([a-z])([A-Z])", r"\1_\2", key).lower()


def _is_diagnostic_field(key: str) -> bool:
    """识别错误说明字段；参数为字段名，返回是否需要转换数据库异常文本。"""
    name = _field_name(key)
    if name in _BUSINESS_MESSAGE_FIELDS:
        return False
    return name in _DIAGNOSTIC_FIELDS or name.endswith(("_message", "_error", "_reason"))


def _write_error_log(message: str, *args: Any, exception: Exception | None = None) -> bool:
    """记录原始错误；日志故障明确登记并输出到标准错误，不阻断安全响应。"""
    try:
        logger.bind(operation="public_database_error").opt(exception=exception).error(message, *args)
        return True
    except Exception as exc:  # noqa: BLE001 -- 日志处理器故障不得导致前台再次泄露或收不到响应。
        detail = message.format(*args) + "\n日志输出异常：" + "".join(traceback.format_exception(exc))
        record_file_log_failure(detail)
        try:
            sys.stderr.write(detail + "\n")
        except (OSError, ValueError) as output_error:
            record_file_log_failure("标准错误输出失败：" + str(output_error))
        return False


def _find_database_error(value: Any, diagnostic: bool = False) -> str | None:
    """在错误说明及其子结构中识别数据库错误，普通业务文本不参与识别。"""
    if isinstance(value, str):
        return get_public_database_error_message(value) if diagnostic else None
    if isinstance(value, dict):
        failed = value.get("success") is False or value.get("status") in ("error", "failed")
        for key, item in value.items():
            if _field_name(key) in _BUSINESS_MESSAGE_FIELDS:
                continue
            if (diagnostic and _field_name(key) in {"sql", "statement", "sql_query", "sql_statement"}
                    and isinstance(item, str) and _SQL_STATEMENT.search(item)):
                return DATABASE_OPERATION_ERROR_MESSAGE
            field_diagnostic = _is_diagnostic_field(key) or (failed and _field_name(key) in _CONTEXT_FIELDS)
            message = _find_database_error(item, diagnostic or field_diagnostic)
            if message:
                return message
    elif isinstance(value, list):
        for item in value:
            message = _find_database_error(item, diagnostic)
            if message:
                return message
    return None


def _normalize_diagnostics(
    value: Any, diagnostic: bool = False, response_root: bool = False, database_context: bool = False,
) -> Any:
    """只转换包含数据库异常的说明字段，不改普通数据、客户端 IP 或历史原始记录。"""
    if diagnostic and isinstance(value, str):
        return get_public_database_error_message(value) or (DATABASE_OPERATION_ERROR_MESSAGE if database_context else value)
    if isinstance(value, dict):
        # 日志行也有 success=False，不能把真实记录当成接口失败而丢弃 IP、时间等字段。
        record = "id" in value and any(key in value for key in (
            "created_at", "started_at", "client_ip", "execution_id",
        ))
        envelope = response_root or (not record and ("code" in value or "data" in value))
        if envelope and (value.get("success") is False or value.get("status") == "error"):
            message = _find_database_error(value, True)
            if message:
                result = {"success": False, "code": value.get("code", 500), "message": message, "data": None}
                if value.get("status") == "error":
                    # 密码登录等旧客户端仍依赖状态字段结束轮询。
                    result["status"] = "error"
                return result
        failed = value.get("success") is False or value.get("status") in ("error", "failed")
        database_details = database_context or (
            _find_database_error(value, True) is not None if diagnostic else any(
                _find_database_error(item, True) is not None
                for key, item in value.items() if _is_diagnostic_field(key)
                or (failed and _field_name(key) in _CONTEXT_FIELDS)
            )
        )
        context_fields = database_details or failed
        return {
            key: (
                item if _field_name(key) in _BUSINESS_MESSAGE_FIELDS
                else DATABASE_OPERATION_ERROR_MESSAGE
                if database_details and (
                    _field_name(key) in _STACK_FIELDS
                    or (diagnostic and _field_name(key) == "type")
                    or ((_is_diagnostic_field(key) or _field_name(key) in _CONTEXT_FIELDS) and isinstance(item, str)
                        and get_public_database_error_message(item) is None)
                )
                else _normalize_diagnostics(
                    item, diagnostic or _is_diagnostic_field(key)
                    or (context_fields and _field_name(key) in _CONTEXT_FIELDS),
                    database_context=database_details and (
                        _is_diagnostic_field(key) or _field_name(key) in _CONTEXT_FIELDS
                    ),
                )
            )
            for key, item in value.items()
            if not (database_details and _field_name(key) in _DATABASE_INTERNAL_FIELDS)
        }
    if isinstance(value, list):
        return [_normalize_diagnostics(item, diagnostic, database_context=database_context) for item in value]
    return value


def normalize_database_error_response(payload: Any, *, configuration: bool = False) -> Any:
    """转换网页错误响应；保留业务错误码，失败数据为空，日志列表只转换错误说明。"""
    if (configuration and isinstance(payload, dict) and payload.get("success") is not False
            and payload.get("status") not in ("error", "failed")):
        # 专用配置接口的成功值由原权限与序列化控制，配置提示语不是失败日志。
        return payload
    if isinstance(payload, str):
        message = get_public_database_error_message(payload)
        if message:
            return {"success": False, "code": 500, "message": message, "data": None}
    return _normalize_diagnostics(payload, response_root=True)


class PublicDatabaseErrorMiddleware:
    """在全局异常响应之外转换普通 JSON 响应，覆盖路由自行捕获异常的返回分支。"""

    def __init__(self, app: ASGIApp) -> None:
        """参数为下游应用；处理普通 JSON，附件、事件流和其他协议原样转发。"""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """逐请求缓冲 JSON；不读取请求体，保留取消、后台任务和重复响应头。"""
        if scope["type"] != "http" or scope.get("method") == "HEAD":
            await self.app(scope, receive, send)
            return

        start = None
        buffer = None
        response_started = False

        async def send_observed(message: Message) -> None:
            """跟踪已交付的响应头，发送失败后不重复生成第二份响应。"""
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        async def send_public(message: Message) -> None:
            """发送安全 JSON，并在内容变化时更新长度及移除失效的内容校验头。"""
            nonlocal start, buffer
            if message["type"] == "http.response.start":
                headers = Headers(raw=message.get("headers", []))
                media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
                eligible = (
                    (media_type == "application/json" or media_type.endswith("+json"))
                    and "content-disposition" not in headers
                    and headers.get("content-encoding", "identity").lower() in {"", "identity"}
                )
                if eligible:
                    start = message
                    # 响应头与正文分属回调，资源由本次请求的 ExitStack 统一释放。
                    buffer = resources.enter_context(SpooledTemporaryFile(max_size=_MEMORY_BYTES))  # noqa: SIM115
                    return
            if message["type"] == "http.response.body" and buffer is not None:
                buffer.write(message.get("body", b""))
                if message.get("more_body", False):
                    return
                buffer.seek(0)
                body = buffer.read()
                try:
                    payload = json.loads(body)
                except (ValueError, UnicodeError):
                    # 非法 JSON 含有数据库错误时仍包装；其他非法正文保持原始行为。
                    error_message = get_public_database_error_message(body.decode("utf-8", errors="replace"))
                    normalized = {"success": False, "code": 500, "message": error_message, "data": None}
                    changed = error_message is not None
                else:
                    path = scope.get("path", "").rstrip("/")
                    configuration = (
                        scope.get("method") == "GET" and path in {
                            "/api/v1/system-settings", "/api/v1/system-settings/public",
                            "/api/v1/system-settings/security",
                        }
                    ) or (scope.get("method") == "PUT" and path == "/api/v1/system-settings/security") or (
                        scope.get("method") == "GET" and (
                            path == "/api/v1/user-settings" or path.startswith("/api/v1/user-settings/")
                        )
                    )
                    normalized = normalize_database_error_response(payload, configuration=configuration)
                    changed = normalized != payload
                if changed:
                    logged = _write_error_log(
                        "数据库错误响应已包装: path={} request_id={} original_response={}",
                        scope.get("path", ""), scope.get("state", {}).get("request_id"),
                        body.decode("utf-8", errors="replace"),
                    )
                    if not logged and isinstance(normalized, dict):
                        normalized = {**normalized, "message": (normalized.get("message") or "")
                                      + "；错误日志记录失败，请联系管理员"}
                    body = json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    start = dict(start)
                    start["headers"] = [
                        (key, value) for key, value in start.get("headers", [])
                        if key.lower() not in {b"content-length", b"content-type", b"etag", b"content-md5",
                                               b"digest", b"content-digest", b"repr-digest"}
                    ] + [(b"content-length", str(len(body)).encode("ascii")),
                         (b"content-type", Headers(raw=start.get("headers", [])).get(
                             "content-type", "application/json").partition(";")[0].strip().encode("latin-1"))]
                await send_observed(start)
                await send_observed({**message, "body": body})
                buffer.close()
                buffer = None
                start = None
                return
            if buffer is not None:
                # 文件直传等 ASGI 扩展不能被 JSON 缓冲截住响应头。
                await send_observed(start)
                buffer.seek(0)
                observed_body = buffer.read()
                if observed_body:
                    await send_observed({"type": "http.response.body", "body": observed_body, "more_body": True})
                buffer.close()
                buffer = None
                start = None
            await send_observed(message)

        async def send_incomplete_error(exc: Exception) -> None:
            """JSON 未完整结束时发出真实失败回执，防止缓冲使客户端空等或收到部分敏感内容。"""
            message = get_public_database_error_message(exc) or "服务器内部错误，请稍后重试"
            logged = _write_error_log(
                "JSON响应未完整结束: path={} request_id={} exception={}",
                scope.get("path", ""), scope.get("state", {}).get("request_id"), str(exc), exception=exc,
            )
            if not logged:
                message += "；错误日志记录失败，请联系管理员"
            body = json.dumps({"success": False, "code": 500, "message": message, "data": None},
                              ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers = [(key, value) for key, value in start.get("headers", [])
                       if key.lower() not in {b"content-length", b"content-type", b"etag", b"content-md5",
                                              b"digest", b"content-digest", b"repr-digest", b"content-encoding"}]
            await send_observed({"type": "http.response.start", "status": 200, "headers": headers + [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii"))]})
            await send_observed({"type": "http.response.body", "body": body})

        with ExitStack() as resources:
            try:
                await self.app(scope, receive, send_public)
            except Exception as exc:
                if start is not None and not response_started:
                    await send_incomplete_error(exc)
                raise
            if start is not None:
                exc = RuntimeError("JSON响应未发送完整正文")
                await send_incomplete_error(exc)
                raise exc
