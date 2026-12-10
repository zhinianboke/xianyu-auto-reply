"""
用户登录日志查询路由

功能：
1. 仅管理员可查询「用户登录日志」（返回全部用户的登录记录）
2. 支持按关键字、客户端 IP、登录方式、登录结果、时间范围筛选，后端分页
3. 与前端「日志管理 / 用户登录日志」页面对接
"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError

from app.api import deps
from app.services.user_login_log_service import UserLoginLogService
from common.db.error_messages import get_public_database_error_message
from common.models.user import User

router = APIRouter(tags=["用户登录日志"])


@router.get("/user-login-logs")
async def list_user_login_logs(
    _: Annotated[User, Depends(deps.get_current_admin_user)],
    service: Annotated[UserLoginLogService, Depends(deps.get_user_login_log_service)],
    limit: int = Query(20, ge=1, le=100, description="每页数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
    keyword: str | None = Query(default=None, description="关键字（登录账号，或数字时按用户ID匹配）"),
    client_ip: str | None = Query(default=None, description="客户端 IP（支持完整 IPv4/IPv6 或地址片段模糊查询）"),
    login_method: str | None = Query(
        default=None,
        description="登录方式 username_password/email_password/email_code",
    ),
    login_result: str | None = Query(default=None, description="登录结果 success/failure，空值表示全部结果"),
    start_date: str | None = Query(default=None, description="开始日期 YYYY-MM-DD"),
    end_date: str | None = Query(default=None, description="结束日期 YYYY-MM-DD"),
) -> dict:
    """分页查询用户登录日志（仅管理员，返回全部用户的记录）。

    保留原有分页字段，另返回登录结果字典 result_options；失败时返回业务错误码和提示。
    """
    try:
        items, total = await service.list_logs(
            keyword=keyword,
            client_ip=client_ip,
            login_method=login_method,
            login_result=login_result,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
        )
        result_options = await service.get_result_options()
        return {
            "success": True,
            "code": 200,
            "message": "操作成功",
            "data": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "result_options": result_options,
        }
    except (ValueError, SQLAlchemyError) as exc:
        logger.exception(
            "加载用户登录日志失败: "
            f"keyword={keyword}, client_ip={client_ip}, login_method={login_method}, "
            f"login_result={login_result}, start_date={start_date}, "
            f"end_date={end_date}, limit={limit}, offset={offset}, "
            f"error={type(exc).__name__}: {exc}"
        )
        message = (
            str(exc) if isinstance(exc, ValueError)
            else get_public_database_error_message(exc) or "加载用户登录日志失败，请稍后重试"
        )
        return {
            "success": False,
            "code": 40001,
            "message": message,
            "data": None,
            "total": 0,
            "limit": limit,
            "offset": offset,
        }
