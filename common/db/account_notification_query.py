"""账号通知绑定查询，供旧同步调用与异步发送复用。"""
from __future__ import annotations

from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.query_conditions import not_deleted
from common.models.message_notification import MessageNotification
from common.models.notification_channel import NotificationChannel
from common.models.xy_account import XYAccount
from common.services.notification_types import resolve_stored_notification_types
from common.utils.notification_config import parse_notification_config


async def query_account_notifications(
    session: AsyncSession, account_id: str, notify_type: str | None = None,
    *, expected_owner_id: int | None = None, require_active: bool = True,
) -> list[dict[str, Any]]:
    """查询启用渠道及适用订阅；指定归属时，默认还要求账号启用。"""
    stmt = select(MessageNotification, NotificationChannel).join(
        NotificationChannel, MessageNotification.channel_id == NotificationChannel.id,
    ).where(
        MessageNotification.account_identifier == account_id,
        not_deleted(MessageNotification),
        MessageNotification.owner_id == NotificationChannel.owner_id,
        NotificationChannel.enabled == 1,
        not_deleted(NotificationChannel),
    ).order_by(
        MessageNotification.channel_id, MessageNotification.enabled.desc(), MessageNotification.id.desc(),
    )
    if expected_owner_id is not None:
        stmt = stmt.join(XYAccount, XYAccount.id == MessageNotification.account_pk).where(
            XYAccount.account_id == account_id,
            XYAccount.owner_id == expected_owner_id,
            MessageNotification.owner_id == expected_owner_id,
        )
        if require_active:
            stmt = stmt.where(XYAccount.status == "active")

    notifications = []
    seen_binding_keys = set()
    for binding, channel in (await session.execute(stmt)).all():
        binding_key = (binding.owner_id, binding.account_pk, channel.id)
        if notify_type and not binding.enabled:
            continue
        subscribed = binding.notify_types
        allowed_types, subscription_fallback = resolve_stored_notification_types(subscribed)
        if subscription_fallback:
            logger.warning("通知绑定类型配置异常，已按全类型兼容：notification_id={}, raw={}", binding.id, subscribed)
        if notify_type:
            if notify_type not in allowed_types:
                continue
            try:
                cfg = parse_notification_config(channel.config_payload)
            except ValueError:
                logger.exception("通知渠道配置格式错误，跳过该渠道：channel_id={}", channel.id)
                continue
            raw = cfg.get("notify_types")
            channel_types, channel_fallback = resolve_stored_notification_types(raw)
            if channel_fallback:
                logger.warning("通知渠道类型配置异常，已按全类型兼容：channel_id={}, raw={}", channel.id, raw)
            if notify_type not in channel_types or binding_key in seen_binding_keys:
                continue
            seen_binding_keys.add(binding_key)
        notifications.append({
            "id": binding.id, "channel_id": channel.id, "enabled": binding.enabled,
            "notify_types": ",".join(allowed_types), "channel_name": channel.name,
            "channel_type": channel.channel_type, "channel_config": channel.config_payload,
        })
    return notifications
