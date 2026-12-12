"""管理员全用户只读核对：同一查询快照读取余额、历史流水及提货链接代销订单。"""
from __future__ import annotations

from decimal import Decimal, Inexact, InvalidOperation, localcontext

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.user_anomaly_queries import user_anomaly_snapshot
from app.services.user_anomaly_upstreams import mismatched_upstreams
from common.db.retry import with_db_retry
from common.db.user_anomaly_dictionary import (
    BALANCE_FLOW_MISMATCH,
    PICKUP_ORDER_NONZERO_BALANCE,
    PICKUP_UPSTREAM_BALANCE_MISMATCH,
    USER_ANOMALY_DICTIONARY,
    USER_ANOMALY_TYPES,
)
from common.models.data_dictionary import XYDataDictionary
from common.models.fund_flow import FUND_FLOW_TYPES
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


class UserAnomalyService:
    """流式核对历史流水；上级链检测保存资金汇总，最终仅返回当前页异常用户。"""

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
        check_upstream = anomaly_type in (None, PICKUP_UPSTREAM_BALANCE_MISMATCH)
        started_at = get_beijing_now_naive()
        statement = user_anomaly_snapshot(check_pickup, check_upstream)
        result = await self.session.stream(statement.execution_options(yield_per=1000))
        checked = total = 0
        items = []
        current = None
        users = {}
        relationships = {}
        offset = (page - 1) * page_size

        def finish_user() -> None:
            """结束资金累计；上级检测先保存快照汇总，其余类型直接统计分页。"""
            nonlocal checked
            if current is None:
                return
            checked += 1
            current["computed"] = current["income"] - current["expense"] - current["fee"]
            current["difference"] = current["actual"] - current["computed"]
            if check_upstream:
                users[current["id"]] = current
            else:
                collect_user(current, [])

        def collect_user(user: dict, upstreams: list) -> None:
            """按命中类型去重统计，仅序列化当前页及对应不一致的上级。"""
            nonlocal total
            matched_types = []
            if check_flow and user["actual"] != 0 and user["difference"] != 0:
                matched_types.append(BALANCE_FLOW_MISMATCH)
            if check_pickup and user["has_pickup_order"] and user["actual"] != 0:
                matched_types.append(PICKUP_ORDER_NONZERO_BALANCE)
            if upstreams:
                matched_types.append(PICKUP_UPSTREAM_BALANCE_MISMATCH)
            if not matched_types:
                return
            total += 1
            if offset < total <= offset + page_size:
                anomaly_types = [{"value": value, "label": labels[value]} for value in matched_types]
                items.append({
                    "user_id": user["id"], "username": user["username"],
                    "email": user["email"], "anomaly_type": anomaly_types[0]["value"],
                    "anomaly_type_label": anomaly_types[0]["label"], "anomaly_types": anomaly_types,
                    "balance": _money(user["actual"]),
                    "flow_balance": _money(user["computed"]), "difference": _money(user["difference"]),
                    "total_income": _money(user["income"]),
                    "total_expense": _money(user["expense"]),
                    "total_fee": _money(user["fee"]), "flow_count": user["count"],
                    "upstream_anomalies": [{
                        "level": entry["level"], "user_id": entry["user"]["id"],
                        "username": entry["user"]["username"], "email": entry["user"]["email"],
                        "balance": _money(entry["user"]["actual"]),
                        "flow_balance": _money(entry["user"]["computed"]),
                        "difference": _money(entry["user"]["difference"]),
                    } for entry in upstreams],
                })

        try:
            with localcontext() as context:
                # 单值最多128位整数+64位小数，BIGINT流水条数最多增加19位，256位覆盖累计。
                context.prec = 256
                context.traps[Inexact] = True
                async for row in result.mappings():
                    if check_upstream and row.row_kind == 1:
                        if current is not None:
                            finish_user()
                            current = None
                        relationships.setdefault(row.user_id, set()).add((
                            row.upstream_user_id, row.grandparent_user_id,
                        ))
                        continue
                    if current is None or row.user_id != current["id"]:
                        finish_user()
                        current = {
                            "id": row.user_id, "username": row.username, "email": row.email,
                            "setting_id": row.setting_id, "count": 0,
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
                finish_user()
                if check_upstream:
                    for user in users.values():
                        try:
                            upstreams = mismatched_upstreams(user, users, relationships)
                        except ValueError as exc:
                            raise UserAnomalyCheckError(str(exc)) from exc
                        collect_user(user, upstreams)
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
