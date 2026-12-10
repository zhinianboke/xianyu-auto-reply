"""为发货和提货统一校验 API 卡券配置、构造请求并读取卡券内容。"""
from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp
from loguru import logger
from yarl import URL

from common.utils.response_field import RESPONSE_FIELD_EMPTY_MESSAGE, extract_card_api_response_content

CardApiBody = dict[str, Any] | list[Any]
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


class CardApiError(RuntimeError):
    """API 卡券取卡失败，消息可用于发货或提货结果。"""


class CardApiConfigurationError(CardApiError):
    """API 卡券配置无效，调用方可在确认发货前终止。"""


@dataclass(frozen=True, slots=True)
class CardApiConfig:
    """已校验的独立请求参数；GET 使用查询参数，POST 使用 JSON 请求体。"""

    url: URL
    method: str
    timeout: float
    headers: list[tuple[str, str]]
    query: list[tuple[str, str]]
    body: CardApiBody | None
    response_field: str | None


def _parse_json(value: Any, label: str) -> Any:
    """解析历史 JSON 字符串，缺省或空白返回 None，其他已解析值原样返回。"""
    if not isinstance(value, str):
        return value
    if not value.strip():
        return None
    try:
        parsed = json.loads(value)
    except ValueError as exc:
        raise CardApiConfigurationError(f"API卡券{label}不是有效的 JSON") from exc
    if parsed is None:
        raise CardApiConfigurationError(f"API卡券{label}不能为 JSON null")
    return parsed


def _parse_headers(value: Any) -> list[tuple[str, str]]:
    """校验请求头对象或历史键值对数组，按原顺序返回并保留重复字段。"""
    headers = _parse_json(value, "请求头")
    if headers is None:
        return []
    if isinstance(headers, dict):
        pairs = headers.items()
    elif isinstance(headers, list):
        pairs = headers
    else:
        raise CardApiConfigurationError("API卡券请求头必须是 JSON 对象或键值对数组")
    result: list[tuple[str, str]] = []
    for pair in pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise CardApiConfigurationError("API卡券请求头数组的每一项必须包含字段名和字段值")
        key, item = pair
        if not isinstance(key, str) or not _HEADER_NAME.fullmatch(key):
            raise CardApiConfigurationError("API卡券请求头字段名无效")
        if not isinstance(item, str) or any(char in item for char in "\r\n\0"):
            raise CardApiConfigurationError(f"API卡券请求头 {key} 必须是无换行的字符串")
        result.append((key, item))
    return result


def _encode_query(value: Any) -> list[tuple[str, str]]:
    """将 GET 参数转换为查询项，列表值按重复参数发送。"""
    params = _parse_json(value, "请求参数")
    if params is None:
        return []
    if not isinstance(params, dict):
        raise CardApiConfigurationError("API卡券 GET 请求参数必须是 JSON 对象")
    result = []
    try:
        for key, item in params.items():
            if not isinstance(key, str):
                raise TypeError("查询参数名必须为字符串")
            for part in item if isinstance(item, list) else [item]:
                result.append((key, part if isinstance(part, str) else json.dumps(part, ensure_ascii=False, allow_nan=False)))
    except (TypeError, ValueError) as exc:
        raise CardApiConfigurationError("API卡券 GET 请求参数包含无效值") from exc
    return result


def _parse_body(value: Any) -> CardApiBody | None:
    """校验 POST JSON 对象或数组；仅缺省或空白配置返回 None。"""
    data = _parse_json(value, "请求体")
    if data is None:
        return None
    if not isinstance(data, (dict, list)):
        raise CardApiConfigurationError("API卡券 POST 请求体必须是 JSON 对象或数组")
    try:
        json.dumps(data, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CardApiConfigurationError("API卡券 POST 请求体包含无效 JSON 值") from exc
    return data


def parse_card_api_config(value: Any, *, default_timeout: float = 10) -> CardApiConfig:
    """校验卡券配置并返回 GET 查询或 POST 请求体所用参数；非法配置不发请求。"""
    config = _parse_json(value, "配置")
    if not isinstance(config, dict) or not config:
        raise CardApiConfigurationError("API卡券配置必须是非空 JSON 对象")
    raw_url = config.get("url")
    try:
        url = URL(raw_url.strip()) if isinstance(raw_url, str) else URL()
        if url.scheme not in {"http", "https"} or not url.host:
            raise ValueError("HTTP 地址无效")
    except ValueError as exc:
        raise CardApiConfigurationError("API卡券地址必须是有效的 HTTP 或 HTTPS 地址") from exc

    raw_method = config.get("method", "GET")
    method = raw_method.strip().upper() if isinstance(raw_method, str) else ""
    if method not in {"GET", "POST"}:
        raise CardApiConfigurationError("API卡券请求方法仅支持 GET 和 POST")
    raw_timeout = config.get("timeout")
    try:
        timeout = default_timeout if raw_timeout is None or raw_timeout == "" else float(raw_timeout)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CardApiConfigurationError("API卡券超时时间必须是有限正数") from exc
    if isinstance(raw_timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise CardApiConfigurationError("API卡券超时时间必须是有限正数")

    response_field = config.get("response_field")
    if response_field is None or response_field == "":
        response_field = config.get("responseField")
    if response_field is not None and not isinstance(response_field, str):
        raise CardApiConfigurationError("API卡券响应取值字段必须是字符串")
    headers = _parse_headers(config.get("headers"))
    if method == "GET":
        return CardApiConfig(url, method, timeout, headers, _encode_query(config.get("params")), None, response_field)

    body = _parse_body(config.get("body"))
    if body is None:
        body = _parse_body(config.get("params"))
    if not any(key.casefold() == "content-type" for key, _ in headers):
        headers.append(("Content-Type", "application/json"))
    return CardApiConfig(url, method, timeout, headers, [], {} if body is None else body, response_field)


async def request_api_card_content(
    config: CardApiConfig,
    *,
    render_body: Callable[[CardApiBody], Awaitable[CardApiBody]] | None = None,
    attempts: int = 4,
    allow_redirects: bool = True,
    before_request: Callable[[], Awaitable[None]] | None = None,
) -> str:
    """按配置请求真实卡券；可选授权回调在参数替换后、每次发送请求前执行。

    Returns:
        非空卡券内容；请求失败或缺少内容时抛出 CardApiError。
    """
    if attempts < 1:
        raise ValueError("API卡券请求次数必须大于零")
    body = config.body
    if render_body is not None and body:
        body = await render_body(body)
    method = config.method
    kwargs = {"params": config.query} if method == "GET" else {"json": body}
    timeout = aiohttp.ClientTimeout(total=config.timeout)
    for attempt in range(1, attempts + 1):
        if before_request is not None:
            await before_request()
        request = {"method": method, "url": str(config.url), "query": config.query, "headers": config.headers, "body": body}
        result = {"status": None, "headers": None, "body": None}
        try:
            logger.info("API卡券请求开始：attempt={} request={}", attempt, request)
            # 不与闲鱼账号复用会话，避免把平台 Cookie 发送给外部发卡接口。
            async with aiohttp.ClientSession(timeout=timeout) as client:
                async with client.request(
                    method, config.url, headers=config.headers, allow_redirects=allow_redirects, **kwargs,
                ) as response:
                    request.update(url=str(response.request_info.real_url), headers=list(response.request_info.headers.items()))
                    result.update(status=response.status, headers=list(response.headers.items()))
                    result["body"] = await response.text()
            status = result["status"]
            if 200 <= status < 300:
                content = extract_card_api_response_content(result["body"], config.response_field)
                if content == RESPONSE_FIELD_EMPTY_MESSAGE or not content.strip():
                    raise CardApiError("API卡券响应中没有取到有效卡券内容，请检查响应取值字段")
                logger.info("API卡券请求成功：status={} content_length={}", status, len(content))
                return content
            failure = CardApiError(f"API卡券取卡失败，第三方接口返回 HTTP {status}")
            retry = status >= 500 or status == 408
            logger.error("API卡券请求失败：attempt={} request={} response={}", attempt, request, result)
        except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
            message = "API卡券请求超时" if isinstance(exc, asyncio.TimeoutError) else "API卡券请求连接失败"
            failure = CardApiError(message)
            failure.__cause__ = exc
            retry = True
            logger.exception("API卡券网络请求失败：attempt={} request={} response={}", attempt, request, result)
        except Exception as exc:
            logger.exception("API卡券请求或响应处理失败：attempt={} request={} response={}", attempt, request, result)
            if isinstance(exc, CardApiError):
                raise
            raise CardApiError("API卡券请求或响应处理失败，请检查卡券配置") from exc
        if not retry or attempt == attempts:
            raise failure
        await asyncio.sleep(attempt * 2)
