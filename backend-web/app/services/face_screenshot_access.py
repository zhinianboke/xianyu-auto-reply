"""人脸截图私密访问：签名绑定文件、调用用户和当前密码，短期有效且禁止静态直读。"""
from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.login_session import login_session_claims
from app.core.paths import STATIC_ROOT
from app.core.security import create_access_token, decode_token
from app.services.login_session_service import load_login_session_user
from common.models.user import User, UserStatus
from common.models.xy_account import XYAccount
from common.utils.auth_scope import is_admin_user

FACE_TOKEN_TYPE = "face-screenshot"
FACE_URL_PREFIX = "/static/uploads/face/"
_SAFE_ACCOUNT = r'[^/\\:*?"<>|\[\]\x00-\x1f\x7f]{1,80}'
_ACCOUNT_ID = re.compile(_SAFE_ACCOUNT + r"\Z")
_FILENAME = re.compile(r"face_verify_(" + _SAFE_ACCOUNT + r")_[0-9]{8}_[0-9]{6}\.jpg\Z")


def validate_face_account_id(account_id: str) -> None:
    """验证账号文件标识，不允许路径、通配符或控制字符参与文件查找。"""
    if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
        raise ValueError("截图账号标识格式不正确")


def face_screenshot_path(filename: str) -> Path:
    """校验固定格式文件名和最终真实路径；目录穿越及链接到目录外的文件均拒绝。"""
    if not _FILENAME.fullmatch(filename):
        raise ValueError("截图文件名无效")
    directory = (STATIC_ROOT / "uploads" / "face").resolve()
    target = directory / filename
    if target.is_symlink() or target.resolve().parent != directory:
        raise ValueError("截图文件路径无效")
    return target


def list_face_screenshots(account_id: str) -> list[Path]:
    """列出完整账号标识精确匹配的真实截图，排除相似前缀、路径和符号链接。"""
    validate_face_account_id(account_id)
    directory = STATIC_ROOT / "uploads" / "face"
    if not directory.is_dir():
        return []
    files = []
    for candidate in directory.iterdir():
        match = _FILENAME.fullmatch(candidate.name)
        if match is None or match.group(1) != account_id:
            continue
        target = face_screenshot_path(candidate.name)
        if target.is_file():
            files.append(target)
    return files


def sign_face_screenshot_url(
    path: str, user: User, account_id: str, *, account_pk: int | None = None,
) -> str:
    """为已通过账号或浏览器会话归属检查的截图签发五分钟链接，保留原 path 字段。"""
    validate_face_account_id(account_id)
    if not isinstance(path, str) or not path.startswith(FACE_URL_PREFIX):
        raise ValueError("截图地址无效")
    filename = path.removeprefix(FACE_URL_PREFIX)
    match = _FILENAME.fullmatch(filename)
    if match is None or match.group(1) != account_id:
        raise ValueError("截图与登录账号不匹配")
    face_screenshot_path(filename)
    token = create_access_token({
        "sub": str(user.id), "type": FACE_TOKEN_TYPE, "filename": filename,
        "account_id": account_id, "account_pk": account_pk, **login_session_claims(user),
    }, expires_delta=timedelta(minutes=5))
    return f"{FACE_URL_PREFIX}{quote(filename, safe='')}?token={quote(token, safe='')}"


async def authorize_face_screenshot(
    session: AsyncSession, filename: str, token: str,
) -> Path:
    """校验专用签名、文件、用户状态及当前归属；任何失败都不返回文件内容。"""
    payload = decode_token(token)
    match = _FILENAME.fullmatch(filename)
    if (payload.get("type") != FACE_TOKEN_TYPE or payload.get("filename") != filename
            or match is None or payload.get("account_id") != match.group(1)):
        raise ValueError("截图访问凭证无效")
    user = await load_login_session_user(session, payload)
    if user.status != UserStatus.ACTIVE:
        raise ValueError("登录会话已失效")
    account_pk = payload.get("account_pk")
    if account_pk is not None:
        statement = select(XYAccount.id).where(
            XYAccount.id == account_pk, XYAccount.account_id == payload["account_id"],
        )
        if not is_admin_user(user):
            statement = statement.where(XYAccount.owner_id == user.id)
        if (await session.execute(statement)).scalar_one_or_none() is None:
            raise ValueError("无权查看该账号截图")
    else:
        # 新账号的浏览器登录可能尚未落库；之后归属他人时旧链接立即失效。
        account = (await session.execute(select(XYAccount).where(
            XYAccount.account_id == payload["account_id"],
        ))).scalar_one_or_none()
        if account is not None and not is_admin_user(user) and account.owner_id != user.id:
            raise ValueError("无权查看该账号截图")
    target = face_screenshot_path(filename)
    if not target.is_file():
        raise ValueError("截图不存在或已更新")
    return target
