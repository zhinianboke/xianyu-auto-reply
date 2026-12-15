"""校验和渲染通知正文与 Bark 聊天标题模板。"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from loguru import logger


TEMPLATE_CONFIG_KEYS = {
    "chat": "chat_template",
    "delivery": "delivery_template",
    "account": "account_template",
    "monitor": "monitor_template",
}

BARK_CHAT_TITLE_TEMPLATE_KEY = "bark_chat_title_template"
_BARK_CHAT_TITLE_VARIABLES = {"account_remark", "buyer_nick"}

TEMPLATE_VARIABLES = {
    "chat": {
        "account",
        "account_id",
        "account_remark",
        "buyer_nick",
        "buyer_id",
        "message",
        "item_id",
        "chat_id",
        "time",
    },
    "delivery": {
        "account",
        "account_id",
        "account_remark",
        "buyer_nick",
        "buyer_id",
        "message",
        "item_id",
        "chat_id",
        "time",
        "order_id",
        "amount",
        "quantity",
        "result",
    },
    "account": {
        "account",
        "account_id",
        "account_remark",
        "title",
        "notification_type",
        "detail",
        "chat_id",
        "verification_url",
        "verification_info",
        "time",
    },
    "monitor": {
        "task_name",
        "task_id",
        "keyword",
        "item_id",
        "title",
        "price",
        "area",
        "seller_nick",
        "seller_credit",
        "free_shipping",
        "tags",
        "item_url",
        "time",
    },
}

_PLACEHOLDER_RE = re.compile(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}")


def validate_notification_template(template: Any, template_type: str) -> str | None:
    """校验通知模板；返回错误说明，合法时返回 ``None``。"""
    if template_type not in TEMPLATE_CONFIG_KEYS:
        return f"不支持的通知模板类型: {template_type}"
    return _validate_template(template, TEMPLATE_VARIABLES[template_type])


def validate_bark_chat_title_template(template: Any) -> str | None:
    """校验 Bark 标题模板；空字符串表示启用默认动态标题。"""
    return _validate_template(template, _BARK_CHAT_TITLE_VARIABLES)


def _validate_template(template: Any, allowed_variables: set[str]) -> str | None:
    """校验模板类型、占位符格式和变量白名单，返回错误说明或 None。"""
    if not isinstance(template, str):
        return "模板必须是文本"

    matches = list(_PLACEHOLDER_RE.finditer(template))
    remaining = _PLACEHOLDER_RE.sub("", template)
    if "{{" in remaining or "}}" in remaining:
        return "占位符必须使用 {{variable}} 格式"

    unknown_variables = sorted({match.group(1) for match in matches} - allowed_variables)
    if unknown_variables:
        return f"不支持的占位符: {', '.join(unknown_variables)}"
    return None


def render_bark_chat_title(
    template: Any, account_remark: str, buyer_nick: str,
) -> str:
    """使用实际账号显示名和买家昵称渲染标题，缺失或无效时使用默认样式。"""
    default_title = f"{account_remark}-{buyer_nick}"
    if not isinstance(template, str) or not template.strip():
        return default_title
    error = validate_bark_chat_title_template(template)
    if error:
        logger.warning("Bark 聊天标题模板无效，已使用默认标题: {}", error)
        return default_title
    context = {"account_remark": account_remark, "buyer_nick": buyer_nick}
    return _substitute_placeholders(template, context).strip() or default_title


def validate_notification_templates(config_data: Mapping[str, Any] | None) -> str | None:
    """校验渠道配置中所有已填写的通知模板。"""
    if not config_data:
        return None

    template_labels = {
        "chat": "聊天消息",
        "delivery": "自动发货",
        "account": "账号异常",
        "monitor": "商品监控",
    }
    for template_type, config_key in TEMPLATE_CONFIG_KEYS.items():
        if config_key not in config_data or config_data[config_key] is None:
            continue

        validation_error = validate_notification_template(
            config_data[config_key],
            template_type,
        )
        if validation_error:
            return f"{template_labels[template_type]}模板无效：{validation_error}"
    return None


def render_notification_template(
    config_data: Mapping[str, Any] | None,
    template_type: str,
    context: Mapping[str, Any],
    default_message: str,
) -> str:
    """按渠道配置渲染模板；模板缺失或无效时回退系统默认正文。"""
    config_data = config_data or {}
    config_key = TEMPLATE_CONFIG_KEYS.get(template_type)
    template = config_data.get(config_key) if config_key else None

    if not isinstance(template, str) or not template.strip():
        return default_message

    validation_error = validate_notification_template(template, template_type)
    if validation_error:
        logger.warning("通知{}模板无效，已使用系统默认正文: {}", template_type, validation_error)
        return default_message

    return _substitute_placeholders(template, context)


def _substitute_placeholders(template: str, context: Mapping[str, Any]) -> str:
    """将已校验模板的变量替换为纯文本，保留字面反斜杠等字符。"""
    def replace_placeholder(match: re.Match[str]) -> str:
        value = context.get(match.group(1))
        return "未知" if value is None else str(value)

    return _PLACEHOLDER_RE.sub(replace_placeholder, template)
