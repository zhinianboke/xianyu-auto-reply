"""使用服务端记录验证一级／二级分销商绑定的当前对接码。"""

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.shared_row_lock import lock_shared_read
from common.models.dock_code_binding import DockCodeBinding
from common.models.user import User, UserStatus


async def get_dock_source_binding_error(
    session: AsyncSession, user_id: int, owner_user_id: int, *,
    parent_user_id: int | None = None, lock: bool = False, secret_key: str | None = None,
) -> str | None:
    """对接创建、提货和闲鱼订单发货共用逐级对接码校验。

    Args:
        session: 调用方事务会话。
        user_id: 实际对接用户编号。
        owner_user_id: 卡券真实货主编号。
        parent_user_id: 已校验的一级代理编号；一级对接传 None。
        lock: 是否锁定账号及绑定，防止校验后被解绑或重置对接码。
        secret_key: 直接提货时需复查的当前用户秘钥。
    Returns:
        首个真实拒绝原因；所有账号和逐级绑定有效时返回 None。
    """
    if user_id == owner_user_id or parent_user_id in (user_id, owner_user_id):
        return "对接链上的账号不能重复"
    if parent_user_id is None:
        required_bindings = {(user_id, owner_user_id): "请先在货源管理绑定货主的对接码"}
    else:
        required_bindings = {
            (user_id, parent_user_id): "请先在货源管理绑定一级代理的对接码",
            (parent_user_id, owner_user_id): "请联系一级代理在货源管理绑定货主的对接码",
        }
    supplier_ids = {target_id for _, target_id in required_bindings}
    user_ids = supplier_ids | {user_id}
    users_stmt = select(User.id, User.status, User.dock_code).where(User.id.in_(user_ids)).order_by(User.id)
    if secret_key is not None:
        users_stmt = users_stmt.add_columns(User.secret_key)
    if lock:
        users_stmt = lock_shared_read(users_stmt, session)
    users = {row.id: row for row in (await session.execute(users_stmt)).all()}
    if secret_key is not None and (
        user_id not in users or users[user_id].secret_key != secret_key
    ):
        return "秘钥无效"
    if users.keys() != user_ids or any(row.status != UserStatus.ACTIVE for row in users.values()):
        return "代理或货主账号已停用或不存在"

    stmt = select(DockCodeBinding.user_id, DockCodeBinding.target_user_id, DockCodeBinding.dock_code).where(
        tuple_(DockCodeBinding.user_id, DockCodeBinding.target_user_id).in_(list(required_bindings)),
    )
    if lock:
        stmt = lock_shared_read(stmt, session)
    bound_codes = {(row.user_id, row.target_user_id): row.dock_code for row in (await session.execute(stmt)).all()}
    for pair, message in required_bindings.items():
        # 存储值要与供应商当前码完全一致，不依赖数据库排序规则对不同字符的等值判断。
        supplier_code = users[pair[1]].dock_code
        if not supplier_code or not supplier_code.strip() or bound_codes.get(pair) != supplier_code:
            return message
    return None
