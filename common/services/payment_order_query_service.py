"""管理员付款订单只读查询：共用充值订单表、北京时间边界、历史字典和后端分页。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from common.db.retry import with_db_retry
from common.models.data_dictionary import XYDataDictionary
from common.models.payment_order_dictionary import PAYMENT_ORDER_DICTIONARIES
from common.models.recharge_order import RechargeOrder
from common.models.user import User
from common.utils.date_filters import date_range_conditions
from common.utils.pagination import (
    build_pagination_response,
    execute_paginated_with_filters,
)
from common.utils.time_utils import get_beijing_now_naive, safe_isoformat

# 页码经过网页JSON与SQL OFFSET，统一限制在JavaScript安全整数范围内。
MAX_PAYMENT_QUERY_PAGE = 9007199254740991

FILTER_DICTIONARIES = {
    "order_type": "payment_order_type", "channel": "payment_channel",
    "pay_type": "zzcode_pay_type", "status": "payment_order_status",
}
ORDER_LIST_FIELDS = (
    RechargeOrder.id, RechargeOrder.order_no, RechargeOrder.user_id,
    RechargeOrder.amount, RechargeOrder.order_type, RechargeOrder.channel,
    RechargeOrder.pay_type, RechargeOrder.status, RechargeOrder.trade_no,
    RechargeOrder.unblock_username, RechargeOrder.unblock_email,
    RechargeOrder.created_at, RechargeOrder.paid_at,
)


def payment_order_conditions(
    *, start_date: str | None, end_date: str | None, keyword: str = "",
    order_type: str = "", channel: str = "", pay_type: str = "", status: str = "",
) -> list:
    """构建总数和分页共用条件；省略两日期时默认当天，显式空值不限制日期。

    Args:
        start_date/end_date: YYYY-MM-DD，结束日期包含整天；None 表示未提交。
        keyword: 订单号、交易号或真实用户信息的字面包含查询。
        order_type/channel/pay_type/status: 已在服务层校验的字典值，空值不筛选。
    Returns:
        参数化 ORM 条件列表，不对索引时间列使用日期函数。
    """
    if start_date is None and end_date is None:
        start_date = end_date = get_beijing_now_naive().date().isoformat()
    conditions = date_range_conditions(RechargeOrder.created_at, start_date, end_date)
    for field, value in {
        "order_type": order_type, "channel": channel, "pay_type": pay_type, "status": status,
    }.items():
        if value:
            conditions.append(getattr(RechargeOrder, field) == value)
    keyword = keyword.strip()
    if keyword:
        user_matches = select(User.id).where(or_(
            User.username.contains(keyword, autoescape=True),
            User.email.contains(keyword, autoescape=True),
        ))
        conditions.append(or_(
            RechargeOrder.order_no.contains(keyword, autoescape=True),
            RechargeOrder.trade_no.contains(keyword, autoescape=True),
            RechargeOrder.unblock_username.contains(keyword, autoescape=True),
            RechargeOrder.unblock_email.contains(keyword, autoescape=True),
            RechargeOrder.user_id.in_(user_matches),
        ))
    return conditions


class PaymentOrderQueryService:
    """只读取付款订单及字典；管理员身份由路由公共权限依赖校验。"""

    def __init__(self, session: AsyncSession):
        """接收请求独占会话；不创建引擎、会话工厂或执行结构初始化。"""
        self.session = session

    @with_db_retry()
    async def list_orders(
        self, *, page: int = 1, page_size: int = 20, start_date: str | None = None,
        end_date: str | None = None, keyword: str = "", order_type: str = "",
        channel: str = "", pay_type: str = "", status: str = "",
    ) -> dict[str, Any]:
        """按创建日期和可选条件分页返回真实订单、用户文本及数据库字典。

        Args:
            page/page_size: 从1开始的页码，每页10/20/50/100条。
            start_date/end_date: 北京时间日期范围，None/空值语义见公共条件方法。
            keyword/order_type/channel/pay_type/status: 关键字和支付字典筛选值。
        Returns:
            items、total、page、page_size、pages、dictionaries；不返回验签密钥等内部字段。
        """
        if page < 1 or page > MAX_PAYMENT_QUERY_PAGE:
            raise ValueError("页码超出支持范围，请重新选择页码")
        if page_size not in (10, 20, 50, 100):
            raise ValueError("分页参数不正确，每页条数仅支持10、20、50、100")
        try:
            dictionaries = await self._dictionaries()
            values = {"order_type": order_type.strip(), "channel": channel.strip(),
                      "pay_type": pay_type.strip(), "status": status.strip()}
            labels = {"order_type": "订单类型", "channel": "支付渠道",
                      "pay_type": "支付方式", "status": "支付状态"}
            for field, value in values.items():
                if value and value not in {item["value"] for item in dictionaries[FILTER_DICTIONARIES[field]]}:
                    raise ValueError(f"{labels[field]}无效，请选择有效的查询条件")
            conditions = payment_order_conditions(
                start_date=start_date, end_date=end_date, keyword=keyword, **values,
            )
            orders, total = await execute_paginated_with_filters(
                self.session, RechargeOrder, filters=conditions, page=page, page_size=page_size,
                order_by=(RechargeOrder.created_at.desc(), RechargeOrder.id.desc()),
                list_options=(load_only(*ORDER_LIST_FIELDS, raiseload=True),),
            )
            # 状态变化可能让当前页消失；刷新自动回到仍存在的末页，避免有总数却显示无结果。
            last_page = max(1, (total + page_size - 1) // page_size)
            if page > last_page:
                page = last_page
                orders, total = await execute_paginated_with_filters(
                    self.session, RechargeOrder, filters=conditions, page=page, page_size=page_size,
                    order_by=(RechargeOrder.created_at.desc(), RechargeOrder.id.desc()),
                    list_options=(load_only(*ORDER_LIST_FIELDS, raiseload=True),),
                )
            user_ids = {order.user_id for order in orders if order.user_id is not None}
            users = {}
            if user_ids:
                users = {row.id: row for row in (await self.session.execute(
                    select(User.id, User.username, User.email).where(User.id.in_(user_ids))
                )).all()}
            items = [self._serialize(order, users.get(order.user_id)) for order in orders]
            pagination = build_pagination_response(items, total, page, page_size)
            return {"items": pagination["list"], "total": total, "page": page,
                    "page_size": page_size, "pages": pagination["total_pages"],
                    "dictionaries": dictionaries}
        except BaseException:
            # 重试前回滚只读事务，失效会话不得携带失败状态进入下一次查询。
            await self.session.rollback()
            raise

    async def _dictionaries(self) -> dict[str, list[dict[str, Any]]]:
        """读取历史字典全部项；保留禁用项名称，不在请求期间补造或覆盖数据。"""
        rows = (await self.session.execute(select(XYDataDictionary).where(
            XYDataDictionary.dict_type.in_(PAYMENT_ORDER_DICTIONARIES),
        ).order_by(XYDataDictionary.sort_order, XYDataDictionary.id))).scalars().all()
        result = {key: [] for key in PAYMENT_ORDER_DICTIONARIES}
        for row in rows:
            result[row.dict_type].append({"value": row.dict_value, "label": row.dict_label,
                                          "enabled": bool(row.enabled)})
        for key, required in PAYMENT_ORDER_DICTIONARIES.items():
            if not set(required).issubset(item["value"] for item in result[key]):
                raise ValueError("付款订单数据字典未初始化完整，请更新并重启网页后端")
        return result

    @staticmethod
    def _serialize(order: RechargeOrder, user: Any) -> dict[str, Any]:
        """白名单序列化订单及真实用户信息；匿名解封保留提交快照，不展示数据库主键。"""
        return {
            "order_no": order.order_no, "trade_no": order.trade_no, "amount": order.amount,
            "username": order.unblock_username or (user.username if user else None),
            "email": order.unblock_email or (user.email if user else None),
            "order_type": order.order_type, "channel": order.channel,
            "pay_type": order.pay_type, "status": order.status,
            "created_at": safe_isoformat(order.created_at), "paid_at": safe_isoformat(order.paid_at),
        }
