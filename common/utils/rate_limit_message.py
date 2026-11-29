"""统一网页响应中使用的限流提示。"""
from __future__ import annotations

import re

_RATE_LIMIT_CODES = {"429", "FAIL_SYS_FLOW_LIMITED", "TOO_MANY_REQUESTS"}
_RATE_LIMIT_REASON = re.compile(
    r"FAIL_SYS_FLOW_LIMITED|TOO_MANY_REQUESTS|TOO MANY REQUESTS|"
    r"(?:请求|操作|验证码发送|发送)?过于频繁|请求频繁|请求频率过高|"
    r"(?:触发|达到|超过|超出)(?:请求)?(?:限流|频率限制)|(?:请求|操作)(?:被)?限流|(?:被|已)限流|"
    r"(?:(?:当前\s*IP|该邮箱|同一\s*IP|同一邮箱)\s*)?(?:\d+\s*小时内)?"
    r"(?:注册尝试|登录尝试|请求|验证码发送)次数已达(?:\d+\s*次|上限)?|"
    r"闲鱼发送回执返回状态码\s+429(?!\d)|(?<![A-Za-z0-9_])HTTP\s+429(?!\d)",
    re.IGNORECASE,
)
_RATE_LIMIT_DETAILS = re.compile(
    r"(?:请\s*)?稍后(?:再试|重试|重新请求)|"
    r"(?:请\s*)?(?:等待\s*)?[\d,]+(?:\.\d+)?\s*(?:毫秒|秒|分钟|小时|天)\s*"
    r"后(?:再试|再请求|重试|重新请求|解锁)|"
    r"(?:等待|还需等待)\s*[\d,]+(?:\.\d+)?\s*(?:毫秒|秒|分(?:钟)?|小时|天)(?:\s*\d+\s*秒)?|"
    r"(?:冷却(?:时长|时间)?|剩余等待(?:时间)?|解锁倒计时|频率阈值|统计窗口|请求次数|Retry-After)\s*"
    r"[:：]?\s*[\d,]+(?:\.\d+)?\s*(?:毫秒|秒|分钟|小时|天|次)?|"
    r"(?:(?:该|此)接口)?(?:每\s*)?(?:\d+\s*)?(?:秒|分钟|小时|天)(?:内)?\s*"
    r"(?:最多|仅允许)\s*(?:请求|发送)?\s*\d+\s*次|"
    r"\d+\s*次\s*/\s*(?:\d+\s*)?(?:秒|分钟|小时|天)",
    re.IGNORECASE,
)
_RATE_LIMIT_GENERIC_TEXT = re.compile(
    r"^(?:(?:闲鱼)?(?:商品详情|商品搜索|搜索)?(?:请求)?(?:失败|错误)|提货失败|错误|"
    r"流量限制|调用次数超限|请求次数超限|请求被限流|请求被限制|流量超限)$"
)
_RATE_LIMIT_MESSAGE = "请求过于频繁，请稍后重试"


def _remaining_error_reason(part: str) -> str:
    """移除单个失败说明中的限流表达，保留同句中的参数及其他真实错误。"""
    remaining = _RATE_LIMIT_REASON.sub("", part)
    remaining = _RATE_LIMIT_DETAILS.sub("", remaining)
    remaining = remaining.strip(" \t:：()（）[]【】")
    remaining = re.sub(r"^(?:并且|同时|以及|且|和)|(?:并且|同时|以及|且|和)$", "", remaining).strip()
    # mtop 业务码后的双冒号是限流说明前缀，不携带其他业务错误。
    remaining = remaining.strip(" \t:：()（）[]【】")
    return "" if _RATE_LIMIT_GENERIC_TEXT.fullmatch(remaining) else remaining


def normalize_rate_limit_message(message: str | None, status_code: int | str | None = None) -> str | None:
    """根据原始说明和业务码简化网页限流提示，保留混合说明中的其他失败原因。"""
    original = message or ""
    has_rate_limit_reason = bool(_RATE_LIMIT_REASON.search(original))
    if not has_rate_limit_reason and str(status_code or "").strip().upper() not in _RATE_LIMIT_CODES:
        return message

    normalized: list[str] = []
    for text in re.split(r"[；;，。\n]|(?<!\d),|,(?!\d)", original):
        part = text.strip()
        if _RATE_LIMIT_REASON.search(part):
            reason = _remaining_error_reason(part)
            if reason:
                normalized.append(reason)
        elif part and not _RATE_LIMIT_DETAILS.fullmatch(part.strip(" \t:：()（）[]【】")):
            normalized.append(part)

    if _RATE_LIMIT_MESSAGE not in normalized:
        normalized.append(_RATE_LIMIT_MESSAGE)
    return "；".join(dict.fromkeys(normalized))
