"""卡券商品关联服务，将当前用户权限传入公共匹配器后统一提交事务。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import or_, select

from common.db.query_conditions import not_deleted
from common.models.card_item_relation import CardItemRelation
from common.services.card_access import CardAccess
from common.services.card_matcher import CardMatcher
from common.services.distribution_policy import is_distribution_enabled


class CardRelationMixin:
    """提供关联查询和管理方法，由 CardService 统一持有数据库会话。"""

    async def _require_distribution_relations_enabled(self, user_id: int, *, item_ids=None, card_id=None) -> None:
        """当请求会改动现有或新增代销关联时，要求分销总开关开启。"""
        statement = select(CardItemRelation.id).where(
            CardItemRelation.user_id == user_id,
            not_deleted(CardItemRelation),
            or_(
                CardItemRelation.source.in_(("dock_l1", "dock_l2")),
                (CardItemRelation.source.is_(None) & (CardItemRelation.dock_record_id != 0)),
                CardItemRelation.dock_record_id.is_not(None) & (CardItemRelation.dock_record_id != 0),
            ),
        )
        if item_ids is not None:
            statement = statement.where(CardItemRelation.item_id.in_(item_ids))
        if card_id is not None:
            statement = statement.where(CardItemRelation.card_id == card_id)
        statement = statement.order_by(CardItemRelation.id).with_for_update()
        has_distribution_binding = await self.session.scalar(statement) is not None
        if has_distribution_binding and not await is_distribution_enabled(self.session, lock=True):
            raise ValueError("允许分销已关闭，不能修改或删除分销商品关联")

    async def get_cards_by_item_id(self, user_id: int | None, item_id: str) -> List[Dict[str, Any]]:
        """获取指定商品关联的所有卡券列表（管理展示用，不过滤启用状态和规格）
        
        Args:
            user_id: 用户ID，None表示查询所有用户（管理员）
            item_id: 商品ID
        """
        matcher = CardMatcher(self.session)
        return await matcher.get_all_cards_by_item_id(item_id, user_id)

    async def get_cards_by_item_id_and_spec(
        self,
        item_id: str,
        spec_name: Optional[str] = None,
        spec_value: Optional[str] = None,
        *,
        user_id: int,
    ) -> List[Dict[str, Any]]:
        """根据商品ID和规格获取卡券列表（用于发货匹配，委托给CardMatcher）
        
        Args:
            item_id: 商品ID
            user_id: 实际订单或账号所属用户ID
            spec_name: 规格名称（可选）
            spec_value: 规格值（可选）
            
        Returns:
            匹配的卡券列表
        """
        matcher = CardMatcher(self.session)
        return await matcher.get_cards_by_item_id(item_id, spec_name, spec_value, user_id=user_id)

    async def batch_clear_item_relations(self, item_ids: List[str], user_id: int) -> int:
        """批量清空商品的卡券关联关系（不删除卡券本身）
        
        Args:
            item_ids: 商品ID列表
            
        Returns:
            删除的关联记录总数
        """
        item_ids = await CardAccess(self.session).require_items(item_ids, user_id)
        await self._require_distribution_relations_enabled(user_id, item_ids=item_ids)
        matcher = CardMatcher(self.session)
        removed = await matcher.batch_delete_relations_by_item_ids(item_ids, user_id)
        await self.session.commit()
        return removed

    async def delete_card_item_relation(self, card_id: int, item_id: str, user_id: int) -> bool:
        """删除指定卡券与指定商品的关联关系
        
        Args:
            card_id: 卡券ID
            item_id: 商品ID
            
        Returns:
            是否成功删除
        """
        await self._require_distribution_relations_enabled(user_id, item_ids=[item_id], card_id=card_id)
        matcher = CardMatcher(self.session)
        success = await matcher.delete_relation_by_card_and_item(card_id, item_id, user_id)
        await self.session.commit()
        return success

    async def update_item_card_relations(
        self,
        item_id: str,
        user_id: int,
        card_relations: List[Dict[str, Any]],
    ) -> Dict[str, int]:
        """更新商品关联的卡券列表（先删旧关联再插新关联）
        
        Args:
            item_id: 商品ID
            user_id: 用户ID
            card_relations: 卡券关联列表，每个元素含 card_id, source, dock_record_id
            
        Returns:
            {"added": 新增数量, "removed": 删除数量}
        """
        access = CardAccess(self.session)
        requested = await access.require_cards([value.get("card_id") for value in card_relations or []], user_id)
        has_requested_distribution = any(
            value.get("source") in {"dock_l1", "dock_l2"}
            or value.get("dock_record_id") not in (None, 0)
            for value in (card_relations or [])
        )
        if any(value.get("source") not in (None, "own", "dock_l1", "dock_l2") for value in (card_relations or [])):
            raise ValueError("卡券来源无效")
        if has_requested_distribution and any(not card.is_dockable for card in requested):
            raise ValueError("当前卡券未开放对接，不能创建分销商品关联")

        existing_rows = (await self.session.execute(select(
            CardItemRelation.card_id, CardItemRelation.source, CardItemRelation.dock_record_id,
        ).where(
            CardItemRelation.item_id == item_id,
            CardItemRelation.user_id == user_id,
            not_deleted(CardItemRelation),
        ).order_by(CardItemRelation.id).with_for_update())).all()
        existing_distribution = {
            (row.card_id, row.source or "own", row.dock_record_id or 0)
            for row in existing_rows
            if row.source in {"dock_l1", "dock_l2"} or bool(row.dock_record_id)
        }
        requested_bindings = {
            (value.get("card_id"), value.get("source") or "own", value.get("dock_record_id") or 0)
            for value in (card_relations or [])
        }
        requested_distribution = {key for key in requested_bindings if key[1] in {"dock_l1", "dock_l2"} or key[2]}
        if (requested_distribution - existing_distribution or existing_distribution - requested_distribution):
            if not await is_distribution_enabled(self.session, lock=True):
                raise ValueError("允许分销已关闭，不能新增、更新或删除分销商品关联")
        matcher = CardMatcher(self.session)
        result = await matcher.update_item_card_relations(item_id, user_id, card_relations=card_relations)
        await self.session.commit()
        return result

    async def batch_bind_cards_to_items(
        self,
        user_id: int,
        card_ids: List[int],
        item_ids: List[str],
    ) -> Dict[str, int]:
        """批量绑定卡券到商品（通过关联表，不再复制卡券）
        
        Args:
            user_id: 用户ID
            card_ids: 卡券ID列表
            item_ids: 商品ID列表
            
        Returns:
            {"success_count": 成功数量, "fail_count": 失败数量}
        """
        matcher = CardMatcher(self.session)
        result = await matcher.batch_bind_cards_to_items(user_id, card_ids, item_ids)
        await self.session.commit()
        return result

    async def update_card_item_relations(
        self,
        card_id: int,
        user_id: int,
        item_ids: List[str],
    ) -> Dict[str, int]:
        """更新卡券的商品关联关系
        
        Args:
            card_id: 卡券ID
            user_id: 用户ID
            item_ids: 新的商品ID列表
            
        Returns:
            {"added": 新增数量, "removed": 删除数量}
        """
        await CardAccess(self.session).require_cards([card_id], user_id, lock=True)
        matcher = CardMatcher(self.session)
        result = await matcher.update_card_item_relations(card_id, user_id, item_ids)
        await self.session.commit()
        return result

    async def get_card_item_ids(self, card_id: int, user_id: int | None) -> List[str]:
        """获取卡券关联的商品ID列表
        
        Args:
            card_id: 卡券ID
            
        Returns:
            商品ID列表
        """
        matcher = CardMatcher(self.session)
        return await matcher.get_card_item_ids(card_id, user_id)
