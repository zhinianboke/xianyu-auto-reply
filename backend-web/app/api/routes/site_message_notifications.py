"""个人站内信及管理员投递接口：统一中文响应，所有个人读写按接收用户隔离。"""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user, get_current_admin_user, get_db_session
from app.api.security_management_route import SecurityManagementRoute
from app.schemas.site_message_dispatch import SiteMessageBatchRequest
from app.schemas.site_message_notification import SiteMessageNotificationCreate
from app.services.site_message_dispatch_service import SiteMessageDispatchService
from app.services.site_message_notification_service import (
    SiteMessageNotificationService,
)
from common.models.user import User
from common.schemas.common import ApiResponse


class SiteMessageNotificationRoute(SecurityManagementRoute):
    """复用统一路由错误边界；未登录、参数错误及数据库故障均明确反馈。"""

    failure_message = "站内信服务暂不可用，请稍后重试"
    authentication_message = "请先登录后查看站内信"
    authorization_message = "当前账号无权执行此站内信操作"
    validation_message = "站内信参数不正确，请检查接收用户、模板、通知标识或分页条件"
    sanitized_failure_logging = True


router = APIRouter(tags=["站内信通知"], route_class=SiteMessageNotificationRoute)
ActiveUser = Annotated[User, Depends(get_current_active_user)]
Admin = Annotated[User, Depends(get_current_admin_user)]
Database = Annotated[AsyncSession, Depends(get_db_session)]


@router.get("/site-message-notifications/unread", response_model=ApiResponse)
async def unread_notifications(current_user: ActiveUser, db: Database):
    """返回当前认证用户真实未读数量；忽略客户端用户归属参数。"""
    count = await SiteMessageNotificationService(db).unread_count(current_user.id)
    return ApiResponse(success=True, message="未读站内信查询成功", data={"unread_count": count})


@router.get("/site-message-notifications", response_model=ApiResponse)
async def list_notifications(current_user: ActiveUser, db: Database, before: Annotated[UUID | None, Query()] = None):
    """当前用户每次读取10个标题；游标不能引用其他用户的通知。"""
    return await SiteMessageNotificationService(db).list_notifications(current_user.id, str(before) if before else None)


@router.get("/site-message-notifications/{notification_id}", response_model=ApiResponse)
async def notification_detail(notification_id: UUID, current_user: ActiveUser, db: Database):
    """读取本人的标题和正文，不提前消费未读状态。"""
    return await SiteMessageNotificationService(db).detail(current_user.id, str(notification_id))


@router.put("/site-message-notifications/{notification_id}/read", response_model=ApiResponse)
async def mark_notification_read(notification_id: UUID, current_user: ActiveUser, db: Database):
    """详情成功展示后确认本人的通知已读，重复调用不覆盖首次阅读时间。"""
    return await SiteMessageNotificationService(db).mark_read(current_user.id, str(notification_id))


@router.post("/admin/site-message-notifications", response_model=ApiResponse)
async def create_notification(data: SiteMessageNotificationCreate, current_user: Admin, db: Database):
    """管理员按真实接收用户投递一条站内信；普通用户不能伪造通知或发送人。"""
    return await SiteMessageNotificationService(db).create(data, current_user)


@router.get("/admin/site-message-notifications/recipients", response_model=ApiResponse)
async def list_recipients(
    current_user: Admin, db: Database,
    page: Annotated[int, Query(ge=1, le=2_147_483_647)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    keyword: Annotated[str, Query(max_length=200)] = "",
) -> ApiResponse:
    """管理员按关键字分页选择非删除的用户，普通用户无权查询候选。"""
    return await SiteMessageDispatchService(db).list_recipients(page, page_size, keyword)


@router.get("/admin/site-message-notifications/recipients/all", response_model=ApiResponse)
async def all_recipients(current_user: Admin, db: Database) -> ApiResponse:
    """仅管理员可跨页选择全部未删除用户；不应用分页或关键字，不执行投递。"""
    return await SiteMessageDispatchService(db).all_recipients()


@router.post("/admin/site-message-notifications/batch", response_model=ApiResponse)
async def send_site_message_batch(data: SiteMessageBatchRequest, current_user: Admin, db: Database) -> ApiResponse:
    """管理员将勾选的每个模板投递给每个选中的用户，整批成功或不写入。"""
    return await SiteMessageDispatchService(db).send(data, current_user)
