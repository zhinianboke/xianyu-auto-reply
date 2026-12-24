import secrets
import string

from fastapi import APIRouter, Depends, HTTPException, status
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.services.user_password_service import replace_user_password
from common.models.user import User
from common.schemas.common import ApiResponse
from common.schemas.user import UserPublic, UserUpdate
from common.utils.security import generate_secret_key as _generate_secret_key
from common.services.distribution_policy import is_distribution_enabled
from app.services.recharge_service import RechargeService
from app.services.user_service import UserService
from app.services.dock_lock_guard import require_supplier_unbind_allowed


def _generate_dock_code(length: int = 8) -> str:
    """生成随机对接码（大写字母+数字）"""
    alphabet = string.ascii_uppercase + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))

router = APIRouter(tags=["users"])


class ChangePasswordRequest(BaseModel):
    """修改密码请求"""
    current_password: str
    new_password: str


@router.get("/me", response_model=UserPublic)
async def read_current_user(current_user: User = Depends(deps.get_current_active_user)) -> UserPublic:
    return UserPublic.model_validate(current_user)


class RenewMembershipRequest(BaseModel):
    """账户续期请求"""
    months: int = Field(..., ge=1, le=120, description="续期月数（1~120）")


@router.post("/renew", response_model=ApiResponse)
async def renew_membership(
    payload: RenewMembershipRequest,
    current_user: User = Depends(deps.get_current_active_user),
    session: AsyncSession = Depends(deps.get_db_session),
) -> ApiResponse:
    """当前用户账户续期

    按系统设置的续期单价计算总价，扣减余额并写入资金流水，
    随后延长到期日。余额扣减与到期日更新在 RechargeService.renew_membership
    内加行锁防并发，并在 service 内部 commit，路由层不重复 commit。
    """
    service = RechargeService(session)
    result = await service.renew_membership(current_user.id, payload.months)
    if not result.get("success"):
        return ApiResponse(success=False, message=result.get("message", "续期失败"))
    return ApiResponse(success=True, message=result.get("message", "续期成功"), data=result.get("data"))


# 说明：用户列表查询与用户信息（角色/状态等）修改，统一收口到带管理员鉴权的
# /api/v1/admin/users 接口（见 app/api/routes/admin.py）。
# 此处不再暴露无鉴权的 GET / 与 PATCH /{user_id}，避免越权枚举用户及提权风险。


@router.post("/change-password", response_model=ApiResponse)
async def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(deps.get_current_active_user),
    user_service: UserService = Depends(deps.get_user_service),
) -> ApiResponse:
    """修改当前用户密码"""
    try:
        await replace_user_password(
            user_service.session, current_user.id, payload.new_password,
            current_password=payload.current_password,
        )
    except ValueError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc))
    
    return ApiResponse(success=True, message="密码修改成功")


@router.get("/dock-code")
async def get_dock_code(
    current_user: User = Depends(deps.get_current_active_user),
    user_service: UserService = Depends(deps.get_user_service),
    session: AsyncSession = Depends(deps.get_db_session),
):
    """获取当前用户的对接码，若无则自动生成"""
    if not await is_distribution_enabled(session):
        raise HTTPException(status_code=403, detail="允许分销已关闭")
    if not current_user.dock_code:
        # 自动生成对接码
        for _ in range(10):  # 最多尝试10次避免冲突
            code = _generate_dock_code()
            current_user.dock_code = code
            try:
                await user_service.update(current_user, UserUpdate())
                break
            except Exception:
                current_user.dock_code = None
                continue
        else:
            raise HTTPException(status_code=500, detail="生成对接码失败，请重试")
    return {"success": True, "dock_code": current_user.dock_code}


@router.post("/dock-code/reset", response_model=ApiResponse)
async def reset_dock_code(
    current_user: User = Depends(deps.get_current_active_user),
    user_service: UserService = Depends(deps.get_user_service),
    session: AsyncSession = Depends(deps.get_db_session),
) -> ApiResponse:
    """重置当前用户的对接码，同时清除所有绑定记录和相关对接记录"""
    from sqlalchemy import delete as sql_delete
    from common.models.dock_code_binding import DockCodeBinding
    from common.models.dock_record import DockRecord
    from common.models.card import Card

    user_id = current_user.id
    try:
        if not await is_distribution_enabled(session, lock=True):
            raise ValueError("允许分销已关闭，不能重置对接码")
        await require_supplier_unbind_allowed(session, user_id)
        for _ in range(10):
            try:
                # 仅在保存点内重试确定未提交的随机码冲突；业务清理或提交失败不重试。
                async with session.begin_nested():
                    current_user.dock_code = _generate_dock_code()
                    await session.flush()
                break
            except IntegrityError:
                continue
        else:
            raise ValueError("生成新对接码失败，请重试")

        level1_ids_stmt = (
            select(DockRecord.id)
            .join(Card, Card.id == DockRecord.card_id)
            .where(DockRecord.level == 1, Card.user_id == user_id)
            .with_for_update()
        )
        level1_ids = list((await session.execute(level1_ids_stmt)).scalars().all())
        if level1_ids:
            # 保持原清理范围，和新码一起提交，失败时整笔回滚。
            await session.execute(sql_delete(DockRecord).where(DockRecord.parent_dock_id.in_(level1_ids)))
            await session.execute(sql_delete(DockRecord).where(DockRecord.id.in_(level1_ids)))
        await session.execute(sql_delete(DockCodeBinding).where(DockCodeBinding.target_user_id == user_id))
        await session.commit()
        return ApiResponse(success=True, message="对接码已重置，所有已绑定的分销商及对接记录已清除")
    except ValueError as exc:
        await session.rollback()
        return ApiResponse(success=False, code=40001, message=str(exc))
    except Exception:
        await session.rollback()
        logger.exception("重置对接码失败：user_id={}", user_id)
        return ApiResponse(success=False, code=50001, message="重置对接码失败，请重试")


@router.get("/secret-key")
async def get_secret_key(
    current_user: User = Depends(deps.get_current_active_user),
    user_service: UserService = Depends(deps.get_user_service),
    session: AsyncSession = Depends(deps.get_db_session),
):
    """获取当前用户的分销秘钥，若无则自动生成（32位随机字符，全局唯一）"""
    if not await is_distribution_enabled(session):
        raise HTTPException(status_code=403, detail="允许分销已关闭")
    if not current_user.secret_key:
        # 自动生成秘钥，最多尝试10次避免唯一约束冲突
        for _ in range(10):
            key = _generate_secret_key()
            current_user.secret_key = key
            try:
                await user_service.update(current_user, UserUpdate())
                break
            except Exception:
                current_user.secret_key = None
                continue
        else:
            raise HTTPException(status_code=500, detail="生成分销秘钥失败，请重试")
    return {"success": True, "secret_key": current_user.secret_key}


@router.post("/secret-key/reset", response_model=ApiResponse)
async def reset_secret_key(
    current_user: User = Depends(deps.get_current_active_user),
    user_service: UserService = Depends(deps.get_user_service),
) -> ApiResponse:
    """更换当前用户的分销秘钥，生成新的32位随机字符（全局唯一）"""
    if not await is_distribution_enabled(user_service.session, lock=True):
        return ApiResponse(success=False, code=40001, message="允许分销已关闭，不能重置分销秘钥")
    # 最多尝试10次避免唯一约束冲突
    for _ in range(10):
        key = _generate_secret_key()
        current_user.secret_key = key
        try:
            await user_service.update(current_user, UserUpdate())
            return ApiResponse(
                success=True,
                message="分销秘钥已更换",
                data={"secret_key": key},
            )
        except Exception:
            current_user.secret_key = None
            continue
    raise HTTPException(status_code=500, detail="更换分销秘钥失败，请重试")
