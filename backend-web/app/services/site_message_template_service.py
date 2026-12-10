"""站内信模板服务：系统管理员共享模板，统一校验、分页、保存和软删除。"""
from __future__ import annotations

from uuid import uuid4

from loguru import logger
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.site_message_template import SiteMessageTemplateRequest
from app.services.login_session_service import AdminWriteAuthorization
from common.db.query_conditions import not_deleted
from common.models.site_message_template import SiteMessageTemplate
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.pagination import execute_paginated_with_filters
from common.utils.site_message_text import validate_site_message_text
from common.utils.time_utils import get_beijing_now_naive, safe_isoformat


class SiteMessageTemplateService:
    """由路由初次鉴权，写入时以同一请求会话锁定并复核管理员。"""

    def __init__(self, session: AsyncSession):
        """保存请求会话；参数为统一依赖提供的会话，无返回值。"""
        self.session = session

    @staticmethod
    def _validate(data: SiteMessageTemplateRequest) -> str | None:
        """按 Unicode 字符校验普通文本；返回中文错误或 None，不按 UTF-8 字节计数。"""
        error = validate_site_message_text(data.title, data.content)
        return f"模板{error}" if error else None

    @staticmethod
    def _serialize(item: SiteMessageTemplate) -> dict:
        """返回模板普通文本和北京时间；前端使用文本节点转义展示，禁止 HTML 渲染。"""
        return {
            "id": item.id, "title": item.title, "content": item.content,
            "created_at": safe_isoformat(item.created_at), "updated_at": safe_isoformat(item.updated_at),
        }

    async def list_templates(self, page: int, page_size: int, keyword: str = "") -> ApiResponse:
        """分页查询未删除系统模板，标题或正文命中关键字；空值保持原列表行为。"""
        filters = [not_deleted(SiteMessageTemplate)]
        if keyword := keyword.strip():
            filters.append(or_(SiteMessageTemplate.title.icontains(keyword, autoescape=True),
                               SiteMessageTemplate.content.icontains(keyword, autoescape=True)))
        items, total = await execute_paginated_with_filters(
            self.session, SiteMessageTemplate, filters=filters,
            order_by=[SiteMessageTemplate.created_at.desc(), SiteMessageTemplate.id.desc()],
            page=page, page_size=page_size,
        )
        logger.info("站内信模板查询成功：page={} page_size={} total={}", page, page_size, total)
        return ApiResponse(success=True, message="查询成功", data={
            "items": [self._serialize(item) for item in items], "total": total,
            "page": page, "page_size": page_size,
        })

    async def _get_template(self, template_id: str) -> SiteMessageTemplate | None:
        """按 UUID 锁定未删除模板，返回实体或 None；管理员可管理系统共享模板。"""
        result = await self.session.execute(select(SiteMessageTemplate).where(
            SiteMessageTemplate.id == template_id, not_deleted(SiteMessageTemplate),
        ).with_for_update())
        return result.scalar_one_or_none()

    async def _commit(self, operation: str, template_id: str) -> None:
        """提交模板变更，失败回滚并保留堆栈；不盲目重试可能已提交的副作用。"""
        try:
            await self.session.commit()
        except Exception:
            logger.exception("站内信模板提交失败：operation={} template_id={}", operation, template_id)
            await self.session.rollback()
            raise

    async def save_template(self, data: SiteMessageTemplateRequest, admin: User, template_id: str | None = None) -> ApiResponse:
        """用当前管理员权限新增或修改共享模板，返回实际保存结果。"""
        admin_id = await AdminWriteAuthorization(self.session, admin).lock_current()
        error = self._validate(data)
        if error:
            logger.warning("站内信模板校验失败：admin_id={} template_id={} reason={}", admin_id, template_id, error)
            return ApiResponse(success=False, code=40001, message=error)
        item = await self._get_template(template_id) if template_id else None
        if template_id and item is None:
            return ApiResponse(success=False, code=40001, message="模板不存在或已删除")
        now = get_beijing_now_naive()
        if item is None:
            item = SiteMessageTemplate(id=str(uuid4()), owner_id=admin_id, is_deleted=False, created_at=now)
            self.session.add(item)
        item.title, item.content, item.updated_at = data.title.strip(), data.content, now
        result = self._serialize(item)
        operation = "修改" if template_id else "新建"
        await self._commit(operation, item.id)
        logger.info("站内信模板{}成功：admin_id={} template_id={}", operation, admin_id, result["id"])
        return ApiResponse(success=True, message=f"模板{operation}成功", data=result)

    async def delete_template(self, template_id: str, admin: User) -> ApiResponse:
        """以当前管理员权限软删除指定模板，保留正文、归属及历史记录。"""
        admin_id = await AdminWriteAuthorization(self.session, admin).lock_current()
        item = await self._get_template(template_id)
        if item is None:
            return ApiResponse(success=False, code=40001, message="模板不存在或已删除")
        item.is_deleted, item.updated_at = True, get_beijing_now_naive()
        await self._commit("删除", template_id)
        logger.info("站内信模板软删除成功：admin_id={} template_id={}", admin_id, template_id)
        return ApiResponse(success=True, message="模板删除成功")
