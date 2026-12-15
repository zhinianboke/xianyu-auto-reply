"""管理员站内信批量投递：按选择写入未读快照，同一请求只保留一个批次。"""
from __future__ import annotations

import json
from hashlib import sha256
from itertools import islice, product
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from loguru import logger
from sqlalchemy import insert, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.schemas.site_message_dispatch import (
    MAX_SITE_MESSAGE_DELIVERIES,
    SiteMessageBatchRequest,
)
from app.services.login_session_service import AdminWriteAuthorization
from app.services.site_message_notification_service import (
    build_notification_values,
    site_message_recipient_condition,
)
from common.db.query_conditions import not_deleted
from common.db.shared_row_lock import lock_shared_read
from common.models.site_message_batch import SiteMessageBatch
from common.models.site_message_notification import SiteMessageNotification
from common.models.site_message_template import SiteMessageTemplate
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.pagination import execute_paginated_with_filters
from common.utils.site_message_text import validate_site_message_text
from common.utils.time_utils import get_beijing_now_naive

INSERT_CHUNK_SIZE = 250


class SiteMessageDispatchService:
    """使用统一请求会话；路由初次鉴权，写事务再校验当前管理员和所有来源数据。"""

    def __init__(self, session: AsyncSession):
        """接收统一数据库会话，不创建额外连接池。"""
        self.session = session

    @staticmethod
    def _recipient(user) -> dict:
        """序列化候选用户，分页和全部选择共用字符串主键以保留整数精度。"""
        return {"id": str(user.id), "username": user.username, "email": user.email}

    async def list_recipients(self, page: int, page_size: int, keyword: str) -> ApiResponse:
        """按用户名或邮箱字面包含搜索接收用户，仅返回选择弹窗需要的字段。"""
        filters = [site_message_recipient_condition()]
        if keyword := keyword.strip():
            filters.append(or_(User.username.icontains(keyword, autoescape=True),
                               User.email.icontains(keyword, autoescape=True)))
        rows, total = await execute_paginated_with_filters(
            self.session, User, filters=filters, order_by=[User.id.desc()],
            list_options=[load_only(User.id, User.username, User.email)], page=page, page_size=page_size,
        )
        return ApiResponse(success=True, message="接收用户查询成功", data={
            "items": [self._recipient(user) for user in rows],
            "total": total, "page": page, "page_size": page_size,
        })

    async def all_recipients(self) -> ApiResponse:
        """读取全部可接收用户的一致快照；超出既有发送上限时明确失败，不返回截断列表。"""
        rows = (await self.session.execute(select(User.id, User.username, User.email).where(
            site_message_recipient_condition(),
        ).order_by(User.id.desc()).limit(MAX_SITE_MESSAGE_DELIVERIES + 1))).all()
        if len(rows) > MAX_SITE_MESSAGE_DELIVERIES:
            return ApiResponse(success=False, code=40001,
                               message="可接收用户超过10000位，请通过查询和跨页勾选分批发送")
        return ApiResponse(success=True, message="全部接收用户查询成功", data={
            "items": [self._recipient(user) for user in rows],
            "total": len(rows),
        })

    async def _get_receipt(self, batch_id: str, sender_id: int) -> SiteMessageBatch | None:
        """仅读取该管理员的已提交回执；无记录时由本次事务占用批次。"""
        return await self.session.scalar(select(SiteMessageBatch).where(
            SiteMessageBatch.id == batch_id, SiteMessageBatch.owner_id == sender_id,
        ))

    @staticmethod
    def _sent(template_count: int, recipient_count: int) -> ApiResponse:
        """按同一已提交批次返回真实用户数、模板数和写入条数。"""
        count = template_count * recipient_count
        return ApiResponse(success=True, message=f"已向{recipient_count}位用户发送{count}条站内信", data={
            "template_count": template_count, "recipient_count": recipient_count, "sent_count": count,
        })

    async def send(self, data: SiteMessageBatchRequest, sender: User) -> ApiResponse:
        """校验全批选择，分块插入但只提交一次；同请求重试读取既有回执。"""
        template_ids = sorted({str(value) for value in data.template_ids})
        recipient_ids = sorted(set(data.recipient_ids))
        template_count, recipient_count = len(template_ids), len(recipient_ids)
        if template_count * recipient_count > MAX_SITE_MESSAGE_DELIVERIES:
            return ApiResponse(success=False, code=40001, message="一次最多发送10000条站内信，请分批发送")

        authorization = AdminWriteAuthorization(self.session, sender)
        sender_id = await authorization.lock_current()
        batch_id = str(uuid5(NAMESPACE_URL, f"xianyu:site-message:{sender_id}:{data.request_id}"))
        selection = sha256(json.dumps([template_ids, recipient_ids], separators=(",", ":")).encode("utf-8")).hexdigest()

        def replay(receipt: SiteMessageBatch) -> ApiResponse:
            """只有同一已发送选择可以复用回执，其他选择不能借用此批次。"""
            if receipt.selection_digest != selection:
                return ApiResponse(success=False, code=40901, message="该请求已用于另一批发送，请重新打开弹窗")
            return self._sent(template_count, recipient_count)

        try:
            saved = await self._get_receipt(batch_id, sender_id)
            if saved is not None:
                return replay(saved)
            now = get_beijing_now_naive()
            self.session.add(SiteMessageBatch(
                id=batch_id, owner_id=sender_id, selection_digest=selection, created_at=now,
            ))
            try:
                await self.session.flush()
            except IntegrityError:
                # 并发同批请求等待首个事务；回滚旧快照后核对已经提交的真实回执。
                await self.session.rollback()
                await authorization.lock_current()
                saved = await self._get_receipt(batch_id, sender_id)
                if saved is None:
                    raise
                return replay(saved)

            templates = list((await self.session.execute(lock_shared_read(select(
                SiteMessageTemplate.id, SiteMessageTemplate.title, SiteMessageTemplate.content,
            ).where(SiteMessageTemplate.id.in_(template_ids), not_deleted(SiteMessageTemplate))
                .order_by(SiteMessageTemplate.id), self.session))).all())
            if len(templates) != template_count:
                await self.session.rollback()
                return ApiResponse(success=False, code=40001, message="所选模板有不存在或已删除的记录，请重新查询后选择")
            if any(validate_site_message_text(template.title or "", template.content or "") for template in templates):
                await self.session.rollback()
                return ApiResponse(success=False, code=40001, message="所选模板有无效标题或正文，请修改模板后重试")

            recipients = list((await self.session.scalars(lock_shared_read(select(User.id)
                .where(User.id.in_(recipient_ids), site_message_recipient_condition()).order_by(User.id),
                self.session))).all())
            if len(recipients) != recipient_count:
                await self.session.rollback()
                return ApiResponse(success=False, code=40001, message="所选用户有不存在或已删除的记录，请重新查询后选择")

            rows = (build_notification_values(recipient, sender_id, template.title, template.content, now)
                    for recipient, template in product(recipients, templates))
            while chunk := list(islice(rows, INSERT_CHUNK_SIZE)):
                await self.session.execute(insert(SiteMessageNotification), chunk)
            await self.session.commit()
        except HTTPException:
            await self.session.rollback()
            raise
        except Exception:
            logger.exception("站内信批量发送失败：sender_id={} batch_id={}", sender_id, batch_id)
            await self.session.rollback()
            raise
        logger.info("站内信批量发送成功：sender_id={} batch_id={} templates={} recipients={} sent={}",
                    sender_id, batch_id, template_count, recipient_count, template_count * recipient_count)
        return self._sent(template_count, recipient_count)
