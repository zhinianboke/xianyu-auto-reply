"""退出登录接口错误边界：认证、数据库及提交失败统一返回真实中文业务失败。"""
from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from common.core.http_parameter_log import compact_json, exception_parameters
from common.db.error_messages import DATABASE_OPERATION_ERROR_MESSAGE, get_public_database_error_message
from common.schemas.common import ApiResponse
from common.services.auth_request_validation import AuthenticationAPIRoute


class LogoutAwareAuthRoute(AuthenticationAPIRoute):
    """只包装 logout；其他认证入口继续使用已有参数校验与审计流程。"""

    def get_route_handler(self):
        """返回退出错误处理器，不吞错、不回传 SQL 或令牌原文。"""
        original = super().get_route_handler()
        if self.path.rsplit("/", 1)[-1] != "logout":
            return original

        async def handler(request: Request):
            """执行退出请求；异常保留内部堆栈，对外返回 HTTP 200 失败响应。"""
            try:
                response = await original(request)
            except Exception as exc:
                database_message = get_public_database_error_message(exc)
                if isinstance(exc, SQLAlchemyError) and database_message is None:
                    database_message = DATABASE_OPERATION_ERROR_MESSAGE
                rejected = isinstance(exc, HTTPException) and exc.status_code == 401
                code, message = 50001, database_message or "退出登录失败，请稍后重试"
                if rejected:
                    code, message = 401, "登录状态已失效，请重新登录"
                # 诊断保留原始堆栈，不采集含凭证的 Python 局部变量。
                logger.log(
                    "WARNING" if rejected else "ERROR",
                    "退出登录失败：operation=撤销登录会话 path={} request_id={} exception={}",
                    request.url.path, getattr(request.state, "request_id", None),
                    compact_json(exception_parameters(exc)),
                )
                response = JSONResponse(status_code=200, content=ApiResponse(
                    success=False, code=code, message=message, data=None,
                ).model_dump())
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler
