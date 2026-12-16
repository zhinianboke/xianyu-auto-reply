"""账号密码认证失败分类。"""

from __future__ import annotations


def password_login_failure_reason(message: str) -> str:
    """只把明确的账密错误归类为需要修改凭据。"""
    credential_errors = (
        "账密错误",
        "账号错误",
        "账号或密码错误",
        "密码错误",
        "密码不正确",
        "密码有误",
        "用户名或密码错误",
        "invalid credentials",
        "incorrect password",
    )
    normalized = message.lower()
    if any(error in normalized for error in credential_errors):
        return "invalid_credentials"
    return "authentication_failed"
