"""按 ASGI 数据分片提取请求和响应参数，供统一访问日志使用。"""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import ExitStack
from sys import maxsize
from tempfile import SpooledTemporaryFile
from traceback import TracebackException
from typing import Any
from urllib.parse import parse_qsl

from starlette.datastructures import Headers
from starlette.formparsers import parse_options_header

from common.core.card_multipart_audit import (
    CardMultipartError,
    CardMultipartParser,
    card_body_chunks,
)

_TEXT_MEMORY_BYTES = 1024 * 1024
_FORM_TYPE = "application/x-www-form-urlencoded"
_HIDDEN = "[已隐藏]"
_CREDENTIAL_KEY = re.compile(
    r"password|passwd|token|secret|authorization|cookie|apikey|privatekey|passphrase|"
    r"verificationcode|emailcode|smscode|captcha|geetest|authcode|signature"
)
_EMBEDDED_CREDENTIAL = re.compile(
    r"(?i)(\b(?:password|passwd|pwd|(?:access|refresh)[_-]?token|token|secret[_-]?key|"
    r"api[_-]?key|auth[_-]?code|verification[_-]?code|sign|key)\s*=\s*)[^&\s]+"
)
_BEARER = re.compile(r"(?i)\bbearer +[\w.+/=-]+")
_LOG_CONTENT_PATH = "/api/v1/admin/logs"
_PICKUP_PATH = "/api/v1/distribution/pickup"


def _sensitive_key(key: str) -> bool:
    """识别凭据字段名，保留普通业务代码及状态标识。"""
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    return normalized in {
        "key", "keyvalue", "pwd", "otp", "sign", "smtppass", "proxypass", "cardcode", "activationcode", "deliverycontent",
        "verificationurl", "faceqrurl",
    } or bool(
        _CREDENTIAL_KEY.search(normalized)
    )


def _clean_value(value: Any) -> Any:
    """递归处理 JSON 字段和嵌在文本中的凭据值。"""
    if isinstance(value, dict):
        setting_key = value.get("key")
        sensitive_setting = isinstance(setting_key, str) and _sensitive_key(setting_key)
        return {
            key: _HIDDEN if _sensitive_key(key) or (key == "value" and sensitive_setting) else _clean_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_clean_value(item) for item in value]
    if isinstance(value, str):
        if "-----BEGIN " in value and "PRIVATE KEY-----" in value:
            return _HIDDEN
        return _BEARER.sub("Bearer " + _HIDDEN, _EMBEDDED_CREDENTIAL.sub(r"\g<1>" + _HIDDEN, value))
    return value


def parameter_pairs(data: bytes, *, encoding: str = "utf-8") -> list[list[str]]:
    """按原顺序记录 URL 查询和表单字段，保留重复键及空值。"""
    return [
        [key, _HIDDEN if _sensitive_key(key) else _clean_value(value)]
        for key, value in parse_qsl(
            data.decode(encoding, errors="replace"), keep_blank_values=True, encoding=encoding,
        )
    ]


def compact_json(value: Any) -> str:
    """输出单行 JSON，并处理合法 JSON 转义中可能出现的孤立代理项。"""
    serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return serialized.encode("utf-8", errors="backslashreplace").decode("utf-8")


def header_parameters(headers: Headers) -> list[list[str]]:
    """记录失败报文的头字段及其顺序，用统一逻辑处理凭据。"""
    return [[key, _HIDDEN if _sensitive_key(key) else _clean_value(value)] for key, value in headers.items()]


def route_parameters(parameters: dict[str, Any]) -> dict[str, Any]:
    """处理路径中的凭据字段，并保留普通配置的键名。"""
    return {key: _HIDDEN if key != "key" and _sensitive_key(key) else value for key, value in parameters.items()}


def exception_parameters(error: Exception | None) -> dict[str, Any] | None:
    """记录异常类型、说明和调用堆栈，不输出 traceback 帧中的请求局部变量。"""
    if error is None:
        return None
    return {
        "type": type(error).__name__, "message": _clean_value(str(error)),
        "traceback": _clean_value("".join(
            TracebackException.from_exception(
                error, capture_locals=False, max_group_width=maxsize, max_group_depth=maxsize,
            ).format(chain=True),
        )),
    }


class HttpBodyLog:
    """观察请求或响应正文，记录结构化参数或文件元数据。"""

    def __init__(self, headers: Headers, *, request: bool, path: str = "") -> None:
        """按报文头选择正文解析方式，保存响应所属路径以识别日志和卡券原文。"""
        self.headers = headers
        self.content_type = headers.get("content-type", "")
        try:
            _, content_options = parse_options_header(self.content_type)
        except (AssertionError, ValueError):
            content_options = {}
        self.charset = content_options.get(b"charset", b"utf-8").decode("latin-1")
        self.media_type = self.content_type.partition(";")[0].strip().lower()
        self.json_body = self.media_type == "application/json" or self.media_type.endswith("+json")
        self.form_body = self.media_type == _FORM_TYPE
        self.text_body = self.media_type in {"text/plain", "text/html", "text/xml", "application/xml"}
        self.multipart = request and self.media_type == "multipart/form-data"
        self.log_response = not request and path.rstrip("/") == _LOG_CONTENT_PATH
        self.summary_only = not request and path.rstrip("/") == _PICKUP_PATH
        encoded = headers.get("content-encoding", "").lower() not in {"", "identity"}
        raw_disposition = headers.get("content-disposition", "")
        disposition = raw_disposition.partition(";")[0].strip().lower()
        try:
            _, options = parse_options_header(raw_disposition)
        except (AssertionError, ValueError):
            options = {}
        self.filename = options.get(b"filename", b"").decode("utf-8", errors="replace") or None
        self.parse_text = (
            not self.summary_only and not encoded and disposition != "attachment"
            and (self.json_body or self.form_body or self.text_body or (request and not self.media_type))
        )
        # 大型文本切换到临时磁盘文件；1 MiB 是内存阈值，不是正文截断上限。
        self.resources = ExitStack()
        self.buffer = None
        self.capture_error = None
        self.size = 0
        self.digest = hashlib.sha256()
        self.complete = False
        self.parser: CardMultipartParser | None = None
        self.multipart_error: str | None = None
        if self.multipart and not encoded:
            try:
                self.parser = CardMultipartParser(self.content_type, collect=True)
            except CardMultipartError:
                self.multipart_error = "表单头或边界无效"

    def feed(self, chunk: bytes, *, final: bool) -> None:
        """增量统计字节并解析表单，不缓存文件正文，记录是否观察到流结束。"""
        self.size += len(chunk)
        self.digest.update(chunk)
        self.complete = final
        if self.parse_text and self.capture_error is None:
            try:
                if self.buffer is None:
                    # 缓冲的生命周期由 ExitStack 接管，并由 close() 显式结束。
                    self.buffer = self.resources.enter_context(
                        SpooledTemporaryFile(max_size=_TEXT_MEMORY_BYTES, mode="w+b"),  # noqa: SIM115
                    )
                self.buffer.write(chunk)
            except OSError as exc:
                self.capture_error = type(exc).__name__
        if self.parser is not None and self.multipart_error is None:
            try:
                for part in card_body_chunks(chunk):
                    self.parser.feed(part)
                if final:
                    self.parser.finish()
            except CardMultipartError:
                self.multipart_error = "表单格式无效或超过日志解析限额"

    def _metadata(self) -> dict[str, Any]:
        """返回已观察字节的元数据，区分实际长度和客户端声明的长度。"""
        result: dict[str, Any] = {
            "content_type": self.content_type or None,
            "size": self.size,
            "complete": self.complete,
        }
        if self.filename is not None:
            result["filename"] = self.filename
        if not self.complete and "content-length" in self.headers:
            result["declared_size"] = self.headers["content-length"]
        if not self.complete:
            result["note"] = "尚未观察到正文结束；size为实际读取的字节数"
        if (not self.parse_text and not self.summary_only) or self.multipart:
            result["sha256"] = self.digest.hexdigest()
        return result

    def _multipart_values(self) -> dict[str, Any]:
        """返回普通字段和文件元数据，明确标出未读完或解析失败的表单。"""
        parser = self.parser
        fields = []
        if parser is not None:
            for field in parser.partial_fields():
                if "value" in field:
                    value = _HIDDEN if _sensitive_key(field["field_name"]) else _clean_value(field["value"])
                    fields.append({**field, "value": value})
                else:
                    fields.append(field)
        result = {**self._metadata(), "fields": fields}
        if self.multipart_error:
            result["parse_error"] = self.multipart_error
        return result

    def value(
        self, *, setting_key: str | None = None, direct_file: bool = False, direct_filename: str | None = None,
    ) -> Any:
        """返回可安全序列化的日志参数，或标明只记录元数据的原因。"""
        if direct_file:
            return {
                "content_type": self.content_type or None, "filename": self.filename or direct_filename,
                "declared_size": self.headers.get("content-length"), "sha256": None,
                "content_observed": False, "note": "文件由 ASGI 服务器直传；未观察文件内容，不计算校验值",
            }
        if self.multipart:
            return self._multipart_values()
        if self.capture_error is not None:
            return {**self._metadata(), "capture_error": "正文日志缓冲失败: " + self.capture_error}
        if not self.complete:
            return self._metadata()
        if not self.size:
            return None
        if self.buffer is None:
            return {**self._metadata(), "note": "仅记录正文元数据"}
        try:
            self.buffer.seek(0)
            if self.form_body:
                return parameter_pairs(self.buffer.read(), encoding=self.charset)
            if self.text_body:
                return _clean_value(self.buffer.read().decode(self.charset, errors="replace"))
            values = json.load(self.buffer)
            if setting_key and _sensitive_key(setting_key) and isinstance(values, dict) and "value" in values:
                values["value"] = _HIDDEN
            if self.log_response and isinstance(values, dict) and isinstance(values.get("logs"), list):
                values["logs"] = {"count": len(values["logs"]), "note": "日志原文不重复写回文件"}
            return _clean_value(values)
        except LookupError:
            return {**self._metadata(), "parse_error": "正文声明的字符集无效"}
        except (ValueError, RecursionError):
            return {**self._metadata(), "parse_error": "正文不是可解析的 JSON"}
        except OSError as exc:
            self.capture_error = type(exc).__name__
            return {**self._metadata(), "capture_error": "正文日志缓冲读取失败: " + self.capture_error}

    def close(self) -> None:
        """关闭正文临时缓冲，释放内存或磁盘文件。"""
        self.resources.close()
