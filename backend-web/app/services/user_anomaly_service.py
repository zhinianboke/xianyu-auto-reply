"""管理员全用户只读核对：同一查询快照读取余额、历史流水及提货链接代销订单。"""
from __future__ import annotations

from decimal import Decimal, Inexact, InvalidOperation, localcontext

from sqlalchemy import and_, false, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Subquery

from common.db.retry import with_db_retry
from common.db.user_anomaly_dictionary import (
    BALANCE_FLOW_MISMATCH,
    ONLY_DAY_FLOW_DATE,
    ONLY_DAY_FLOW_NONZERO_BALANCE,
    PICKUP_ORDER_NONZERO_BALANCE,
    USER_ANOMALY_DICTIONARY,
    USER_ANOMALY_TYPES,
)
from common.models.agent_order import AGENT_PICKUP_ORDER_PREFIX, AgentOrder
from common.models.data_dictionary import XYDataDictionary
from common.models.fund_flow import FUND_FLOW_TYPES, FundFlow
from common.models.user import User
from common.models.user_setting import UserSetting
from common.services.settlement_service import BALANCE_KEY
from common.utils.date_filters import date_range_conditions
from common.utils.time_utils import get_beijing_now_naive, safe_isoformat


class UserAnomalyCheckError(ValueError):
    """可直接展示给管理员的检查参数或业务数据异常。"""


def _amount(value: str | None, username: str, field: str) -> Decimal:
    """解析真实金额，拒绝非法及非有限数值，禁止用零掩盖损坏记录。"""
    try:
        result = Decimal(value.strip()) if isinstance(value, str) else Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise UserAnomalyCheckError(f"用户「{username}」的{field}格式异常，本次检查未完成") from exc
    if not result.is_finite():
        raise UserAnomalyCheckError(f"用户「{username}」的{field}不是有效金额，本次检查未完成")
    if abs(result.as_tuple().exponent) > 64 or len(result.as_tuple().digits) > 64:
        raise UserAnomalyCheckError(f"用户「{username}」的{field}超出核对精度范围，本次检查未完成")
    return result


def _money(value: Decimal) -> str:
    """至少保留两位小数，额外有效小数不舍入，保证细小差额仍可见。"""
    integer, _, fraction = format(value, "f").partition(".")
    return f"{integer}.{fraction.rstrip('0').ljust(2, '0')}"


def _pickup_order_users() -> Subquery:
    """返回提货链接代销订单的发起人与卡券货主，每个用户最多一行。"""
    prefix = AGENT_PICKUP_ORDER_PREFIX
    pickup_order = and_(
        AgentOrder.order_no.like(f"{prefix}%"),
        # 常用 MySQL 排序规则默认不区分大小写；按字节校验，与代销订单页面来源一致。
        func.hex(func.substr(AgentOrder.order_no, 1, len(prefix))) == prefix.encode("ascii").hex().upper(),
    )
    requesters = select(AgentOrder.user_id.label("user_id")).where(pickup_order)
    # 二级订单的上级可能只是中间分销商，以订单保存的实际货主为准。
    owners = select(AgentOrder.owner_user_id.label("user_id")).where(pickup_order, AgentOrder.owner_user_id.is_not(None))
    return requesters.union(owners).subquery("pickup_order_users")


class UserAnomalyService:
    """使用请求会话扫描全部用户，流式处理历史流水，仅保存当前页异常结果。"""

    def __init__(self, session: AsyncSession):
        """接收统一依赖提供的请求会话，不新建引擎、连接池或后台任务。"""
        self.session = session

    @with_db_retry()
    async def scan(self, page: int = 1, page_size: int = 20, anomaly_type: str | None = None) -> dict:
        """核对所有角色和状态的用户，按命中的异常类型筛选，以用户去重后分页。

        Args:
            page: 异常结果页码，从 1 开始。
            page_size: 当前页最多返回的异常用户数量。
            anomaly_type: 已指定的异常类型，None 表示全部类型。
        Returns:
            实际检查人数、异常总数、当前页用户、异常类型及北京时间检查时间。
        """
        if anomaly_type is not None and anomaly_type not in USER_ANOMALY_TYPES:
            raise UserAnomalyCheckError("异常类型无效，请选择有效的异常类型")
        try:
            return await self._scan(page, page_size, anomaly_type)
        except BaseException:
            # 只读重试之前归还失败事务；取消请求时也释放会话事务。
            await self.session.rollback()
            raise

    async def _scan(self, page: int, page_size: int, anomaly_type: str | None) -> dict:
        """读取类型字典与一致快照，按异常类型筛选、去重并返回当前页及真实总数。"""
        rows = (await self.session.execute(select(
            XYDataDictionary.dict_value, XYDataDictionary.dict_label,
        ).where(
            XYDataDictionary.dict_type == USER_ANOMALY_DICTIONARY,
            XYDataDictionary.dict_value.in_(USER_ANOMALY_TYPES),
        ).order_by(XYDataDictionary.sort_order, XYDataDictionary.id))).all()
        labels = dict(rows)
        if set(labels) != set(USER_ANOMALY_TYPES) or any(not label or not label.strip() for label in labels.values()):
            raise UserAnomalyCheckError("用户异常类型字典未初始化，请更新并重启后端服务")
        check_flow = anomaly_type in (None, BALANCE_FLOW_MISMATCH)
        check_pickup = anomaly_type in (None, PICKUP_ORDER_NONZERO_BALANCE)
        check_only_day_flow = anomaly_type in (None, ONLY_DAY_FLOW_NONZERO_BALANCE)
        started_at = get_beijing_now_naive()
        # 余额、流水和订单同一条 SELECT；关联的提货用户已去重，避免一单多流水造成重复累计。
        statement = select(
            User.id.label("user_id"), User.username, User.email,
            UserSetting.id.label("setting_id"), UserSetting.value.label("balance"),
            FundFlow.id.label("flow_id"), FundFlow.type.label("flow_type"), FundFlow.amount,
        ).select_from(User).outerjoin(UserSetting, and_(
            UserSetting.user_id == User.id, UserSetting.key == BALANCE_KEY,
        )).outerjoin(FundFlow, FundFlow.user_id == User.id)
        if check_pickup:
            pickup_users = _pickup_order_users()
            statement = statement.outerjoin(pickup_users, pickup_users.c.user_id == User.id)
            has_pickup_order = pickup_users.c.user_id.is_not(None)
        else:
            has_pickup_order = false()
        # 标记而不筛掉其他日期的流水，保留完整的流水合计，并排除有跨日流水的用户。
        is_target_day_flow = and_(*date_range_conditions(
            FundFlow.created_at, ONLY_DAY_FLOW_DATE, ONLY_DAY_FLOW_DATE,
        )) if check_only_day_flow else false()
        statement = statement.add_columns(
            has_pickup_order.label("has_pickup_order"), is_target_day_flow.label("is_target_day_flow"),
        ).order_by(User.id.desc())
        result = await self.session.stream(statement.execution_options(yield_per=1000))
        checked = total = 0
        items = []
        current = None
        offset = (page - 1) * page_size

        def finish_user() -> None:
            """结束当前用户核对，累计真实人数及异常总数，仅收集当前结果页。"""
            nonlocal checked, total
            if current is None:
                return
            checked += 1
            computed = current["income"] - current["expense"] - current["fee"]
            difference = current["actual"] - computed
            matched_types = []
            if check_flow and difference != 0:
                matched_types.append(BALANCE_FLOW_MISMATCH)
            if check_pickup and current["has_pickup_order"] and current["actual"] != 0:
                matched_types.append(PICKUP_ORDER_NONZERO_BALANCE)
            if (
                check_only_day_flow and current["count"] > 0
                and current["target_day_count"] == current["count"] and current["actual"] != 0
            ):
                matched_types.append(ONLY_DAY_FLOW_NONZERO_BALANCE)
            if not matched_types:
                return
            total += 1
            if offset < total <= offset + page_size:
                anomaly_types = [{"value": value, "label": labels[value]} for value in matched_types]
                items.append({
                    "user_id": current["id"], "username": current["username"],
                    "email": current["email"], "anomaly_type": anomaly_types[0]["value"],
                    "anomaly_type_label": anomaly_types[0]["label"], "anomaly_types": anomaly_types,
                    "balance": _money(current["actual"]),
                    "flow_balance": _money(computed), "difference": _money(difference),
                    "total_income": _money(current["income"]),
                    "total_expense": _money(current["expense"]),
                    "total_fee": _money(current["fee"]), "flow_count": current["count"],
                })

        try:
            with localcontext() as context:
                # 单值最多128位整数+64位小数，BIGINT流水条数最多增加19位，256位覆盖累计。
                context.prec = 256
                context.traps[Inexact] = True
                async for row in result.mappings():
                    if current is None or row.user_id != current["id"]:
                        finish_user()
                        current = {
                            "id": row.user_id, "username": row.username, "email": row.email,
                            "setting_id": row.setting_id, "count": 0, "target_day_count": 0,
                            "has_pickup_order": row.has_pickup_order,
                            "actual": _amount(row.balance, row.username, "余额")
                            if row.setting_id is not None else Decimal(0),
                            "income": Decimal(0), "expense": Decimal(0), "fee": Decimal(0),
                        }
                    if row.setting_id != current["setting_id"]:
                        raise UserAnomalyCheckError(f"用户「{row.username}」存在重复余额设置，本次检查未完成")
                    if row.flow_id is not None:
                        if row.flow_type not in FUND_FLOW_TYPES:
                            raise UserAnomalyCheckError(f"用户「{row.username}」存在未知流水类型，本次检查未完成")
                        current[row.flow_type] += _amount(row.amount, row.username, "流水金额")
                        current["count"] += 1
                        if row.is_target_day_flow:
                            current["target_day_count"] += 1
                finish_user()
        except Inexact as exc:
            raise UserAnomalyCheckError("金额核对精度不足，本次检查未完成，请联系管理员") from exc
        finally:
            await result.close()
        return {
            "items": items, "total": total, "checked_users": checked, "anomaly_type": anomaly_type,
            "page": page, "page_size": page_size, "pages": (total + page_size - 1) // page_size,
            "started_at": safe_isoformat(started_at),
            "checked_at": safe_isoformat(get_beijing_now_naive()),
            "types": [{"value": value, "label": label} for value, label in labels.items()],
        }
