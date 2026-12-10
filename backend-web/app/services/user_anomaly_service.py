"""管理员全用户只读核对：同一查询快照比较当前余额与全部历史资金流水净额。"""
from __future__ import annotations

from decimal import Decimal, Inexact, InvalidOperation, localcontext

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.retry import with_db_retry
from common.db.user_anomaly_dictionary import BALANCE_FLOW_MISMATCH, USER_ANOMALY_DICTIONARY
from common.models.data_dictionary import XYDataDictionary
from common.models.fund_flow import FUND_FLOW_TYPES, FundFlow
from common.models.user import User
from common.models.user_setting import UserSetting
from common.services.settlement_service import BALANCE_KEY
from common.utils.time_utils import get_beijing_now_naive, safe_isoformat


def _amount(value: str | None, username: str, field: str) -> Decimal:
    """解析真实金额，拒绝非法及非有限数值，禁止用零掩盖损坏记录。"""
    try:
        result = Decimal(value.strip()) if isinstance(value, str) else Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"用户「{username}」的{field}格式异常，本次检查未完成") from exc
    if not result.is_finite():
        raise ValueError(f"用户「{username}」的{field}不是有效金额，本次检查未完成")
    if abs(result.as_tuple().exponent) > 64 or len(result.as_tuple().digits) > 64:
        raise ValueError(f"用户「{username}」的{field}超出核对精度范围，本次检查未完成")
    return result


def _money(value: Decimal) -> str:
    """至少保留两位小数，额外有效小数不舍入，保证细小差额仍可见。"""
    integer, _, fraction = format(value, "f").partition(".")
    return f"{integer}.{fraction.rstrip('0').ljust(2, '0')}"


class UserAnomalyService:
    """使用请求会话扫描全部用户，流式处理历史流水，仅保存当前页异常结果。"""

    def __init__(self, session: AsyncSession):
        """接收统一依赖提供的请求会话，不新建引擎、连接池或后台任务。"""
        self.session = session

    @with_db_retry()
    async def scan(self, page: int = 1, page_size: int = 20) -> dict:
        """核对所有角色及状态用户，不受用户列表和登录日志查询条件影响。

        Args:
            page: 异常结果页码，从 1 开始。
            page_size: 当前页最多返回的异常用户数量。
        Returns:
            实际检查人数、异常总数、当前页用户、异常类型及北京时间检查时间。
        """
        try:
            return await self._scan(page, page_size)
        except BaseException:
            # 只读重试之前归还失败事务；取消请求时也释放会话事务。
            await self.session.rollback()
            raise

    async def _scan(self, page: int, page_size: int) -> dict:
        """读取字典并流式扫描一致快照，任何损坏记录使整轮明确失败。"""
        label = (await self.session.execute(select(XYDataDictionary.dict_label).where(
            XYDataDictionary.dict_type == USER_ANOMALY_DICTIONARY,
            XYDataDictionary.dict_value == BALANCE_FLOW_MISMATCH,
        ))).scalar_one_or_none()
        if not label or not label.strip():
            raise ValueError("用户异常类型字典未初始化，请更新并重启后端服务")
        started_at = get_beijing_now_naive()
        # 单条 SELECT 同时读取余额和流水，避免充值/提现并发提交造成跨查询误报。
        statement = select(
            User.id.label("user_id"), User.username, User.email,
            UserSetting.id.label("setting_id"), UserSetting.value.label("balance"),
            FundFlow.id.label("flow_id"), FundFlow.type.label("flow_type"), FundFlow.amount,
        ).select_from(User).outerjoin(UserSetting, and_(
            UserSetting.user_id == User.id, UserSetting.key == BALANCE_KEY,
        )).outerjoin(FundFlow, FundFlow.user_id == User.id).order_by(User.id.desc())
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
            if difference == 0:
                return
            total += 1
            if offset < total <= offset + page_size:
                items.append({
                    "user_id": current["id"], "username": current["username"],
                    "email": current["email"], "anomaly_type": BALANCE_FLOW_MISMATCH,
                    "anomaly_type_label": label, "balance": _money(current["actual"]),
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
                            "setting_id": row.setting_id, "count": 0,
                            "actual": _amount(row.balance, row.username, "余额")
                            if row.setting_id is not None else Decimal(0),
                            "income": Decimal(0), "expense": Decimal(0), "fee": Decimal(0),
                        }
                    if row.setting_id != current["setting_id"]:
                        raise ValueError(f"用户「{row.username}」存在重复余额设置，本次检查未完成")
                    if row.flow_id is not None:
                        if row.flow_type not in FUND_FLOW_TYPES:
                            raise ValueError(f"用户「{row.username}」存在未知流水类型，本次检查未完成")
                        current[row.flow_type] += _amount(row.amount, row.username, "流水金额")
                        current["count"] += 1
                finish_user()
        except Inexact as exc:
            raise ValueError("金额核对精度不足，本次检查未完成，请联系管理员") from exc
        finally:
            await result.close()
        return {
            "items": items, "total": total, "checked_users": checked,
            "page": page, "page_size": page_size, "pages": (total + page_size - 1) // page_size,
            "started_at": safe_isoformat(started_at),
            "checked_at": safe_isoformat(get_beijing_now_naive()),
            "types": [{"value": BALANCE_FLOW_MISMATCH, "label": label}],
        }
