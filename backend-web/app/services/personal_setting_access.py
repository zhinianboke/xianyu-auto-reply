"""个人设置写入权限：校验键名并阻止通用接口写入受保护字段。"""
from __future__ import annotations

import re

from common.services.remote_token_api import (
    TOKEN_REMOTE_SECRET_KEY_SETTING_KEY,
    TOKEN_REMOTE_URL_SETTING_KEY,
)


def validate_personal_setting_write_key(key: str) -> str:
    """返回规范键名；非法键、余额和专用 Token 配置均抛出中文错误。

    Args:
        key: 通用个人设置 PUT/DELETE 的路径键名。
    Returns:
        小写 ASCII 配置键，避免权限校验与 MySQL 忽略大小写的查询不一致。
    """
    normalized = key.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.]{1,120}", normalized, flags=re.ASCII):
        # 不接受重音字母等可在 MySQL 不区分重音排序规则下匹配受保护键的变体。
        raise ValueError("设置键只能包含英文字母、数字、下划线和小数点，长度不超过120位")
    if normalized == "balance":
        raise ValueError("余额只能通过管理员调整或充值结算更新，禁止通过个人设置修改或删除")
    if normalized in {TOKEN_REMOTE_URL_SETTING_KEY, TOKEN_REMOTE_SECRET_KEY_SETTING_KEY}:
        raise ValueError("Token远程配置需要通过个人设置中的专用保存功能修改")
    return normalized
