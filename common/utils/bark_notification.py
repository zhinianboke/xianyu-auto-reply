"""为已启用新样式的 Bark 聊天通知生成标题、默认正文、分组和图标。"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from loguru import logger

from common.utils.notification_template import BARK_CHAT_TITLE_TEMPLATE_KEY, render_bark_chat_title

DEFAULT_BARK_ICON_URL = (
    "https://is1-ssl.mzstatic.com/image/thumb/Purple221/v4/f5/01/e7/"
    "f501e794-30b4-c66c-2ec8-9730d5ebecf7/"
    "AppIcon-0-0-1x_U007epad-0-1-0-sRGB-85-220.png/512x512bb.jpg"
)


def prepare_bark_chat_notification(
    config: dict[str, Any], default_message: str, context: Mapping[str, Any],
) -> tuple[dict[str, Any], str]:
    """为本次发送派生配置，不修改存储配置；没有新字段的渠道沿用旧样式。"""
    title_template = config.get(BARK_CHAT_TITLE_TEMPLATE_KEY)
    if title_template is None:
        return config, default_message
    if not isinstance(title_template, str):
        logger.warning("Bark 聊天标题模板不是文本，沿用原通知样式")
        return config, default_message

    account_id = str(context.get("account_id") or "").strip()
    account_remark = str(context.get("_account_remark_raw", context.get("account_remark")) or "").strip()
    buyer_nick = str(context.get("buyer_nick") or "").strip() or "未知"
    title = render_bark_chat_title(title_template, account_remark or account_id or "未知账号", buyer_nick)
    group_prefix = str(config.get("group") or "").strip() or "闲鱼"
    icon = config.get("icon")
    derived = {
        **config,
        "title": title,
        "group": f"{group_prefix} · {account_id}" if account_id else group_prefix,
        "icon": icon.strip() if isinstance(icon, str) and icon.strip() else DEFAULT_BARK_ICON_URL,
    }
    return derived, f"消息: {context.get('message') or ''}\n时间: {context.get('time') or ''}"
