"""管理员用户查询服务：统一分页筛选、角色字典、余额查询与用户返回数据。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import Numeric, and_, case, cast, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from common.db.user_role_dictionary import USER_ROLE_DICTIONARY
from common.db.user_status_dictionary import USER_STATUS_DICTIONARY
from common.models.data_dictionary import XYDataDictionary
from common.models.user import User, UserRole, UserStatus
from common.models.user_setting import UserSetting
from common.models.xy_account import XYAccount
from common.services.settlement_service import BALANCE_KEY
from common.utils.time_utils import safe_isoformat

# 余额以十进制文本保存；兼容历史指数表示，不把非法文本的数字前缀当作金额。
_BALANCE_NUMBER_PATTERN = r"^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)([eE][+-]?[0-9]+)?$"


def _format_balance(value: str | None) -> str:
    """保留原有余额展示规则；接收存储值，返回两位小数的余额字符串。"""
    if value is None:
        return "0.00"
    try:
        return f"{Decimal(str(value)):.2f}"
    except (InvalidOperation, ValueError):
        return "0.00"


async def fetch_user_balances(session: AsyncSession, user_ids: list[int]) -> dict[int, str]:
    """通过请求会话批量读取指定用户余额，返回用户ID到余额原始值的映射。"""
    if not user_ids:
        return {}
    stmt = select(UserSetting.user_id, UserSetting.value).where(
        UserSetting.key == BALANCE_KEY,
        UserSetting.user_id.in_(user_ids),
    )
    return {user_id: value for user_id, value in (await session.execute(stmt)).all()}


def build_admin_user_payload(
    user: User,
    cookie_counts: dict[int, int] | None = None,
    balances: dict[int, str] | None = None,
) -> dict:
    """序列化用户及可选账号数、余额映射，返回包含北京时间创建、最后登录时间的数据。"""
    counts = cookie_counts or {}
    balance_map = balances or {}
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "phone": user.phone,
        "role": user.role.value if user.role else None,
        "status": user.status.value if user.status else None,
        "is_admin": user.role == UserRole.ADMIN,
        "account_limit": user.account_limit,
        "cookie_count": counts.get(user.id, 0),
        "card_count": 0,
        "balance": _format_balance(balance_map.get(user.id)),
        "expire_at": safe_isoformat(user.expire_at),
        "created_at": safe_isoformat(user.created_at),
        "last_login_at": safe_isoformat(user.last_login_at),
    }


class AdminUserQueryService:
    """使用当前请求的数据库会话查询用户，列表与计数共用全部筛选条件。"""

    def __init__(self, session: AsyncSession):
        """接收当前请求会话，不创建额外引擎或连接池。"""
        self.session = session

    async def list(
        self, *, limit: int, offset: int, username: str | None, role: UserRole | None,
        balance_not_zero: bool = False, status: UserStatus | None = None, email: str | None = None,
    ) -> dict:
        """按用户名、邮箱、角色、状态和余额查询用户，按余额降序分页并返回字典。

        Args:
            limit: 当前页最大条数。
            offset: 分页偏移量。
            username: 可选用户名关键字，去除首尾空格后模糊匹配。
            email: 已去除首尾空格的可选邮箱片段，空值不筛选，忽略大小写按字面匹配。
            role: 已校验的角色枚举或空值。
            status: 已校验的用户状态枚举或空值，空值不限制状态。
            balance_not_zero: 为真时筛选正、负非零余额，未保存余额的用户不匹配。
        Returns:
            用户列表、总条数、分页信息及数据库中的角色和状态选项。
        """
        conditions = []
        username_keyword = username.strip() if username else ""
        if username_keyword:
            conditions.append(User.username.ilike(f"%{username_keyword}%"))
        if email:
            conditions.append(User.email.icontains(email, autoescape=True))
        if role is not None:
            conditions.append(User.role == role)
        if status is not None:
            conditions.append(User.status == status)
        # 每个用户最多关联一条余额；若存在历史重复记录，使用 ID 最大的一条。
        balance_source = aliased(UserSetting)
        balance_setting_id = (
            select(func.max(balance_source.id))
            .where(balance_source.user_id == User.id, balance_source.key == BALANCE_KEY)
            .correlate(User)
            .scalar_subquery()
        )
        balance_join = UserSetting.id == balance_setting_id
        # MySQL 和 SQLite 的 TRIM 默认仅去除空格；先归一化文本首尾可能存在的控制空白。
        balance_text = UserSetting.value
        for whitespace in "\t\n\r\v\f":
            balance_text = func.replace(balance_text, whitespace, " ")
        balance_text = func.trim(balance_text)
        balance_value = case((balance_text.regexp_match(_BALANCE_NUMBER_PATTERN), balance_text)).label("balance_value")
        numeric_balance = cast(balance_value, Numeric(65, 30))

        total_stmt = select(func.count()).select_from(User)
        if balance_not_zero:
            conditions.append(numeric_balance != 0)
            total_stmt = total_stmt.outerjoin(UserSetting, balance_join)
        total_stmt = total_stmt.where(*conditions)
        # 汇总与列表采用同一条余额，但不限制状态，也不受列表条件或分页影响。
        balance_total_stmt = select(func.sum(numeric_balance)).select_from(User).join(UserSetting, balance_join)
        balance_order = func.coalesce(numeric_balance, 0).label("balance_order")
        page = (
            select(User, balance_value, balance_order)
            .outerjoin(UserSetting, balance_join)
            .where(*conditions)
            .order_by(balance_order.desc(), User.created_at.desc(), User.id.desc())
            .limit(limit).offset(offset)
            .subquery("admin_user_page")
        )
        summary = select(
            total_stmt.scalar_subquery().label("total"),
            balance_total_stmt.scalar_subquery().label("total_balance"),
        ).subquery("admin_user_summary")
        page_user = aliased(User, page)
        # 同一条 SQL 保证列表与汇总读取同一快照；空页也保留计数和总余额。
        users_stmt = (
            select(page_user, page.c.balance_value, summary.c.total, summary.c.total_balance)
            .select_from(summary)
            .outerjoin(page, true())
            .order_by(page.c.balance_order.desc(), page_user.created_at.desc(), page_user.id.desc())
        )
        result_rows = (await self.session.execute(users_stmt)).all()
        _, _, total, total_balance = result_rows[0]
        user_rows = [(user, value) for user, value, _, _ in result_rows if user is not None]
        balances = {user.id: value for user, value in user_rows if value is not None}
        cookie_counts_stmt = select(XYAccount.owner_id, func.count()).group_by(XYAccount.owner_id)
        cookie_counts = dict((await self.session.execute(cookie_counts_stmt)).all())

        # 同次读取角色与状态字典；停用的状态项仍提供中文名称，但不可选。
        options_stmt = select(
            XYDataDictionary.dict_type, XYDataDictionary.dict_value,
            XYDataDictionary.dict_label, XYDataDictionary.enabled,
        ).where(or_(
            and_(XYDataDictionary.dict_type == USER_ROLE_DICTIONARY,
                 XYDataDictionary.enabled == 1,
                 XYDataDictionary.dict_value.in_([item.value for item in UserRole])),
            and_(XYDataDictionary.dict_type == USER_STATUS_DICTIONARY,
                 XYDataDictionary.dict_value.in_([item.value for item in UserStatus])),
        )).order_by(XYDataDictionary.dict_type, XYDataDictionary.sort_order, XYDataDictionary.id)
        options = (await self.session.execute(options_stmt)).all()
        return {
            "users": [build_admin_user_payload(user, cookie_counts, balances) for user, _ in user_rows],
            "total": total,
            "total_balance": f"{total_balance if total_balance is not None else Decimal(0):.2f}",
            "limit": limit,
            "offset": offset,
            "roles": [{"value": value, "label": label} for kind, value, label, _ in options
                      if kind == USER_ROLE_DICTIONARY],
            "statuses": [{"value": value, "label": label, "enabled": bool(enabled)}
                         for kind, value, label, enabled in options if kind == USER_STATUS_DICTIONARY],
        }
