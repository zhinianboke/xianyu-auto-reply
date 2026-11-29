"""查询自动回复与发货日志，并为网页序列化发送结果。"""

from __future__ import annotations

from datetime import datetime
import re

from sqlalchemy import func, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.auto_reply_stats_service import AutoReplyStatsService
from common.models.auto_reply_message_log import XYAutoReplyMessageLog
from common.utils.date_filters import date_filter_bounds
from common.utils.time_utils import safe_isoformat

_RATE_LIMIT_CODES = {"429", "FAIL_SYS_FLOW_LIMITED", "TOO_MANY_REQUESTS"}
_RATE_LIMIT_MARKERS = (
    "FAIL_SYS_FLOW_LIMITED", "TOO_MANY_REQUESTS", "TOO MANY REQUESTS", "过于频繁", "请求频繁",
    "闲鱼发送回执返回状态码 429",
)
_RATE_LIMIT_MESSAGE = "请求过于频繁，请稍后重试"


def _send_error_for_web(message: str | None, status_code: str | None = None) -> str | None:
    """在网页日志中简化限流说明，保留同一记录中的其它失败原因。"""
    if message:
        parts = re.split(r"[；;\n]", message)
        normalized = [
            _RATE_LIMIT_MESSAGE if any(marker in part.upper() for marker in _RATE_LIMIT_MARKERS) else part.strip()
            for part in parts
        ]
        if _RATE_LIMIT_MESSAGE in normalized:
            return "；".join(dict.fromkeys(part for part in normalized if part))
    if (status_code or "").upper() in _RATE_LIMIT_CODES:
        return _RATE_LIMIT_MESSAGE
    return message


class AutoReplyLogService:
    def __init__(self, session: AsyncSession):
        self.session = session

    @staticmethod
    def _serialize_log_row(row) -> dict:
        return {
            "id": row["id"],
            "owner_id": row["owner_id"],
            "owner_username": row["owner_username"],
            "account_pk": row["account_pk"],
            "account_id": row["account_id"],
            "account_name": row["account_name"],
            "chat_id": row["chat_id"],
            "item_id": row["item_id"],
            "item_title": row["item_title"],
            "order_no": row["order_no"],
            "source_message_id": row["source_message_id"],
            "sender_user_id": row["sender_user_id"],
            "sender_user_name": row["sender_user_name"],
            "source_message": row["source_message"],
            "source_message_time": safe_isoformat(row["source_message_time"]),
            "process_status": row["process_status"],
            "decision_reason": row["decision_reason"],
            "reply_strategy": row["reply_strategy"],
            "reply_mode": row["reply_mode"],
            "matched_keyword": row["matched_keyword"],
            "matched_rule_type": row["matched_rule_type"],
            "default_reply_scope": row["default_reply_scope"],
            "default_reply_once": bool(row["default_reply_once"]),
            "ai_model_name": row["ai_model_name"],
            "ai_provider_name": row["ai_provider_name"],
            "reply_text": row["reply_text"],
            "reply_image_url": row["reply_image_url"],
            "error_message": _send_error_for_web(row["error_message"]),
            "send_status": row["send_status"],
            "send_fail_reason": _send_error_for_web(row["send_fail_reason"]),
            "ai_pre_reply_text": row["ai_pre_reply_text"],
            "ai_pre_reply_status": row["ai_pre_reply_status"],
            "ai_pre_reply_message": _send_error_for_web(row["ai_pre_reply_message"], row["ai_pre_reply_code"]),
            "created_at": safe_isoformat(row["created_at"]),
            "updated_at": safe_isoformat(row["updated_at"]),
        }

    @staticmethod
    def _build_log_scope_conditions(
        *,
        owner_id: int | None = None,
        account_id: str | None = None,
        item_id: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list:
        """构建发货与前置确认共用的权限、账号、商品和时间条件。"""
        conditions = []
        if owner_id is not None:
            conditions.append(XYAutoReplyMessageLog.owner_id == owner_id)
        if account_id and account_id.strip():
            conditions.append(XYAutoReplyMessageLog.account_id == account_id.strip())
        if item_id and item_id.strip():
            conditions.append(XYAutoReplyMessageLog.item_id == item_id.strip())
        if start_time is not None:
            conditions.append(XYAutoReplyMessageLog.created_at >= start_time)
        if end_time is not None:
            conditions.append(XYAutoReplyMessageLog.created_at < end_time)
        return conditions

    def _parse_start_time(self, start_date: str | None) -> datetime | None:
        """复用公共日期边界；开始日期取当天零点，非法参数明确报错。"""
        return date_filter_bounds(start_date, None)[0]

    def _parse_end_time(self, end_date: str | None) -> datetime | None:
        """复用公共日期边界；结束日期取次日零点，非法参数明确报错。"""
        return date_filter_bounds(None, end_date)[1]

    async def list_logs(
        self,
        *,
        owner_id: int | None = None,
        account_id: str | None = None,
        item_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        matched_rule_type: str | None = None,
        send_status: str | None = None,
        message_type: str = "auto_reply",
        ai_pre_reply_only: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict], int]:
        start_time, end_time = date_filter_bounds(start_date, end_date)
        if start_time is not None and end_time is not None and start_time >= end_time:
            raise ValueError("开始日期不能大于结束日期")

        pre_reply_status = XYAutoReplyMessageLog.context_snapshot[("ai_pre_reply", "status")].as_string()
        status_field = XYAutoReplyMessageLog.send_status
        if message_type == "auto_delivery" or ai_pre_reply_only:
            conditions = self._build_log_scope_conditions(
                owner_id=owner_id,
                account_id=account_id,
                item_id=item_id,
                start_time=start_time,
                end_time=end_time,
            )
            if message_type == "auto_delivery":
                conditions.append(XYAutoReplyMessageLog.reply_strategy == "auto_delivery")
            else:
                status_field = pre_reply_status
                conditions.append(pre_reply_status.in_(("success", "failed", "timeout", "unknown")))
            branch_conditions = [conditions]
        else:
            branch_conditions = AutoReplyStatsService.build_success_reply_branch_conditions(
                owner_id=owner_id,
                account_ids=[account_id] if account_id else None,
                start_time=start_time,
                end_time=end_time,
            )

            # 商品 ID 精确筛选对自动回复的所有统计分支统一生效。
            if item_id and item_id.strip():
                branch_conditions = [
                    [*conds, XYAutoReplyMessageLog.item_id == item_id.strip()]
                    for conds in branch_conditions
                ]

            # 追加 matched_rule_type 筛选条件（仅自动回复支持规则类型筛选）
            if matched_rule_type:
                branch_conditions = [
                    [*conds, XYAutoReplyMessageLog.matched_rule_type == matched_rule_type]
                    for conds in branch_conditions
                ]

        # 前置确认模式按确认回执筛选，其余模式按原消息的发送结果筛选。
        if send_status and send_status.strip():
            branch_conditions = [
                [*conds, status_field == send_status.strip()]
                for conds in branch_conditions
            ]

        total = 0
        for current_conditions in branch_conditions:
            count_stmt = select(func.count()).select_from(XYAutoReplyMessageLog).where(*current_conditions)
            total += int((await self.session.execute(count_stmt)).scalar() or 0)

        page_source_subquery = union_all(
            *[
                select(
                    XYAutoReplyMessageLog.id.label("id"),
                    XYAutoReplyMessageLog.created_at.label("created_at"),
                ).where(*current_conditions)
                for current_conditions in branch_conditions
            ]
        ).subquery()

        page_ids_stmt = (
            select(page_source_subquery.c.id)
            .order_by(
                page_source_subquery.c.created_at.desc(),
                page_source_subquery.c.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        page_id_rows = (await self.session.execute(page_ids_stmt)).all()
        log_ids = [int(row[0]) for row in page_id_rows]
        if not log_ids:
            return [], int(total)

        stmt = (
            select(
                XYAutoReplyMessageLog.id.label("id"),
                XYAutoReplyMessageLog.owner_id.label("owner_id"),
                XYAutoReplyMessageLog.owner_username.label("owner_username"),
                XYAutoReplyMessageLog.account_pk.label("account_pk"),
                XYAutoReplyMessageLog.account_id.label("account_id"),
                XYAutoReplyMessageLog.account_name.label("account_name"),
                XYAutoReplyMessageLog.chat_id.label("chat_id"),
                XYAutoReplyMessageLog.item_id.label("item_id"),
                XYAutoReplyMessageLog.item_title.label("item_title"),
                XYAutoReplyMessageLog.order_no.label("order_no"),
                XYAutoReplyMessageLog.source_message_id.label("source_message_id"),
                XYAutoReplyMessageLog.sender_user_id.label("sender_user_id"),
                XYAutoReplyMessageLog.sender_user_name.label("sender_user_name"),
                XYAutoReplyMessageLog.source_message.label("source_message"),
                XYAutoReplyMessageLog.source_message_time.label("source_message_time"),
                XYAutoReplyMessageLog.process_status.label("process_status"),
                XYAutoReplyMessageLog.decision_reason.label("decision_reason"),
                XYAutoReplyMessageLog.reply_strategy.label("reply_strategy"),
                XYAutoReplyMessageLog.reply_mode.label("reply_mode"),
                XYAutoReplyMessageLog.matched_keyword.label("matched_keyword"),
                XYAutoReplyMessageLog.matched_rule_type.label("matched_rule_type"),
                XYAutoReplyMessageLog.default_reply_scope.label("default_reply_scope"),
                XYAutoReplyMessageLog.default_reply_once.label("default_reply_once"),
                XYAutoReplyMessageLog.ai_model_name.label("ai_model_name"),
                XYAutoReplyMessageLog.ai_provider_name.label("ai_provider_name"),
                XYAutoReplyMessageLog.reply_text.label("reply_text"),
                XYAutoReplyMessageLog.reply_image_url.label("reply_image_url"),
                XYAutoReplyMessageLog.error_message.label("error_message"),
                XYAutoReplyMessageLog.send_status.label("send_status"),
                XYAutoReplyMessageLog.send_fail_reason.label("send_fail_reason"),
                XYAutoReplyMessageLog.context_snapshot[("ai_pre_reply", "text")].as_string().label("ai_pre_reply_text"),
                pre_reply_status.label("ai_pre_reply_status"),
                XYAutoReplyMessageLog.context_snapshot[("ai_pre_reply", "message")].as_string().label("ai_pre_reply_message"),
                XYAutoReplyMessageLog.context_snapshot[("ai_pre_reply", "code")].as_string().label("ai_pre_reply_code"),
                XYAutoReplyMessageLog.created_at.label("created_at"),
                XYAutoReplyMessageLog.updated_at.label("updated_at"),
            )
            .where(XYAutoReplyMessageLog.id.in_(log_ids))
            .order_by(
                XYAutoReplyMessageLog.created_at.desc(),
                XYAutoReplyMessageLog.id.desc(),
            )
        )
        logs = (await self.session.execute(stmt)).mappings().all()

        items = [self._serialize_log_row(log) for log in logs]
        return items, int(total)
