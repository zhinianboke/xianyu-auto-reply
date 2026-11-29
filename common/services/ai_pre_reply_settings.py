"""规范化账号的 AI 生成前确认消息配置，供网页和回复服务共用。"""

from __future__ import annotations

from typing import Any

DEFAULT_AI_PRE_REPLY_TEXT = "收到，稍等一下"
DEFAULT_AI_PRE_REPLY_COOLDOWN_MINUTES = 30
MAX_AI_PRE_REPLY_TEXT_LENGTH = 200
MAX_AI_PRE_REPLY_COOLDOWN_MINUTES = 1440


def read_ai_pre_reply_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """读取确认消息配置，为旧账号提供默认值并停用异常配置。"""
    text = settings.get("ai_pre_reply_text", DEFAULT_AI_PRE_REPLY_TEXT)
    cooldown = settings.get("ai_pre_reply_cooldown_minutes", DEFAULT_AI_PRE_REPLY_COOLDOWN_MINUTES)
    valid_text = isinstance(text, str) and 0 < len(text.strip()) <= MAX_AI_PRE_REPLY_TEXT_LENGTH
    valid_cooldown = type(cooldown) is int and 1 <= cooldown <= MAX_AI_PRE_REPLY_COOLDOWN_MINUTES
    return {
        "ai_pre_reply_enabled": settings.get("ai_pre_reply_enabled") is True and valid_text and valid_cooldown,
        "ai_pre_reply_text": text.strip() if valid_text else "",
        "ai_pre_reply_cooldown_minutes": cooldown if valid_cooldown else DEFAULT_AI_PRE_REPLY_COOLDOWN_MINUTES,
    }


def validate_ai_pre_reply_update(settings: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """合并并校验确认消息配置，未提交的字段沿用当前值。"""
    merged = read_ai_pre_reply_settings(settings)
    merged.update({key: changes[key] for key in merged if changes.get(key) is not None})
    text = merged["ai_pre_reply_text"].strip()
    if merged["ai_pre_reply_enabled"] and not text:
        raise ValueError("开启 AI 生成前确认消息时，确认文案不能为空")
    if len(text) > MAX_AI_PRE_REPLY_TEXT_LENGTH:
        raise ValueError(f"确认文案最多 {MAX_AI_PRE_REPLY_TEXT_LENGTH} 个字符")
    cooldown = merged["ai_pre_reply_cooldown_minutes"]
    if type(cooldown) is not int or not 1 <= cooldown <= MAX_AI_PRE_REPLY_COOLDOWN_MINUTES:
        raise ValueError(f"确认消息冷却时间须为 1 至 {MAX_AI_PRE_REPLY_COOLDOWN_MINUTES} 分钟")
    merged["ai_pre_reply_text"] = text
    return merged
