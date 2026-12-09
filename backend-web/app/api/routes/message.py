"""
消息发送路由
外部系统发送消息接口
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from common.models.user import User, UserStatus
from common.models.xy_account import XYAccount
from common.utils.auth_scope import is_admin_user

router = APIRouter(tags=["消息"])


# ==================== 请求/响应模型 ====================

class SendMessageRequest(BaseModel):
    """发送消息请求"""
    api_key: str
    cookie_id: str
    chat_id: str
    to_user_id: str
    message: str


class SendMessageResponse(BaseModel):
    """发送消息响应"""
    success: bool
    message: str


# ==================== 工具函数 ====================

async def _resolve_message_account(
    api_key: str,
    account_id: str,
    db: AsyncSession,
) -> XYAccount | None:
    """校验用户分销秘钥及活跃状态，再限定目标账号归属。"""
    user = (
        await db.execute(
            select(User).where(
                User.secret_key == api_key,
                User.status == UserStatus.ACTIVE,
            )
        )
    ).scalar_one_or_none()
    if user is None:
        return None
    query = select(XYAccount).where(XYAccount.account_id == account_id)
    if not is_admin_user(user):
        query = query.where(XYAccount.owner_id == user.id)
    return (await db.execute(query)).scalar_one_or_none()


def clean_param(param_str: str) -> str:
    """清理参数中的换行符"""
    if isinstance(param_str, str):
        return param_str.replace("\\n", "").replace("\n", "")
    return param_str


# ==================== 路由 ====================

@router.post("/send", response_model=SendMessageResponse)
async def send_message(
    request: SendMessageRequest,
    db: AsyncSession = Depends(get_db_session),
):
    """
    发送消息API接口（使用秘钥验证）
    
    用于外部系统（如QQ机器人）向闲鱼发送消息
    """
    try:
        # 清理参数
        cleaned_api_key = clean_param(request.api_key)
        cleaned_cookie_id = clean_param(request.cookie_id)
        cleaned_chat_id = clean_param(request.chat_id)
        cleaned_to_user_id = clean_param(request.to_user_id)
        cleaned_message = clean_param(request.message)
        
        # 验证API秘钥；秘钥必须是用户分销秘钥，不接受固定默认值。
        if not cleaned_api_key:
            logger.warning("API秘钥为空")
            return SendMessageResponse(
                success=False,
                message="API秘钥不能为空"
            )
        
        # 验证必需参数
        required_params = {
            "cookie_id": cleaned_cookie_id,
            "chat_id": cleaned_chat_id,
            "to_user_id": cleaned_to_user_id,
            "message": cleaned_message,
        }
        
        for param_name, param_value in required_params.items():
            if not param_value:
                logger.warning(f"必需参数 {param_name} 为空")
                return SendMessageResponse(
                    success=False,
                    message=f"参数 {param_name} 不能为空"
                )

        account = await _resolve_message_account(
            cleaned_api_key,
            cleaned_cookie_id,
            db,
        )
        if account is None:
            return SendMessageResponse(success=False, message="账号不存在或无权操作")
        
        # 通过WebSocket服务发送消息
        from app.services.websocket_client import websocket_client
        
        result = await websocket_client.send_message(
            account_id=cleaned_cookie_id,
            chat_id=cleaned_chat_id,
            content=cleaned_message,
            message_type="text",
            to_user_id=cleaned_to_user_id,
        )

        send_data = result.get('data') or {}
        if result.get('success') and send_data.get('send_status') == 'failed':
            reason = send_data.get('send_fail_reason') or '闲鱼服务端拒绝'
            logger.error(f"消息被闲鱼服务端拦截: {cleaned_cookie_id} -> {cleaned_to_user_id}: {reason}")
            return SendMessageResponse(success=False, message=f"消息被闲鱼拦截: {reason}")

        if result.get('success'):
            logger.info(f"消息发送成功: {cleaned_cookie_id} -> {cleaned_to_user_id}")
            return SendMessageResponse(
                success=True,
                message="消息发送成功"
            )
        else:
            error_msg = result.get('message', '发送失败')
            logger.error(f"发送消息失败: {error_msg}")
            return SendMessageResponse(
                success=False,
                message=error_msg
            )
        
    except Exception as e:
        logger.error(f"发送消息异常: {e}")
        return SendMessageResponse(
            success=False,
            message=f"发送消息失败: {str(e)}"
        )
