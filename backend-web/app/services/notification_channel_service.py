"""通知渠道的查询、配置校验与软删除服务。"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from loguru import logger

from common.models.notification_channel import NotificationChannel
from common.schemas.notification import NotificationChannelCreate, NotificationChannelUpdate
from common.utils.notification_template import (
    BARK_CHAT_TITLE_TEMPLATE_KEY,
    validate_bark_chat_title_template,
    validate_notification_templates,
)
from common.utils.notification_config import parse_notification_config
from common.services.notification_types import (
    NotificationTypeValueError,
    normalize_notification_types,
    resolve_stored_notification_types,
)
from common.db.query_conditions import not_deleted


class NotificationTemplateValidationError(ValueError):
    """Raised when a notification channel contains an invalid template."""


class NotificationTypeValidationError(ValueError):
    """通知事件类型配置不合法。"""


class NotificationConfigValidationError(ValueError):
    """通知渠道配置不是有效的JSON对象。"""


class NotificationChannelService:
    """Manage notification channels for a user."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_channels(self, owner_id: int) -> list[dict[str, Any]]:
        stmt = (
            select(NotificationChannel)
            .where(
                NotificationChannel.owner_id == owner_id,
                not_deleted(NotificationChannel),
            )
            .order_by(NotificationChannel.created_at.desc())
        )
        result = await self.session.execute(stmt)
        return [self._serialize(channel) for channel in result.scalars().all()]

    async def list_channel_page(self, owner_id: int, page: int, page_size: int) -> dict[str, Any]:
        """按所属用户分页读取渠道，返回分页信息及各类型总数。"""
        filters = (NotificationChannel.owner_id == owner_id, not_deleted(NotificationChannel))
        counts = (await self.session.execute(
            select(NotificationChannel.channel_type, func.count())
            .where(*filters).group_by(NotificationChannel.channel_type)
        )).all()
        total = sum(count for _, count in counts)
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        channels = (await self.session.execute(
            select(NotificationChannel).where(*filters)
            .order_by(NotificationChannel.created_at.desc(), NotificationChannel.id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        )).scalars().all()
        return {
            "items": [self._serialize(channel) for channel in channels],
            "total": total, "pages": pages, "page": page, "page_size": page_size,
            "type_counts": dict(counts),
        }

    async def create_channel(
        self,
        owner_id: int,
        payload: NotificationChannelCreate,
    ) -> dict[str, Any]:
        config = self._parse_config(payload.config)
        channel_type = payload.type.strip()
        self._validate_template_config(config, channel_type)
        self._validate_notify_types(config)
        channel = NotificationChannel(
            owner_id=owner_id,
            name=payload.name.strip(),
            channel_type=channel_type,
            config_payload=config,
            enabled=bool(payload.enabled),
        )
        self.session.add(channel)
        await self.session.commit()
        await self.session.refresh(channel)
        return self._serialize(channel)

    async def get_channel(self, owner_id: int, channel_id: int, *, for_update: bool = False) -> NotificationChannel | None:
        stmt = select(NotificationChannel).where(
            NotificationChannel.owner_id == owner_id,
            NotificationChannel.id == channel_id,
            not_deleted(NotificationChannel),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def update_channel(
        self,
        owner_id: int,
        channel_id: int,
        payload: NotificationChannelUpdate,
    ) -> dict[str, Any] | None:
        channel = await self.get_channel(owner_id, channel_id, for_update=True)
        if not channel:
            return None

        channel_type = payload.type.strip() if payload.type is not None else channel.channel_type
        config = None
        if payload.config is not None:
            config = self._parse_config(payload.config)
            preserve_bark_title = channel_type == channel.channel_type == "bark"
            self._preserve_omitted_config(config, channel.config_payload, channel_id, preserve_bark_title)
            self._validate_template_config(config, channel_type)
            self._validate_notify_types(config)
        elif channel_type == "bark" and channel.channel_type != "bark":
            try:
                stored_config = parse_notification_config(channel.config_payload)
            except ValueError as error:
                raise NotificationConfigValidationError(str(error)) from error
            self._validate_template_config(stored_config, channel_type)

        if payload.name is not None:
            channel.name = payload.name.strip()
        if payload.type is not None:
            channel.channel_type = channel_type
        if payload.config is not None:
            channel.config_payload = config
        if payload.enabled is not None:
            channel.enabled = bool(payload.enabled)

        self.session.add(channel)
        await self.session.commit()
        await self.session.refresh(channel)
        return self._serialize(channel)

    async def delete_channel(self, owner_id: int, channel_id: int) -> bool:
        channel = await self.get_channel(owner_id, channel_id, for_update=True)
        if not channel:
            return False
        channel.is_deleted = True
        channel.enabled = False
        self.session.add(channel)
        await self.session.commit()
        return True

    def _serialize(self, channel: NotificationChannel) -> dict[str, Any]:
        """返回可编辑的配置对象；有效旧字符串只在读取时解析，错误原文保留。"""
        try:
            config = parse_notification_config(channel.config_payload)
        except ValueError:
            logger.warning("通知渠道配置无法解析，返回原文供修复：channel_id={}", channel.id)
            config = channel.config_payload
        return {
            "id": channel.id,
            "name": channel.name,
            "type": channel.channel_type,
            "config": config,
            "enabled": channel.enabled,
            "created_at": channel.created_at,
            "updated_at": channel.updated_at,
        }

    def _parse_config(self, config: str | dict | None) -> dict | None:
        if config is None:
            return None
        if isinstance(config, dict):
            return dict(config)
        value = config.strip()
        if not value:
            return {}
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as error:
            raise NotificationConfigValidationError("渠道配置必须为有效的JSON对象") from error
        if not isinstance(parsed, dict):
            raise NotificationConfigValidationError("渠道配置必须为JSON对象，不能为数组、空值或普通文本")
        return parsed

    def _preserve_omitted_config(
        self, config: dict | None, previous_raw: Any, channel_id: int, preserve_bark_title: bool,
    ) -> None:
        """兼容整份保存配置的旧客户端，仅补回未提交的事件范围和 Bark 标题。"""
        if config is None:
            return
        keep_types = "notify_types" not in config
        keep_title = preserve_bark_title and BARK_CHAT_TITLE_TEMPLATE_KEY not in config
        if not (keep_types or keep_title):
            return
        try:
            previous = parse_notification_config(previous_raw)
        except ValueError:
            logger.warning("更新渠道时发现历史配置格式错误，以本次显式提交的配置修复：channel_id={}", channel_id)
            return
        if keep_types and "notify_types" in previous:
            config["notify_types"] = list(resolve_stored_notification_types(previous["notify_types"])[0])
        if keep_title and BARK_CHAT_TITLE_TEMPLATE_KEY in previous:
            config[BARK_CHAT_TITLE_TEMPLATE_KEY] = previous[BARK_CHAT_TITLE_TEMPLATE_KEY]

    def _validate_template_config(self, config: dict | None, channel_type: str) -> None:
        """校验渠道配置中的模板字段，避免无效模板入库。

        Args:
            config: 解析后的通知渠道配置。
            channel_type: 生效的通知渠道类型。
        Returns:
            校验成功时不返回内容；失败时抛出模板校验异常。
        """
        validation_error = validate_notification_templates(config)
        if validation_error:
            raise NotificationTemplateValidationError(validation_error)
        if channel_type == "bark" and config is not None:
            template = config.get(BARK_CHAT_TITLE_TEMPLATE_KEY)
            if template is not None:
                error = validate_bark_chat_title_template(template)
                if error:
                    raise NotificationTemplateValidationError(f"Bark 聊天标题模板无效：{error}")

    def _validate_notify_types(self, config: dict | None) -> None:
        """严格校验渠道级通知类型，新配置禁止写入未知值。

        Args:
            config: 解析后的通知渠道配置。
        Returns:
            校验成功时不返回内容。
        Raises:
            NotificationTypeValidationError: notify_types 格式错误、为空或包含未知值。
        """
        if not config or "notify_types" not in config:
            return
        try:
            config["notify_types"] = list(normalize_notification_types(config["notify_types"]))
        except NotificationTypeValueError as error:
            raise NotificationTypeValidationError(str(error)) from error

