"""HTTP通知渠道发送、响应业务状态校验与历史配置兼容。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Callable
from typing import Any, Dict
from urllib.parse import quote

import aiohttp
from loguru import logger

from common.utils.notification_retry import NOTIFICATION_TIMEOUT_SECONDS, retry_notification
from common.utils.time_utils import get_beijing_now_naive


async def _response_succeeded(response, channel: str, field: str, expected: object) -> bool:
    """检查HTTP和渠道业务码；无效JSON或缺失状态字段均按失败处理。"""
    try:
        payload = json.loads(await response.text())
    except (json.JSONDecodeError, UnicodeDecodeError, LookupError):
        payload = None
    ok = (
        response.status == 200 and isinstance(payload, dict)
        and type(payload.get(field)) is type(expected) and payload.get(field) == expected
    )
    if ok:
        logger.info("通知发送成功：channel={}", channel)
    else:
        code = payload.get(field) if isinstance(payload, dict) else None
        logger.error(
            "通知发送失败：channel={}，HTTP 状态={}，业务状态={}",
            channel, response.status, code if type(code) in (int, bool) else "缺失或格式不符",
        )
    return ok


async def _send_http_notification(
    method: str, url: str, data: dict, channel: str,
    field: str | None = None, expected: object = None, *, headers: dict | None = None,
    prepare_attempt: Callable[[str, dict], tuple[str, dict]] | None = None,
) -> bool:
    """发送 HTTP 通知，复用会话，按渠道既有判据确认成功并重试实际发送失败。"""
    timeout = aiohttp.ClientTimeout(total=NOTIFICATION_TIMEOUT_SECONDS, ceil_threshold=float("inf"))
    async with aiohttp.ClientSession(timeout=timeout) as session:
        # 新版 aiohttp 默认对 PUT 等幂等方法补发一次断开的连接；统一由外层计数。
        if hasattr(session, "_retry_connection"):
            session._retry_connection = False

        async def send_once() -> bool:
            """执行单次请求并读取结果；无效地址由外层报告，不重复尝试。"""
            attempt_url, attempt_data = prepare_attempt(url, data) if prepare_attempt else (url, data)
            try:
                # 不自动跟随 30x，确保一次尝试只发送一次，也避免将渠道凭据转发到跳转地址。
                async with session.request(
                    method, attempt_url, json=attempt_data, headers=headers, allow_redirects=False,
                ) as response:
                    if 300 <= response.status < 400:
                        logger.error("通知地址发生重定向：渠道={}，HTTP 状态={}，请配置最终地址", channel, response.status)
                        raise ValueError("通知服务地址发生重定向，请配置最终地址")
                    if field is not None:
                        return await _response_succeeded(response, channel, field, expected)
                    if 200 <= response.status < 300:
                        logger.info("Webhook通知发送成功")
                        return True
                    logger.error("Webhook通知发送失败：method={}，HTTP 状态={}", method, response.status)
            except aiohttp.InvalidURL:
                raise ValueError("通知服务地址无效") from None
            except (aiohttp.ClientError, OSError, TimeoutError) as exc:
                logger.error("通知请求异常：渠道={}，方法={}，异常类型={}", channel, method, type(exc).__name__)
            return False

        return await retry_notification(channel, send_once)


async def send_dingtalk_notification(config_data: Dict[str, Any], message: str) -> bool:
    """发送钉钉通知
    
    Args:
        config_data: 配置数据，包含webhook_url和可选的secret
        message: 通知消息
        
    Returns:
        是否发送成功
    """
    try:
        webhook_url = config_data.get('webhook_url') or config_data.get('config', '')
        secret = config_data.get('secret', '')

        webhook_url = webhook_url.strip() if webhook_url else ''
        if not webhook_url:
            logger.warning("📱 钉钉通知配置为空")
            return False

        def prepare_attempt(url: str, payload: dict) -> tuple[str, dict]:
            """使用本次尝试时间生成钉钉签名，不累积上次请求参数。"""
            if not secret:
                return url, payload
            timestamp = str(round(time.time() * 1000))
            secret_enc = secret.encode('utf-8')
            string_to_sign = f'{timestamp}\n{secret}'
            string_to_sign_enc = string_to_sign.encode('utf-8')
            hmac_code = hmac.new(secret_enc, string_to_sign_enc, digestmod=hashlib.sha256).digest()
            sign = quote(base64.b64encode(hmac_code).decode('utf-8'), safe='')
            separator = '&' if '?' in url else '?'
            return f'{url}{separator}timestamp={timestamp}&sign={sign}', payload

        # 钉钉 Markdown 会合并普通单换行；补两个尾随空格以保留模板排版。
        normalized_message = str(message or "").replace("\r\n", "\n").replace("\r", "\n")
        markdown_message = "\n".join(
            line if not line or line.endswith("  ") else f"{line}  "
            for line in normalized_message.split("\n")
        )

        data = {
            "msgtype": "markdown",
            "markdown": {
                "title": "闲鱼自动回复通知",
                "text": markdown_message
            }
        }

        return await _send_http_notification("POST", webhook_url, data, "钉钉", "errcode", 0,
                                             prepare_attempt=prepare_attempt)

    except Exception as e:
        logger.error(f"📱 发送钉钉通知异常: {e}")
        return False


async def send_feishu_notification(config_data: Dict[str, Any], message: str) -> bool:
    """发送飞书通知
    
    Args:
        config_data: 配置数据，包含webhook_url和可选的secret
        message: 通知消息
        
    Returns:
        是否发送成功
    """
    try:
        webhook_url = config_data.get('webhook_url', '')
        secret = config_data.get('secret', '')

        if not webhook_url:
            logger.warning("📱 飞书通知 - Webhook URL配置为空")
            return False

        def prepare_attempt(url: str, payload: dict) -> tuple[str, dict]:
            """使用本次尝试时间生成飞书签名，不修改共享正文。"""
            timestamp = str(int(time.time()))
            payload = {**payload, "timestamp": timestamp}
            if not secret:
                return url, payload
            string_to_sign = f'{timestamp}\n{secret}'
            hmac_code = hmac.new(
                string_to_sign.encode('utf-8'),
                ''.encode('utf-8'),
                digestmod=hashlib.sha256
            ).digest()
            payload["sign"] = base64.b64encode(hmac_code).decode('utf-8')
            return url, payload

        data = {
            "msg_type": "text",
            "content": {"text": message},
        }
        return await _send_http_notification("POST", webhook_url, data, "飞书", "code", 0,
                                             prepare_attempt=prepare_attempt)

    except Exception as e:
        logger.error(f"📱 发送飞书通知异常: {e}")
        return False



async def send_bark_notification(config_data: Dict[str, Any], message: str) -> bool:
    """发送Bark通知"""
    try:
        server_url = config_data.get('server_url', 'https://api.day.app').rstrip('/')
        device_key = config_data.get('device_key', '')
        title = config_data.get('title', '闲鱼自动回复通知')
        sound = config_data.get('sound', 'default')
        icon = config_data.get('icon', '')
        group = config_data.get('group', 'xianyu')
        url = config_data.get('url', '')

        if not device_key:
            logger.warning("📱 Bark通知 - 设备密钥配置为空")
            return False

        api_url = f"{server_url}/push"
        data = {
            "device_key": device_key,
            "title": title,
            "body": message,
            "sound": sound,
            "group": group
        }
        if icon:
            data["icon"] = icon
        if url:
            data["url"] = url

        return await _send_http_notification("POST", api_url, data, "Bark", "code", 200)

    except Exception as e:
        logger.error(f"📱 发送Bark通知异常: {e}")
        return False


async def send_webhook_notification(config_data: Dict[str, Any], message: str) -> bool:
    """发送自定义Webhook；兼容对象/JSON字符串请求头及历史method字段。"""
    try:
        webhook_url = config_data.get("webhook_url", "")
        http_method = str(config_data.get("http_method") or config_data.get("method") or "POST").upper()
        if not webhook_url:
            raise ValueError("Webhook地址不能为空")
        if http_method not in ("POST", "PUT"):
            raise ValueError("Webhook请求方法只支持POST或PUT")
        raw_headers = config_data.get("headers", {})
        custom_headers = json.loads(raw_headers) if isinstance(raw_headers, str) and raw_headers.strip() else (raw_headers or {})
        if not isinstance(custom_headers, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in custom_headers.items()
        ):
            raise ValueError("Webhook请求头必须为字符串键值组成的JSON对象")
        headers = {"Content-Type": "application/json", **custom_headers}
        data = {
            "message": message,
            "timestamp": get_beijing_now_naive().strftime("%Y-%m-%d %H:%M:%S"),
            "source": "xianyu-auto-reply",
        }
        return await _send_http_notification(http_method, webhook_url, data, "Webhook", headers=headers)
    except Exception:
        logger.exception("Webhook通知发送异常")
        return False


async def send_wechat_notification(config_data: Dict[str, Any], message: str) -> bool:
    """发送微信通知"""
    try:
        webhook_url = config_data.get('webhook_url', '')
        if not webhook_url:
            logger.warning("📱 微信通知配置为空")
            return False

        data = {
            "msgtype": "text",
            "text": {"content": message}
        }

        return await _send_http_notification("POST", webhook_url, data, "企业微信", "errcode", 0)

    except Exception as e:
        logger.error(f"📱 发送微信通知异常: {e}")
        return False


async def send_pushplus_notification(config_data: Dict[str, Any], message: str) -> bool:
    """发送PushPlus通知

    Args:
        config_data: 配置数据，包含token，可选topic、template、title
        message: 通知消息

    Returns:
        是否发送成功
    """
    try:
        token = (config_data.get('token') or '').strip()
        if not token:
            logger.warning("📱 PushPlus通知 - token配置为空")
            return False

        title = config_data.get('title') or '闲鱼自动回复通知'
        template = config_data.get('template') or 'txt'
        topic = (config_data.get('topic') or '').strip()
        server_url = (config_data.get('server_url') or 'https://www.pushplus.plus').rstrip('/')

        api_url = f"{server_url}/send"
        data = {
            "token": token,
            "title": title,
            "content": message,
            "template": template,
        }
        if topic:
            data["topic"] = topic

        return await _send_http_notification("POST", api_url, data, "PushPlus", "code", 200)

    except Exception as e:
        logger.error(f"📱 发送PushPlus通知异常: {e}")
        return False


async def send_telegram_notification(config_data: Dict[str, Any], message: str) -> bool:
    """发送Telegram通知"""
    try:
        bot_token = config_data.get('bot_token', '')
        chat_id = config_data.get('chat_id', '')

        if not all([bot_token, chat_id]):
            logger.warning("📱 Telegram通知配置不完整")
            return False

        api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        data = {
            'chat_id': chat_id,
            'text': message,
        }

        return await _send_http_notification("POST", api_url, data, "Telegram", "ok", True)

    except Exception as e:
        logger.error(f"📱 发送Telegram通知异常: {e}")
        return False
