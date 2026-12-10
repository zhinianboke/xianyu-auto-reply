"""站内信及模板共用的普通文本校验，不改变正文原文、换行或字数语义。"""
from __future__ import annotations


def validate_site_message_text(title: str, content: str) -> str | None:
    """校验标题/正文的空白、Unicode字数和无效字符；返回中文原因或None。"""
    if not title.strip():
        return "标题不能为空"
    if len(title.strip()) > 200:
        return "标题最多200字"
    if not content.strip():
        return "正文不能为空"
    if len(content) > 2000:
        return "正文最多2000字"
    if any((ord(char) < 32 and char not in "\n\r\t") or 0xD800 <= ord(char) <= 0xDFFF
           for char in title + content):
        return "内容包含无效字符"
    return None
