"""静态挂载中的人脸截图保护：匿名地址拒绝，专用短期凭证通过后才发送文件。"""
from __future__ import annotations

from loguru import logger
from starlette.requests import HTTPConnection
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.types import Scope

from app.services.face_screenshot_access import authorize_face_screenshot
from common.db.session import async_session_maker


async def protected_face_screenshot_response(filename: str, scope: Scope) -> Response:
    """处理截图 GET/HEAD；拒绝统一 HTTP200 业务失败，禁止缓存及凭证随 Referer 外传。"""
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
    token = HTTPConnection(scope).query_params.get("token", "")
    try:
        if scope["method"] not in {"GET", "HEAD"} or not token:
            raise ValueError("截图访问凭证缺失或已失效，请重新获取截图")
        async with async_session_maker() as session:
            path = await authorize_face_screenshot(session, filename, token)
        return FileResponse(path, media_type="image/jpeg", headers=headers)
    except ValueError as exc:
        return JSONResponse({"success": False, "code": 40301, "message": str(exc), "data": None}, headers=headers)
    except Exception:  # noqa: BLE001 - 文件/数据库故障统一拒绝，记录堆栈而不泄露图片。
        logger.exception("人脸截图访问失败：filename={}", filename)
        return JSONResponse({"success": False, "code": 50001, "message": "截图暂不可用，请稍后重试", "data": None}, headers=headers)
