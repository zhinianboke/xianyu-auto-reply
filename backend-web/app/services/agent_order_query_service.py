"""代理订单列表：按授权范围、状态和订单号查询，统一统计和分页。"""
from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import Row, Select, func, select, true
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from common.db.retry import with_db_retry
from common.db.session_recovery import rollback_session
from common.models.agent_order import AGENT_PICKUP_ORDER_PREFIX, AgentOrder
from common.models.card import Card
from common.models.dock_record import DockRecord
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.auth_scope import resolve_owner_scope
from common.utils.time_utils import safe_isoformat

_MAX_ORDER_NO_LENGTH = 64
_MAX_SQL_OFFSET = (1 << 63) - 1


def _serialize_agent_order_common(
    order: AgentOrder,
    dock_name: str | None,
    card_name: str | None,
    *,
    extra_after_owner: dict | None = None,
    extra_at_end: dict | None = None,
) -> dict:
    """两个代理订单接口共用的字段序列化。

    为保持与原版返回 JSON 完全一致的字段顺序：
    - 通用前缀（id 到 owner_user_id）写在前面
    - ``extra_after_owner`` 紧跟 owner_user_id 之后（用于 upstream 的 dealer / upstream 信息）
    - 通用后缀（delivery_content / buyer_id / status / source / created_at）
    - ``extra_at_end`` 写在最末尾（用于 my 的 user_id / user_name）
    """
    item: dict = {
        "id": order.id,
        "order_no": order.order_no,
        "item_id": order.item_id,
        "card_id": order.card_id,
        "card_name": card_name,
        "dock_record_id": order.dock_record_id,
        "dock_name": dock_name,
        "dock_level": order.dock_level,
        "sale_price": order.sale_price,
        "dock_price": order.dock_price,
        "card_price": order.card_price or '0',
        "level2_cost": order.level2_cost or '0',
        "profit": order.profit,
        "fee_amount": order.fee_amount or '0',
        "fee_payer": order.fee_payer,
        "owner_user_id": order.owner_user_id,
    }
    if extra_after_owner:
        item.update(extra_after_owner)
    item["delivery_content"] = order.delivery_content
    item["buyer_id"] = order.buyer_id
    item["status"] = order.status
    item["source"] = resolve_agent_order_source(order.order_no)
    item["created_at"] = safe_isoformat(order.created_at)
    if extra_at_end:
        item.update(extra_at_end)
    return item


def resolve_agent_order_source(order_no: str | None) -> str:
    """根据订单号判断代理订单来源

    提货接口使用 PICKUP 前缀的虚拟订单号，其余为闲鱼订单发货产生。

    Returns:
        'pickup'-提货，'order'-闲鱼订单
    """
    if order_no and str(order_no).startswith(AGENT_PICKUP_ORDER_PREFIX):
        return 'pickup'
    return 'order'


class AgentOrderQueryService:
    """使用当前会话查询代理订单，不改变各列表原有的用户数据范围。"""

    def __init__(self, session: AsyncSession):
        """接收已认证请求的数据库会话。"""
        self.session = session

    async def list_orders(
        self,
        current_user: User,
        *,
        upstream: bool,
        page: int,
        page_size: int,
        status: str,
        order_no: str,
    ) -> ApiResponse:
        """按完整订单号和状态查询，返回兼容原结构的分页响应。

        Args:
            current_user: 服务端认证的有效用户。
            upstream: 为真时查询代理我的订单；否则查询自己作为分销商的订单。
            page: 从 1 起的页码。
            page_size: 每页条数。
            status: 原订单状态条件，空值不限。
            order_no: 完整订单号；去除首尾空白后为空时不筛选。
        Returns:
            查询结果、分页信息，或统一中文业务校验失败。
        """
        normalized = order_no.strip()
        if len(normalized) > _MAX_ORDER_NO_LENGTH:
            return ApiResponse(success=False, code=40001, message="订单号不能超过 64 个字符")

        owner_id, is_admin = resolve_owner_scope(current_user)
        conditions = []
        if not is_admin:
            scope_column = AgentOrder.upstream_user_id if upstream else AgentOrder.user_id
            conditions.append(scope_column == owner_id)
        if status:
            conditions.append(AgentOrder.status == status)
        if normalized:
            # 等值条件可用于订单号索引；额外按 UTF-8 字节比较，避免排序规则混淆大小写等字符。
            conditions.extend((
                AgentOrder.order_no == normalized,
                func.hex(AgentOrder.order_no) == normalized.encode("utf-8").hex().upper(),
            ))

        offset = (page - 1) * page_size
        count = select(func.count(AgentOrder.id).label("total")).where(*conditions)
        if offset > _MAX_SQL_OFFSET:
            # 该偏移超出数据库支持范围；只读取总数，不发送无效的分页 SQL。
            rows, total = [], (await self._read(count))[0][0]
        else:
            summary = count.subquery("agent_order_summary")
            page_orders = (
                select(AgentOrder)
                .where(*conditions)
                .order_by(AgentOrder.created_at.desc(), AgentOrder.id.desc())
                .offset(offset)
                .limit(page_size)
                .subquery("agent_order_page")
            )
            page_order = aliased(AgentOrder, page_orders)
            # 同一条 SQL 读取当前页与总数；空页仍由左连接返回统计结果。
            statement = (
                select(summary.c.total, page_order, DockRecord.dock_name, Card.name.label("card_name"))
                .select_from(summary)
                .outerjoin(page_orders, true())
                .outerjoin(DockRecord, DockRecord.id == page_order.dock_record_id)
                .outerjoin(Card, Card.id == page_order.card_id)
            )
            if upstream:
                dealer = User.__table__.alias("dealer_user")
                supplier = User.__table__.alias("upstream_user")
                statement = (
                    statement.add_columns(dealer.c.username, supplier.c.username)
                    .outerjoin(dealer, dealer.c.id == page_order.user_id)
                    .outerjoin(supplier, supplier.c.id == page_order.upstream_user_id)
                )
            else:
                statement = statement.add_columns(User.username).outerjoin(User, User.id == page_order.user_id)
            statement = statement.order_by(page_order.created_at.desc(), page_order.id.desc())
            rows = await self._read(statement)
            total = rows[0][0]

        items = []
        for _, order, dock_name, card_name, *names in rows:
            if order is None:
                continue
            if upstream:
                item = _serialize_agent_order_common(
                    order, dock_name, card_name,
                    extra_after_owner={
                        "dealer_user_id": order.user_id,
                        "dealer_name": names[0],
                        "upstream_user_id": order.upstream_user_id,
                        "upstream_name": names[1],
                    },
                )
            else:
                item = _serialize_agent_order_common(
                    order, dock_name, card_name,
                    extra_at_end={"user_id": order.user_id, "user_name": names[0]},
                )
            items.append(item)
        data = {
            "list": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        }
        # 仅在应用订单号条件时确认该值，即使无匹配也返回；未筛选时保留旧响应。
        if normalized:
            data["order_no"] = normalized
        return ApiResponse(success=True, message="查询成功", data=data)

    @with_db_retry()
    async def _read(self, statement: Select) -> Sequence[Row]:
        """执行分页或单独计数语句，读取完整结果；查询失败时先恢复当前会话。"""
        try:
            return (await self.session.execute(statement)).all()
        except (SQLAlchemyError, OSError):
            await rollback_session(self.session, operation="代理订单列表查询")
            raise
