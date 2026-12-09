"""登录会话凭证：令牌绑定当前密码哈希，改密后无需缓存即可撤销全部旧令牌。"""
from __future__ import annotations

import hashlib
import hmac
from typing import Any

from app.core.config import get_settings
from common.models.user import User


def login_session_claims(user: User) -> dict[str, str]:
    """为真实用户生成会话标记；返回不含密码或密码哈希的签发声明。"""
    content = f"login-session:v1:{user.id}:{user.password_hash}".encode()
    stamp = hmac.new(get_settings().jwt_secret_key.encode(), content, hashlib.sha256).hexdigest()
    return {"session_stamp": stamp}


def require_current_login_session(user: User, payload: dict[str, Any]) -> None:
    """校验声明与当前用户密码一致；旧版无标记令牌需重新登录，失败抛中文错误。"""
    stamp = payload.get("session_stamp")
    if (str(payload.get("sub")) != str(user.id) or not isinstance(stamp, str)
            or len(stamp) != 64 or not stamp.isascii()
            or not hmac.compare_digest(stamp, login_session_claims(user)["session_stamp"])):
        raise ValueError("登录会话已失效，请重新登录")
