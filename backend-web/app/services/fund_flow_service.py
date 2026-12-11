"""
资金流水服务

提供资金流水的查询功能
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.retry import with_db_retry
from common.models.data_dictionary import XYDataDictionary
from common.models.fund_flow import (
    FUND_FLOW_SCENE_DICTIONARY,
    FUND_FLOW_SCENE_ITEMS,
    FUND_FLOW_TYPE_DICTIONARY,
    FUND_FLOW_TYPES,
    FundFlow,
    FundFlowScene,
)
from common.models.recharge_order import RechargeOrder
from common.models.user import User
from common.utils.pagination import build_pagination_response
from common.utils.time_utils import safe_isoformat

_RECHARGE_ORDER_TYPE = "recharge"
_RECHARGE_FLOW_DESCRIPTION = re.compile(r"余额充值（(?:支付宝当面付|码支付)）订单号[：:]\s*(\S{1,64})")


class FundFlowQueryError(ValueError):
    """可直接展示给用户的资金流水查询错误。"""


class FundFlowService:
    """资金流水服务类"""

    def __init__(self, session: AsyncSession):
        self.session = session

    @with_db_retry()
    async def get_user_fund_flows(
        self, user_id: int, page: int = 1, page_size: int = 20,
        flow_type: str = "", description: str = "", scene: str = "",
    ) -> dict[str, Any]:
        """按已授权的用户编号精确查询全部历史流水，复用已有分页条件。

        Args:
            user_id: 当前登录用户编号或管理员选中的真实用户编号。
            page: 从 1 开始的页码。
            page_size: 每页条数。
            flow_type: 可选的收支类型；空值查询全部类型。
            description: 可选的描述字面包含条件。
            scene: 可选的资金变动触发场景字典值。
        Returns:
            真实分页数据、收支与流水场景字典，以及每笔记录的字典中文名。
        """
        try:
            exists = (await self.session.execute(
                select(User.id).where(User.id == user_id)
            )).scalar_one_or_none()
            if exists is None:
                raise FundFlowQueryError("用户不存在")
            return await self.get_fund_flows_paginated(
                user_id=user_id, flow_type=flow_type, page=page,
                page_size=page_size, description=description, scene=scene,
                validate_flow_type=True,
            )
        except BaseException:
            # 连接失效时先回滚，统一重试装饰器不会复用失败事务。
            await self.session.rollback()
            raise

    async def _get_dictionaries(self) -> dict[str, Any]:
        """读取收支和场景中文字典，确保内置字典项已初始化。

        Returns:
            两类字典选项；缺项抛出可展示的业务错误。
        """
        rows = (await self.session.execute(select(XYDataDictionary).where(
            XYDataDictionary.dict_type.in_((FUND_FLOW_TYPE_DICTIONARY, FUND_FLOW_SCENE_DICTIONARY)),
        ).order_by(XYDataDictionary.sort_order, XYDataDictionary.id))).scalars().all()
        dictionaries = {"types": [], "scenes": []}
        for row in rows:
            key = "types" if row.dict_type == FUND_FLOW_TYPE_DICTIONARY else "scenes"
            dictionaries[key].append({"value": row.dict_value, "label": row.dict_label,
                                      "enabled": bool(row.enabled)})
        type_values = {item["value"] for item in dictionaries["types"]}
        scene_values = {item["value"] for item in dictionaries["scenes"]}
        if not set(FUND_FLOW_TYPES).issubset(type_values) or not {
            value for value, _ in FUND_FLOW_SCENE_ITEMS
        }.issubset(scene_values):
            raise FundFlowQueryError("资金流水字典未初始化，请更新并重启后端服务")
        return dictionaries

    async def get_fund_flows_paginated(
        self,
        user_id: int | None = None,
        flow_type: str = "",
        username: str = "",
        page: int = 1,
        page_size: int = 20,
        description: str = "",
        scene: str = "",
        *,
        validate_flow_type: bool = False,
    ) -> dict[str, Any]:
        """分页获取资金流水列表，附带用户名与充值订单的上游交易号。

        通过 LEFT JOIN 用户表取出每笔流水对应的用户名，避免用户被软删除后
        流水记录丢失。支持按描述模糊筛选，管理员还可按用户名筛选。

        Args:
            user_id: 用户ID，None表示查询所有（管理员）
            flow_type: 收支类型筛选（income/expense/fee），空字符串表示全部
            username: 用户名模糊筛选，空字符串表示不筛选
            page: 页码
            page_size: 每页数量
            description: 流水描述模糊筛选，空字符串表示不筛选
            scene: 流水触发场景精确筛选，空字符串表示全部
            validate_flow_type: 个人和指定用户查询要求收支类型在字典内；旧接口继续按原值查询

        Returns:
            分页数据字典
        """
        scene = scene.strip()
        dictionaries = await self._get_dictionaries()
        type_labels = {item["value"]: item["label"] for item in dictionaries["types"]}
        scene_labels = {item["value"]: item["label"] for item in dictionaries["scenes"]}
        if validate_flow_type and flow_type and flow_type not in type_labels:
            raise FundFlowQueryError("类型无效，请选择有效的收支类型")
        if scene and scene not in scene_labels:
            raise FundFlowQueryError("流水类型无效，请选择有效的流水类型")
        # 收集过滤条件，统一应用到 list 与 count 两条语句
        conditions: list = []
        if user_id is not None:
            conditions.append(FundFlow.user_id == user_id)
        if flow_type:
            conditions.append(FundFlow.type == flow_type)
        if scene == FundFlowScene.LEGACY.value:
            conditions.append((FundFlow.scene.is_(None)) | (FundFlow.scene == "") | (FundFlow.scene == scene))
        elif scene:
            conditions.append(FundFlow.scene == scene)
        if username:
            # 参数化模糊查询，防 SQL 注入
            conditions.append(User.username.like(f"%{username.strip()}%"))
        if description.strip():
            # autoescape 会转义用户输入中的 LIKE 通配符，同时保持参数化查询
            conditions.append(
                FundFlow.description.contains(description.strip(), autoescape=True)
            )

        # 订单ID在不同业务中可能重复，只关联同用户的余额充值流水与充值订单。
        list_stmt = select(FundFlow, User.username, RechargeOrder.trade_no).outerjoin(
            User, User.id == FundFlow.user_id
        ).outerjoin(
            RechargeOrder, and_(
                RechargeOrder.id == FundFlow.order_id,
                RechargeOrder.user_id == FundFlow.user_id,
                RechargeOrder.order_type == _RECHARGE_ORDER_TYPE,
                FundFlow.scene == FundFlowScene.RECHARGE.value,
                FundFlow.type == "income",
            ),
        )
        count_stmt = (
            select(func.count())
            .select_from(FundFlow)
            .outerjoin(User, User.id == FundFlow.user_id)
        )
        if conditions:
            list_stmt = list_stmt.where(*conditions)
            count_stmt = count_stmt.where(*conditions)

        # 按本次统计确定最后一页，避免旧页码超过最新总页数，也避免无效的超大偏移量。
        total = int((await self.session.execute(count_stmt)).scalar() or 0)
        last_page = max(1, (total + page_size - 1) // page_size)
        page = min(max(page, 1), last_page)
        list_stmt = (
            list_stmt.order_by(FundFlow.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        rows = (await self.session.execute(list_stmt)).all()
        legacy_trade_nos = await self._get_legacy_recharge_trade_nos(flow for flow, _, _ in rows)
        items = [
            self._flow_to_dict(flow, username, trade_no or legacy_trade_nos.get(flow.id))
            for flow, username, trade_no in rows
        ]
        for item in items:
            item["type_label"] = type_labels.get(item["type"], item["type"])
            item["scene_label"] = scene_labels.get(item["scene"], item["scene"])
        return {**build_pagination_response(items, total, page, page_size), **dictionaries}

    async def _get_legacy_recharge_trade_nos(self, flows: Iterable[FundFlow]) -> dict[int, str | None]:
        """按旧版充值描述查找缺少场景或关联订单 ID 的充值收入。

        Args:
            flows: 已分页的资金流水。
        Returns:
            通过同一用户和商户订单号确认关联的流水 ID 到上游交易号映射。
        """
        references: list[tuple[FundFlow, str]] = []
        for flow in flows:
            scene = flow.scene or FundFlowScene.LEGACY.value
            if flow.type != "income" or not (
                scene == FundFlowScene.LEGACY.value
                or (scene == FundFlowScene.RECHARGE.value and flow.order_id is None)
            ):
                continue
            # 旧版入账把商户订单号写在固定描述中，不把一般描述里提到的“充值”当作订单。
            match = _RECHARGE_FLOW_DESCRIPTION.fullmatch((flow.description or "").strip())
            if match:
                references.append((flow, match.group(1)))
        if not references:
            return {}

        rows = (await self.session.execute(select(
            RechargeOrder.id, RechargeOrder.user_id, RechargeOrder.order_no, RechargeOrder.trade_no,
        ).where(
            RechargeOrder.order_type == _RECHARGE_ORDER_TYPE,
            RechargeOrder.user_id.in_({flow.user_id for flow, _ in references}),
            RechargeOrder.order_no.in_({order_no for _, order_no in references}),
        ))).all()
        by_owner_and_number = {
            (user_id, order_no): (order_id, trade_no)
            for order_id, user_id, order_no, trade_no in rows
        }
        result: dict[int, str | None] = {}
        for flow, order_no in references:
            order = by_owner_and_number.get((flow.user_id, order_no))
            if order is not None and (flow.order_id is None or flow.order_id == order[0]):
                result[flow.id] = order[1]
        return result

    def _flow_to_dict(
        self, flow: FundFlow, username: str | None = None, trade_no: str | None = None,
    ) -> dict[str, Any]:
        """将资金流水记录转换为字典

        Args:
            flow: 资金流水 ORM 对象
            username: 关联的用户名（用户被删除时为 None）
            trade_no: 关联充值订单的上游交易号，其余为空
        Returns:
            资金流水字典
        """
        return {
            "id": flow.id,
            "user_id": flow.user_id,
            "username": username,
            "scene": flow.scene or FundFlowScene.LEGACY.value,
            "type": flow.type,
            "amount": flow.amount,
            "balance_before": flow.balance_before,
            "balance_after": flow.balance_after,
            "order_id": flow.order_id,
            "trade_no": trade_no,
            "dock_record_id": flow.dock_record_id,
            "description": flow.description,
            "created_at": safe_isoformat(flow.created_at),
        }
