"""使用供应商当前对接码创建或续绑货源，不删除已有对接记录。"""

from loguru import logger
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.models.dock_code_binding import DockCodeBinding
from common.models.user import User, UserStatus


async def bind_source_dock_code(session: AsyncSession, user_id: int, submitted_code: str) -> str:
    """为已认证用户保存绑定，返回成功提示；无效或重复的绑定抛出 ValueError。

    通过对接码找到供应商后按主键锁读，防止重置对接码期间写入已失效的绑定。
    """
    code = submitted_code.strip().upper()
    if not code:
        raise ValueError("对接码不能为空")

    supplier_id = await session.scalar(select(User.id).where(User.dock_code == code))
    if supplier_id is None:
        raise ValueError("对接码无效，未找到对应的供应商")
    if supplier_id == user_id:
        raise ValueError("不能绑定自己的对接码")

    supplier = (await session.execute(select(User.username, User.dock_code, User.status).where(
        User.id == supplier_id,
    ).with_for_update())).one_or_none()
    if supplier is None or not supplier.dock_code or supplier.dock_code.upper() != code:
        raise ValueError("对接码无效，未找到对应的供应商")
    if supplier.status != UserStatus.ACTIVE:
        raise ValueError("供应商账号已停用")

    statement = select(DockCodeBinding).where(
        DockCodeBinding.user_id == user_id, DockCodeBinding.target_user_id == supplier_id,
    ).with_for_update().execution_options(populate_existing=True)
    binding = (await session.execute(statement)).scalar_one_or_none()
    if binding is not None:
        if binding.dock_code == supplier.dock_code:
            raise ValueError("已绑定该供应商的对接码")
        binding.dock_code = supplier.dock_code
        message = f"已更新供应商 {supplier.username} 的对接码绑定"
    else:
        session.add(DockCodeBinding(user_id=user_id, target_user_id=supplier_id, dock_code=supplier.dock_code))
        message = f"已成功绑定供应商 {supplier.username}"

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        logger.opt(exception=exc).error("保存对接码绑定失败：用户={}，供应商={}", user_id, supplier_id)
        raise ValueError("保存对接码绑定失败，请稍后重试") from exc
    return message
