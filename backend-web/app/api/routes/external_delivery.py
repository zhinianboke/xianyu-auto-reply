"""公开发货消息接口。

给 SAMS Hub 这类外部发货工具使用：按分销秘钥 + 闲鱼订单号定位订单，
解析买家会话后发送文本/图片，并读取最近聊天记录用于自动确认。

接口只使用分销秘钥鉴权，不需要后台管理员 JWT，便于本地发货工作台调用。
"""
from __future__ import annotations

import base64
import json
import os
import tempfile

from fastapi import APIRouter, Body, File, Form, Query, UploadFile
from loguru import logger
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Depends

from app.api.deps import get_db_session
from app.api.routes.external_api_route import ExternalApiRoute
from app.api.routes.external_shared import (
    ExternalApiResponse,
    external_error,
    normalize_text,
    validate_secret_key,
)
from app.services.chat_new import get_im_session_manager
from app.services.external_account_service import ExternalAccountService
from app.services.websocket_client import websocket_client
from common.models.xy_order import XYOrder
from common.utils.image_uploader import ImageUploader

router = APIRouter(
    prefix="/external/delivery",
    tags=["公开发货消息"],
    route_class=ExternalApiRoute,
)

_MAX_IMAGE_SIZE = 10 * 1024 * 1024


class SendTextRequest(BaseModel):
    secret_key: str | None = Field(default=None, max_length=128)
    order_no: str = Field(..., max_length=64)
    text: str = Field(..., min_length=1, max_length=2000)


class OrderContext(BaseModel):
    order_no: str
    account_id: str
    buyer_id: str
    chat_id: str


async def _resolve_order(
    session: AsyncSession, secret_key: str | None, order_no: str | None
) -> tuple[XYOrder | None, ExternalApiResponse | None]:
    key, error = validate_secret_key(secret_key)
    if error:
        return None, error
    normalized_order = normalize_text(order_no)
    if not normalized_order:
        return None, external_error(40008, "订单号不能为空")

    service = ExternalAccountService(session)
    user = await service.get_user_by_secret(key)
    if user is None:
        return None, external_error(40001, "秘钥不存在")

    order = (
        await session.execute(
            select(XYOrder)
            .where(XYOrder.owner_id == user.id, XYOrder.order_no == normalized_order)
            .order_by(XYOrder.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if order is None:
        return None, external_error(40003, "订单不存在或不属于该秘钥")
    if not order.account_id or not order.buyer_id:
        return None, external_error(40004, "订单缺少闲鱼账号或买家信息")
    return order, None


async def _ensure_chat(order: XYOrder, session: AsyncSession) -> tuple[str | None, ExternalApiResponse | None]:
    if order.chat_id:
        return order.chat_id, None
    result = await websocket_client.create_chat(order.account_id, order.buyer_id, order.item_id or "")
    if not isinstance(result, dict) or result.get("success") is False:
        message = result.get("message") if isinstance(result, dict) else None
        return None, external_error(40005, f"创建闲鱼会话失败：{message or '未知错误'}")
    chat_id = ((result.get("data") or {}).get("chat_id") or result.get("chat_id") or "").strip()
    if not chat_id:
        return None, external_error(40005, "创建闲鱼会话失败：响应缺少 chat_id")
    order.chat_id = chat_id
    await session.commit()
    return chat_id, None


async def _connected_client(order: XYOrder) -> tuple[object | None, ExternalApiResponse | None]:
    manager = get_im_session_manager()
    client = manager.clients.get(order.account_id)
    if client is not None and client.is_connected:
        return client, None
    try:
        client = await manager.get_or_connect(order.account_id)
    except Exception as exc:
        logger.warning(f"公开发货自动连接 IM 失败 account={order.account_id}: {exc}")
        return None, external_error(40006, f"闲鱼账号 IM 连接失败：{exc}")
    return client, None


def _context(order: XYOrder, chat_id: str) -> dict:
    return {
        "order_no": order.order_no,
        "account_id": order.account_id,
        "buyer_id": order.buyer_id,
        "chat_id": chat_id,
    }


def _decode_message(model: dict, myid: str) -> dict | None:
    message = model.get("message", {}) if isinstance(model, dict) else {}
    extension = message.get("extension", {})
    if isinstance(extension, str):
        try:
            extension = json.loads(extension)
        except (json.JSONDecodeError, TypeError):
            extension = {}
    if not isinstance(extension, dict):
        extension = {}

    sender_raw = str(extension.get("senderUserId", "") or "")
    sender_id = sender_raw.split("@")[0] if "@" in sender_raw else sender_raw
    sender_name = str(extension.get("reminderTitle", "") or "")

    content = message.get("content", {}) if isinstance(message, dict) else {}
    custom = content.get("custom", {}) if isinstance(content, dict) else {}
    encoded = custom.get("data", "") if isinstance(custom, dict) else ""
    text = ""
    images: list[str] = []
    kind = "other"
    if encoded:
        try:
            payload = json.loads(base64.b64decode(encoded).decode("utf-8"))
            content_type = payload.get("contentType")
            if content_type == 1:
                text = str((payload.get("text") or {}).get("text", ""))
                kind = "text"
            elif content_type == 2:
                pics = (payload.get("image") or {}).get("pics") or []
                images = [str(pic.get("url", "")) for pic in pics if isinstance(pic, dict) and pic.get("url")]
                kind = "image"
        except (ValueError, TypeError, json.JSONDecodeError):
            pass

    return {
        "sender_id": sender_id,
        "sender_name": sender_name,
        "is_self": bool(myid) and sender_id == myid,
        "type": kind,
        "text": text,
        "images": images,
        "time": message.get("createAt") or message.get("time") or model.get("createAt") or 0,
    }


@router.post("/send-text", response_model=ExternalApiResponse)
async def send_text(
    payload: SendTextRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ExternalApiResponse:
    """按订单号向买家发送文本消息。"""
    order, error = await _resolve_order(session, payload.secret_key, payload.order_no)
    if error:
        return error
    chat_id, error = await _ensure_chat(order, session)
    if error:
        return error
    client, error = await _connected_client(order)
    if error:
        return error
    text = payload.text.strip()
    if not text:
        return external_error(40008, "消息内容不能为空")
    try:
        result = await client.send_text_message(cid=chat_id, to_user_id=order.buyer_id, text=text)
    except Exception as exc:
        logger.warning(f"公开发货文本发送失败 order={order.order_no}: {exc}")
        return external_error(40007, f"发送失败：{exc}")
    return ExternalApiResponse(
        success=True,
        code=200,
        message="发送成功",
        data={"messageId": (result or {}).get("messageId", ""), **_context(order, chat_id)},
    )


@router.post("/send-image", response_model=ExternalApiResponse)
async def send_image(
    secret_key: str = Form(...),
    order_no: str = Form(...),
    image: UploadFile = File(...),
    session: AsyncSession = Depends(get_db_session),
) -> ExternalApiResponse:
    """按订单号向买家发送图片消息。"""
    order, error = await _resolve_order(session, secret_key, order_no)
    if error:
        return error
    chat_id, error = await _ensure_chat(order, session)
    if error:
        return error
    client, error = await _connected_client(order)
    if error:
        return error
    if not image.content_type or not image.content_type.startswith("image/"):
        return external_error(40009, "请上传图片文件")
    data = await image.read()
    if not data:
        return external_error(40009, "上传文件为空")
    if len(data) > _MAX_IMAGE_SIZE:
        return external_error(40009, "图片大小不能超过10MB")

    temp_path = None
    try:
        suffix = os.path.splitext(image.filename or "")[1] or ".png"
        fd, temp_path = tempfile.mkstemp(suffix=suffix)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        width, height = 1280, 720
        try:
            with Image.open(temp_path) as opened:
                width, height = opened.size
        except Exception:
            pass
        uploader = ImageUploader(client.cookies_str)
        async with uploader:
            cdn_url = await uploader.upload_image(temp_path)
        if not cdn_url:
            return external_error(40010, "图片上传闲鱼 CDN 失败，请检查账号 Cookie")
        result = await client.send_image_message(
            cid=chat_id,
            to_user_id=order.buyer_id,
            image_url=cdn_url,
            width=width,
            height=height,
        )
    except Exception as exc:
        logger.warning(f"公开发货图片发送失败 order={order.order_no}: {exc}")
        return external_error(40007, f"发送失败：{exc}")
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
    return ExternalApiResponse(
        success=True,
        code=200,
        message="发送成功",
        data={
            "messageId": (result or {}).get("messageId", ""),
            "imageUrl": cdn_url,
            **_context(order, chat_id),
        },
    )


@router.get("/messages", response_model=ExternalApiResponse)
async def list_messages(
    secret_key: str | None = Query(default=None),
    order_no: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    session: AsyncSession = Depends(get_db_session),
) -> ExternalApiResponse:
    """读取订单对应会话的最近消息，供发货工作台判断客户确认。"""
    order, error = await _resolve_order(session, secret_key, order_no)
    if error:
        return error
    chat_id, error = await _ensure_chat(order, session)
    if error:
        return error
    client, error = await _connected_client(order)
    if error:
        return error
    try:
        body = await client.get_messages(cid=chat_id, limit=limit)
    except Exception as exc:
        logger.warning(f"公开发货消息读取失败 order={order.order_no}: {exc}")
        return external_error(40007, f"读取失败：{exc}")
    models = body.get("userMessageModels", []) if isinstance(body, dict) else []
    messages = []
    for model in models:
        parsed = _decode_message(model, client.myid)
        if parsed:
            messages.append(parsed)
    messages.sort(key=lambda item: item.get("time") or 0)
    return ExternalApiResponse(
        success=True,
        code=200,
        message="读取成功",
        data={"messages": messages, **_context(order, chat_id)},
    )
