"""站内信通知服务：真实用户投递、用户隔离、10条游标分页及幂等已读。"""
from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loguru import logger
from sqlalchemy import func, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy.sql.selectable import Subquery

from app.schemas.site_message_notification import SiteMessageNotificationCreate
from app.services.login_session_service import AdminWriteAuthorization
from common.db.query_conditions import not_deleted
from common.db.shared_row_lock import lock_shared_read
from common.models.site_message_notification import SiteMessageNotification
from common.models.user import User, UserStatus
from common.schemas.common import ApiResponse
from common.utils.site_message_text import validate_site_message_text
from common.utils.time_utils import get_beijing_now_naive, safe_isoformat

SITE_MESSAGE_PAGE_SIZE = 10
_PAGE_FETCH_LIMIT = SITE_MESSAGE_PAGE_SIZE + 1


def site_message_recipient_condition():
    """单条、批量发送和候选列表共用非删除用户范围。"""
    return User.status != UserStatus.DELETED


def build_notification_values(owner_id: int, sender_id: int, title: str, content: str, now: datetime) -> dict:
    """生成一条独立未读通知的完整入库数据，保留已经校验的标题及正文。"""
    return {"id": str(uuid4()), "owner_id": owner_id, "sender_id": sender_id, "title": title,
            "content": content, "is_read": False, "is_deleted": False, "created_at": now, "updated_at": now}


class SiteMessageNotificationService:
    """接收统一请求会话；个人查询始终以认证用户ID过滤，不接受客户端归属。"""

    def __init__(self, session: AsyncSession):
        """参数为项目统一会话，无返回值，不新建引擎或连接池。"""
        self.session = session

    @staticmethod
    def _filters(user_id: int) -> list:
        """构建个人通知归属和软删除条件，所有个人查询复用。"""
        return [SiteMessageNotification.owner_id == user_id, not_deleted(SiteMessageNotification)]

    @classmethod
    def _item_filters(cls, user_id: int, notification_id: str) -> list:
        """通过主键定位单条通知，同时保留接收用户和软删除校验。"""
        return [*cls._filters(user_id), SiteMessageNotification.id == notification_id]

    async def unread_count(self, user_id: int) -> int:
        """返回该认证用户的真实未读数，未读按非空0/1数值查询。"""
        return int(await self.session.scalar(select(func.count()).select_from(SiteMessageNotification).where(
            *self._filters(user_id), SiteMessageNotification.is_read == 0,
        )) or 0)

    @staticmethod
    def _serialize(item: SiteMessageNotification, *, detail: bool = False) -> dict:
        """返回标题与状态，只有详情响应包含正文；正文按普通文本展示。"""
        data = {"id": item.id, "title": item.title, "is_read": bool(item.is_read),
                "created_at": safe_isoformat(item.created_at)}
        if detail:
            data["content"] = item.content
        return data

    @staticmethod
    def _dated_page_keys(filters: list, before_time: datetime, before_id: str) -> Subquery:
        """按联合索引读取同秒、较早和缺失时间三段键，再归并出全局前 11 条。"""
        notice = SiteMessageNotification
        timestamps = (
            (notice.created_at == before_time, notice.id < before_id),
            (notice.created_at < before_time,),
            (notice.created_at.is_(None),),
        )
        # 三段互斥，各段只读索引中的列且最多取 11 条；最终只为入选主键读取标题和状态。
        ranges = [
            select(
                select(notice.id, notice.created_at)
                .where(*filters, *conditions)
                .order_by(notice.created_at.desc(), notice.id.desc())
                .limit(_PAGE_FETCH_LIMIT)
                .subquery()
            )
            for conditions in timestamps
        ]
        candidates = union_all(*ranges).subquery()
        return (
            select(candidates)
            .order_by(candidates.c.created_at.desc(), candidates.c.id.desc())
            .limit(_PAGE_FETCH_LIMIT)
            .subquery()
        )

    async def list_notifications(self, user_id: int, before_id: str | None = None) -> ApiResponse:
        """每次读取10条，按创建时间和UUID倒序游标定位，新增通知不挤动后续页。"""
        notice = SiteMessageNotification
        filters = self._filters(user_id)
        headers = select(notice).options(
            load_only(notice.id, notice.title, notice.is_read, notice.created_at, raiseload=True),
        )
        page_keys = None
        if before_id:
            anchor = (await self.session.execute(select(notice.id, notice.created_at).where(
                *self._item_filters(user_id, before_id),
            ))).one_or_none()
            if anchor is None:
                return ApiResponse(success=False, code=40001, message="站内信分页位置已失效，请刷新列表")
            # MySQL 与 SQLite 按时间倒序均将 NULL 排在最后，历史记录不补造时间。
            if anchor.created_at is None:
                filters.extend((notice.created_at.is_(None), notice.id < anchor.id))
            else:
                page_keys = self._dated_page_keys(filters, anchor.created_at, anchor.id)
        if page_keys is not None:
            # 候选主键已在每段按接收用户和软删除过滤，回表仅按全局唯一主键匹配。
            statement = headers.join(page_keys, notice.id == page_keys.c.id).order_by(
                page_keys.c.created_at.desc(), page_keys.c.id.desc(),
            )
        else:
            statement = headers.where(*filters).order_by(notice.created_at.desc(), notice.id.desc()).limit(_PAGE_FETCH_LIMIT)
        records = (await self.session.scalars(statement)).all()
        items, has_more = records[:SITE_MESSAGE_PAGE_SIZE], len(records) > SITE_MESSAGE_PAGE_SIZE
        logger.info("站内信列表读取成功：user_id={} before_id={} count={} has_more={}", user_id, before_id, len(items), has_more)
        return ApiResponse(success=True, message="站内信加载成功", data={
            "items": [self._serialize(item) for item in items], "has_more": has_more,
            "next_cursor": items[-1].id if has_more else None,
        })

    async def detail(self, user_id: int, notification_id: str) -> ApiResponse:
        """读取个人站内信详情，不在GET中改已读；客户端完成展示后单独确认。"""
        item = await self.session.scalar(select(SiteMessageNotification).where(*self._item_filters(user_id, notification_id)))
        if item is None:
            return ApiResponse(success=False, code=40001, message="站内信不存在或无权查看")
        logger.info("站内信详情读取成功：user_id={} notification_id={}", user_id, notification_id)
        return ApiResponse(success=True, message="站内信详情加载成功", data=self._serialize(item, detail=True))

    async def mark_read(self, user_id: int, notification_id: str) -> ApiResponse:
        """幂等确认已读；首次阅读时间只写一次，原子条件更新避免并发覆盖。"""
        filters = self._item_filters(user_id, notification_id)
        existing_id = await self.session.scalar(select(SiteMessageNotification.id).where(*filters))
        if existing_id is None:
            return ApiResponse(success=False, code=40001, message="站内信不存在或无权查看")
        now = get_beijing_now_naive()
        try:
            await self.session.execute(update(SiteMessageNotification).where(
                *filters, SiteMessageNotification.is_read == 0,
            ).values(is_read=True, read_at=now, updated_at=now))
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            logger.exception("站内信已读保存失败：user_id={} notification_id={}", user_id, notification_id)
            raise
        logger.info("站内信已读确认成功：user_id={} notification_id={}", user_id, notification_id)
        return ApiResponse(success=True, message="站内信已标记为已读", data={"id": notification_id, "is_read": True})

    async def create(self, data: SiteMessageNotificationCreate, sender: User) -> ApiResponse:
        """事务内确认已认证发送者和真实接收人，保存独立正文快照，不自动重试发送。"""
        error = validate_site_message_text(data.title, data.content)
        if error:
            return ApiResponse(success=False, code=40001, message=f"站内信{error}")
        sender_id = await AdminWriteAuthorization(self.session, sender).lock_current()
        recipient = await self.session.scalar(lock_shared_read(select(User.id).where(
            User.id == data.recipient_id, site_message_recipient_condition(),
        ), self.session))
        if recipient is None:
            return ApiResponse(success=False, code=40001, message="通知用户不存在或已删除")
        now = get_beijing_now_naive()
        item = SiteMessageNotification(**build_notification_values(
            recipient, sender_id, data.title.strip(), data.content, now,
        ))
        self.session.add(item)
        result = self._serialize(item, detail=True)
        try:
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            logger.exception("站内信发送保存失败：sender_id={} recipient_id={}", sender_id, recipient)
            raise
        logger.info("站内信发送成功：sender_id={} recipient_id={} notification_id={}", sender_id, recipient, result["id"])
        return ApiResponse(success=True, message="站内信发送成功", data=result)
