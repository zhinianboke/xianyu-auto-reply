"""
用户登录日志服务

功能：
1. 记录系统用户登录本系统的每一次尝试与结果（成功 / 失败都写入），供登录接口调用
2. 用户登录日志分页查询（仅管理员使用，返回全部用户的登录记录）
3. 支持按关键字、客户端 IP、登录方式、登录结果、时间范围筛选

说明：
- 本服务只做追加与查询，不提供 UPDATE / DELETE
- 与「账号登录日志服务（AccountLoginLogService）」相互独立，勿混用
"""
from __future__ import annotations

from loguru import logger
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.session import async_session_maker
from common.db.session_recovery import rollback_session
from common.db.user_login_log_dictionary import (
    LOGIN_RESULT_FAILURE,
    LOGIN_RESULT_SUCCESS,
    USER_LOGIN_RESULT_DICTIONARY,
)
from common.models.data_dictionary import XYDataDictionary
from common.models.user_login_log import XYUserLoginLog
from common.utils.date_filters import date_range_conditions
from common.utils.pagination import execute_paginated_with_filters
from common.utils.time_utils import safe_isoformat

# 登录方式枚举（前端据此展示中文）
LOGIN_METHOD_USERNAME_PASSWORD = "username_password"  # 账号密码
LOGIN_METHOD_EMAIL_PASSWORD = "email_password"  # 邮箱密码
LOGIN_METHOD_EMAIL_CODE = "email_code"  # 邮箱验证码


class UserLoginLogService:
    """用户登录日志写入与查询服务。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def record(
        self,
        *,
        login_method: str,
        success: bool,
        owner_id: int | None = None,
        login_account: str | None = None,
        client_ip: str | None = None,
        result_message: str | None = None,
        strict: bool = False,
        isolated: bool = False,
        commit: bool = True,
    ) -> None:
        """写入一条用户登录日志（成功 / 失败都写）。

        写入失败时回滚并记录完整异常；认证入口使用 strict=True，
        由调用方明确提示审计失败，避免未写入日志却返回登录成功。

        Args:
            login_method: 登录方式（username_password/email_password/email_code）
            success: 是否登录成功
            owner_id: 对应用户 ID，无法找到用户时为 None
            login_account: 登录账号（用户名或邮箱）
            client_ip: 客户端 IP
            result_message: 结果说明（成功提示或失败原因）
            strict: 为 True 时记录失败继续抛出异常，认证入口不得返回虚假成功。
            isolated: 当前请求会话无法恢复时，从全局工厂获取独立会话写入审计。
            commit: 默认独立提交；为 False 时仅刷新，参与调用方的登录成功事务。
        Returns:
            None
        """
        if isolated and not commit:
            raise ValueError("独立登录日志会话必须提交，不能使用 commit=False")
        if isolated:
            async with async_session_maker() as audit_session:
                await UserLoginLogService(audit_session).record(
                    login_method=login_method, success=success, owner_id=owner_id,
                    login_account=login_account, client_ip=client_ip,
                    result_message=result_message, strict=strict,
                )
            return
        log = XYUserLoginLog(
            owner_id=owner_id,
            login_account=login_account,
            login_method=login_method,
            success=bool(success),
            client_ip=(client_ip or None),
            result_message=(result_message or None),
        )
        try:
            self.session.add(log)
            if commit:
                await self.session.commit()
            else:
                await self.session.flush()
        except Exception as exc:  # 回滚后记录完整异常，严格模式继续抛出
            logger.opt(exception=exc).error(
                "写入用户登录日志失败: "
                f"login_method={login_method}, success={success}, owner_id={owner_id}, "
                f"login_account={login_account}, client_ip={client_ip}, "
                f"result_message={result_message}, error={type(exc).__name__}: {exc}"
            )
            await rollback_session(self.session, operation="登录日志写入")
            if strict:
                raise

    async def list_logs(
        self,
        *,
        keyword: str | None = None,
        client_ip: str | None = None,
        login_method: str | None = None,
        login_result: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict], int]:
        """分页查询用户登录日志（返回全部用户的记录，供管理员查看）。

        Args:
            keyword: 关键字（匹配登录账号，或数字时匹配用户ID）
            client_ip: 客户端 IP 或地址片段（去除首尾空格后按字面包含匹配）
            login_method: 登录方式筛选
            login_result: 登录结果，success / failure；空值表示不筛选
            start_date: 开始日期（YYYY-MM-DD，含当天 00:00:00）
            end_date: 结束日期（YYYY-MM-DD，含当天全部时间）
            limit: 每页数量
            offset: 偏移量

        Returns:
            (日志列表[dict], 总数)
        """
        filters: list = []
        result = (login_result or "").strip()
        if result:
            if result not in (LOGIN_RESULT_SUCCESS, LOGIN_RESULT_FAILURE):
                raise ValueError("登录结果参数无效，只支持 success（成功）或 failure（失败）")
            filters.append(XYUserLoginLog.success == int(result == LOGIN_RESULT_SUCCESS))

        # 关键字：匹配登录账号；纯数字时同时匹配用户ID
        if keyword:
            kw = keyword.strip()
            if kw:
                conditions = [XYUserLoginLog.login_account.ilike(f"%{kw}%")]
                if kw.isdigit():
                    conditions.append(XYUserLoginLog.owner_id == int(kw))
                filters.append(or_(*conditions))

        ip_keyword = (client_ip or "").strip()
        if ip_keyword:
            # 参数化查询并转义 %/_，防止输入中的通配符扩大匹配范围。
            filters.append(XYUserLoginLog.client_ip.icontains(ip_keyword, autoescape=True))

        if login_method:
            filters.append(XYUserLoginLog.login_method == login_method)

        # 北京时间日期范围：校验后共同应用于列表和总数。
        filters.extend(date_range_conditions(XYUserLoginLog.created_at, start_date, end_date))

        logs, total = await execute_paginated_with_filters(
            self.session,
            XYUserLoginLog,
            filters=filters,
            order_by=[XYUserLoginLog.created_at.desc(), XYUserLoginLog.id.desc()],
            limit=limit,
            offset=offset,
        )

        items = [
            {
                "id": log.id,
                "owner_id": log.owner_id,
                "login_account": log.login_account,
                "login_method": log.login_method,
                "success": bool(log.success),
                "client_ip": log.client_ip,
                "result_message": log.result_message,
                "created_at": safe_isoformat(log.created_at),
            }
            for log in logs
        ]
        return items, total

    async def get_result_options(self) -> list[dict]:
        """读取登录结果中文字典；禁用项保留用于历史记录展示，不作为可选筛选项。

        Returns:
            包含 value、label、enabled 的有序选项；必需字典缺失时抛出中文错误。
        """
        result = await self.session.execute(
            select(XYDataDictionary)
            .where(
                XYDataDictionary.dict_type == USER_LOGIN_RESULT_DICTIONARY,
                XYDataDictionary.dict_value.in_((LOGIN_RESULT_SUCCESS, LOGIN_RESULT_FAILURE)),
            )
            .order_by(XYDataDictionary.sort_order.asc(), XYDataDictionary.id.asc())
        )
        options = [
            {"value": item.dict_value, "label": item.dict_label, "enabled": bool(item.enabled)}
            for item in result.scalars().all()
        ]
        if {item["value"] for item in options} != {LOGIN_RESULT_SUCCESS, LOGIN_RESULT_FAILURE}:
            raise ValueError("登录结果字典缺失，请通过 Backend-Web 启动自检补齐")
        return options

