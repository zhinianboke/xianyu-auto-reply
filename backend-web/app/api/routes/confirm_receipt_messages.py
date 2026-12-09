"""确认收货消息API路由

提供确认收货消息的增删改查接口
"""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user, get_db_session
from common.models.xy_account import XYAccount
from common.utils.auth_scope import is_admin_user
from common.models.confirm_receipt_message import ConfirmReceiptMessage
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.local_image_upload import ImageUploadError, save_uploaded_image
from common.utils.time_utils import get_beijing_now_naive

router = APIRouter(tags=["confirm-receipt-messages"])

# 图片保存目录 - 使用统一的静态文件根目录（兼容Docker共享卷）
from app.core.paths import STATIC_ROOT
UPLOAD_DIR = str(STATIC_ROOT / "uploads" / "confirm_receipt")


class ConfirmReceiptMessageResponse(BaseModel):
    """确认收货消息响应"""
    enabled: bool = False
    message_content: str = ""
    message_image: str = ""


class ConfirmReceiptMessageUpdate(BaseModel):
    """确认收货消息更新请求"""
    enabled: bool = False
    message_content: str = ""
    message_image: str = ""


@router.get("/{account_id}", response_model=ConfirmReceiptMessageResponse)
async def get_confirm_receipt_message(
    account_id: str,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
):
    """获取账号的确认收货消息配置"""
    if not await _get_owned_account(account_id, current_user, db):
        raise HTTPException(status_code=404, detail="账号不存在或无权操作")
    result = await db.execute(
        select(ConfirmReceiptMessage).where(ConfirmReceiptMessage.account_id == account_id)
    )
    message = result.scalar_one_or_none()
    
    if not message:
        return ConfirmReceiptMessageResponse()
    
    return ConfirmReceiptMessageResponse(
        enabled=message.enabled,
        message_content=message.message_content or "",
        message_image=message.message_image or "",
    )


@router.put("/{account_id}")
async def update_confirm_receipt_message(
    account_id: str,
    data: ConfirmReceiptMessageUpdate,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
):
    """更新账号的确认收货消息配置"""
    if not await _get_owned_account(account_id, current_user, db):
        return ApiResponse(success=False, message="账号不存在或无权操作")
    result = await db.execute(
        select(ConfirmReceiptMessage).where(ConfirmReceiptMessage.account_id == account_id)
    )
    message = result.scalar_one_or_none()
    
    if message:
        # 更新现有记录
        message.enabled = data.enabled
        message.message_content = data.message_content
        message.message_image = data.message_image
        message.updated_at = get_beijing_now_naive()
    else:
        # 创建新记录
        message = ConfirmReceiptMessage(
            account_id=account_id,
            enabled=data.enabled,
            message_content=data.message_content,
            message_image=data.message_image,
        )
        db.add(message)
    
    await db.commit()

    return ApiResponse(success=True, message="保存成功")


@router.post("/{account_id}/upload-image")
async def upload_confirm_receipt_image(
    account_id: str,
    image: UploadFile = File(...),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
):
    """上传确认收货消息图片"""
    if not await _get_owned_account(account_id, current_user, db):
        return ApiResponse(success=False, message="账号不存在或无权操作")
    try:
        _, filename, _ = await save_uploaded_image(
            image,
            UPLOAD_DIR,
            filename_prefix=account_id,
            short_uuid=True,
        )
    except ImageUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)

    # 返回前端可访问的静态资源URL
    image_url = f"/static/uploads/confirm_receipt/{filename}"

    return {"success": True, "image_url": image_url}


async def _get_owned_account(
    account_id: str,
    current_user: User,
    db: AsyncSession,
) -> XYAccount | None:
    """按当前用户权限解析账号，管理员可访问全部账号。"""
    query = select(XYAccount).where(XYAccount.account_id == account_id)
    if not is_admin_user(current_user):
        query = query.where(XYAccount.owner_id == current_user.id)
    return (await db.execute(query)).scalar_one_or_none()
