"""登录会话凭证：绑定密码哈希与会话版本，改密或退出后撤销全部旧令牌。"""
from __future__ import annotations

import hashlib
import hmac
from typing import Any

from app.core.config import get_settings
from common.models.user import User


def login_session_claims(user: User) -> dict[str, str]:
    """为真实用户生成会话标记；返回不含密码或密码哈希的签发声明。"""
    content = f"login-session:v1:{user.id}:{user.password_hash}".encode()
    if user.login_session_version:
        # 未退出的历史用户保留 v1 标记；轮换后访问、刷新及签名文件统一失效。
        content = f"login-session:v2:{user.id}:{user.password_hash}:{user.login_session_version}".encode()
    stamp = hmac.new(get_settings().jwt_secret_key.encode(), content, hashlib.sha256).hexdigest()
    return {"session_stamp": stamp}


def require_current_login_session(user: User, payload: dict[str, Any]) -> None:
    """校验声明与当前密码及会话版本一致；失效或无标记令牌抛中文错误。"""
    stamp = payload.get("session_stamp")
    if (str(payload.get("sub")) != str(user.id) or not isinstance(stamp, str)
            or len(stamp) != 64 or not stamp.isascii()
            or not hmac.compare_digest(stamp, login_session_claims(user)["session_stamp"])):
        raise ValueError("登录会话已失效，请重新登录")
