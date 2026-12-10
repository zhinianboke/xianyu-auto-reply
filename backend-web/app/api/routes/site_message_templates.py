"""站内信模板管理员接口：全部入口独立鉴权，SQL 和业务校验统一在 service 层。"""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_admin_user, get_db_session
from app.api.security_management_route import SecurityManagementRoute
from app.schemas.site_message_template import SiteMessageTemplateRequest
from app.services.site_message_template_service import SiteMessageTemplateService
from common.models.user import User
from common.schemas.common import ApiResponse


class SiteMessageTemplateRoute(SecurityManagementRoute):
    """复用公共管理路由边界，全部异常和依赖拒绝返回 HTTP 200 中文响应。"""

    failure_message = "站内信模板服务暂不可用，请稍后重试"
    authentication_message = "请先登录后管理站内信模板"
    authorization_message = "仅管理员可管理站内信模板"
    validation_message = "模板参数不正确，请检查标题、正文、模板标识或查询条件"
    sanitized_failure_logging = True


router = APIRouter(prefix="/admin/site-message-templates", tags=["站内信模板"], route_class=SiteMessageTemplateRoute)
Admin = Annotated[User, Depends(get_current_admin_user)]
Database = Annotated[AsyncSession, Depends(get_db_session)]


@router.get("", response_model=ApiResponse)
async def list_templates(
    current_user: Admin, db: Database,
    page: Annotated[int, Query(ge=1, le=2_147_483_647)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    keyword: Annotated[str, Query(max_length=200)] = "",
):
    """管理员分页查询系统模板，可在标题和正文中按字面包含搜索。"""
    return await SiteMessageTemplateService(db).list_templates(page, page_size, keyword)


@router.post("", response_model=ApiResponse)
async def create_template(
    data: SiteMessageTemplateRequest, current_user: Admin, db: Database,
):
    """管理员新建模板；归属取已认证管理员，不接收客户端用户 ID。"""
    return await SiteMessageTemplateService(db).save_template(data, current_user)


@router.put("/{template_id}", response_model=ApiResponse)
async def update_template(
    template_id: UUID, data: SiteMessageTemplateRequest, current_user: Admin, db: Database,
):
    """管理员修改指定系统模板；参数为 UUID 和完整标题/正文，返回统一响应。"""
    return await SiteMessageTemplateService(db).save_template(data, current_user, str(template_id))


@router.delete("/{template_id}", response_model=ApiResponse)
async def delete_template(
    template_id: UUID, current_user: Admin, db: Database,
):
    """管理员软删除指定模板；保留数据库原记录，返回统一响应。"""
    return await SiteMessageTemplateService(db).delete_template(str(template_id), current_user)
