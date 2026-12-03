"""
定时发布规则删除服务。

功能：在认证用户作用域内原子软删除单条或多条规则，保留关联账号、素材和历史记录。
"""
from __future__ import annotations

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.scheduled_publish_rule_access import (
    ScheduledPublishRuleValidationError,
)
from common.db.query_conditions import not_deleted
from common.models.scheduled_publish_rule import ScheduledPublishRule
from common.utils.time_utils import get_beijing_now_naive


class ScheduledPublishRuleDeleteService:
    """定时发布规则单条和批量软删除的统一入口。"""

    def __init__(self, session: AsyncSession):
        """初始化服务；参数 session 为当前请求的数据库会话。"""
        self.session = session

    async def delete_rules(self, owner_id: int | None, rule_ids: list[int]) -> dict[str, int]:
        """锁定并软删除全部指定规则，任一规则无权访问时整批拒绝。

        Args:
            owner_id: 认证权限模块解析的作用域；管理员为 None，其他用户为本人ID。
            rule_ids: 待删除的规则ID，重复ID只处理一次。
        Returns:
            实际软删除数量及去重后的请求数量。
        Raises:
            ScheduledPublishRuleValidationError: 请求无效、越权或数据库保存失败。
        """
        ids = list(dict.fromkeys(rule_ids))
        if not ids or len(ids) > 500 or any(type(value) is not int or value <= 0 for value in ids):
            raise ScheduledPublishRuleValidationError("请选择1至500条有效的定时发布规则")
        conditions = [ScheduledPublishRule.id.in_(ids), not_deleted(ScheduledPublishRule)]
        if owner_id is not None:
            conditions.append(ScheduledPublishRule.owner_id == owner_id)
        try:
            rows = (await self.session.execute(
                select(ScheduledPublishRule).where(*conditions)
                .order_by(ScheduledPublishRule.id.asc()).with_for_update()
            )).scalars().all()
            if len(rows) != len(ids):
                raise ScheduledPublishRuleValidationError(
                    "部分定时发布规则不存在、已删除或无权删除，请刷新后重试"
                )
            now = get_beijing_now_naive().replace(microsecond=0)
            for rule in rows:
                rule.is_deleted = True
                rule.is_enabled = False
                rule.updated_at = now
            await self.session.commit()
        except ScheduledPublishRuleValidationError:
            await self.session.rollback()
            raise
        except Exception as exc:
            logger.opt(exception=exc).error(
                "定时发布规则软删除失败: owner_scope={}, rule_ids={}", owner_id, ids
            )
            await self.session.rollback()
            raise ScheduledPublishRuleValidationError("定时发布规则删除失败，请稍后重试") from exc
        logger.info(
            "定时发布规则软删除成功: owner_scope={}, rule_ids={}, success_count={}",
            owner_id, ids, len(rows),
        )
        return {"success_count": len(rows), "total_count": len(ids)}
