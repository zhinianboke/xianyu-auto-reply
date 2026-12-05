"""
卡券发货内容获取服务（公共版）

功能：
1. 按卡券类型（text/data/api/image）统一生成发货内容
2. API 类型卡券的 HTTP 拉取（含动态参数替换与重试）
3. 提供给提货接口（backend-web）按对接卡券取内容使用

说明：
    自动发货（websocket 服务）有自己的一套带 IM 上下文的取卡流程，
    本模块面向"无闲鱼订单"的提货场景，只负责把一张卡券转换成纯文本发货内容，
    不涉及 IM 发送、确认发货、免拼等闲鱼订单相关逻辑。
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, Optional

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models.card import Card
from common.services.card_api import CardApiBody, parse_card_api_config, request_api_card_content
from common.services.delivery_utils import (
    process_delivery_content_with_description,
    recursive_replace_params,
    replace_order_context_variables,
)
from common.db.query_conditions import not_deleted


async def consume_batch_data(session: AsyncSession, card_id: int) -> Optional[str]:
    """消费批量数据卡券的一条数据（行锁，防止并发重复派发）

    从卡券 data_content 中取出第一行并删除，使用 SELECT ... FOR UPDATE 行锁，
    保证同一张卡券在并发消费时被串行化。调用方需保证在同一事务内执行，
    行锁在事务提交或回滚时释放。

    Args:
        session: 数据库会话（调用方负责事务边界）
        card_id: 卡券ID

    Returns:
        消费的数据内容；无数据时返回 None
    """
    stmt = select(Card).where(Card.id == card_id, not_deleted(Card), Card.enabled == True).with_for_update()
    result = await session.execute(stmt)
    card = result.scalars().first()

    if not card or not card.data_content:
        logger.warning(f"卡券 {card_id} 不存在或没有批量数据")
        return None

    lines = [line.strip() for line in card.data_content.split('\n') if line.strip()]
    if not lines:
        logger.warning(f"卡券 {card_id} 批量数据已用完")
        return None

    consumed_data = lines[0]
    remaining_lines = lines[1:]
    card.data_content = '\n'.join(remaining_lines) if remaining_lines else ''
    await session.flush()

    logger.info(f"卡券 {card_id} 消费数据成功，剩余 {len(remaining_lines)} 条")
    return consumed_data


async def get_api_card_content(
    api_config: Any,
    context: Optional[Dict[str, str]] = None,
) -> str:
    """使用提货上下文构造 API 请求体，返回卡券内容；失败抛出 CardApiError。"""
    config = parse_card_api_config(api_config)

    async def render_body(body: CardApiBody) -> CardApiBody:
        """用真实提货上下文替换 JSON 请求体中的占位符。"""
        return _build_api_params(body, context or {})

    return await request_api_card_content(config, render_body=render_body)


def _build_api_params(params: CardApiBody, context: Dict[str, str]) -> CardApiBody:
    """构建 API POST 参数，替换其中的占位符

    Args:
        params: 原始参数（含占位符）
        context: 上下文映射，提货场景包含 order_id/item_id/buyer_id/spec_name/spec_value 等

    Returns:
        替换后的参数
    """
    param_mapping = {
        'order_id': context.get('order_id', ''),
        'item_id': context.get('item_id', ''),
        'buyer_id': context.get('buyer_id', ''),
        'spec_name': context.get('spec_name', ''),
        'spec_value': context.get('spec_value', ''),
        'order_amount': context.get('order_amount', ''),
        'order_quantity': context.get('order_quantity', ''),
        'timestamp': str(int(time.time())),
    }
    return recursive_replace_params(params, param_mapping)


async def build_delivery_content(
    session: AsyncSession,
    card: Card,
    context: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """按卡券类型生成纯文本发货内容（提货场景）

    各类型处理：
    - text：固定文字
    - data：消费一条批量数据（行锁）
    - api：调用外部接口拉取
    - image：返回图片URL（提货为纯文本，约定将图片URL作为文本返回）

    图片URL（image_url / image_urls）与备注（description）会拼接到文本内容中，
    备注支持 {DELIVERY_CONTENT} 及订单上下文变量替换。

    Args:
        session: 数据库会话（data 类型消费库存需在同一事务内）
        card: 卡券对象
        context: 订单上下文（提货时为虚拟订单号等），用于变量替换与 API 参数

    Returns:
        发货内容文本；库存为空等情况返回 None，API 请求失败抛出 CardApiError。
    """
    if card.is_deleted or not card.enabled:
        logger.warning(f"卡券 {card.id} 已删除或停用，无法获取发货内容")
        return None
    context = context or {}
    card_type = card.type
    text_content: Optional[str] = None

    if card_type == 'text':
        text_content = card.text_content
    elif card_type == 'data':
        text_content = await consume_batch_data(session, card.id)
        if text_content is None:
            logger.warning(f"卡券 {card.id} 批量数据已用完，提货失败")
            return None
    elif card_type == 'api':
        text_content = await get_api_card_content(card.api_config, context)
    elif card_type == 'image':
        # 图片类型本身无文字内容，下方统一处理图片URL拼接
        text_content = None
    else:
        logger.warning(f"卡券 {card.id} 类型 {card_type} 不支持提货")
        return None

    # 收集图片URL
    image_urls: list[str] = []
    if card.image_urls:
        try:
            parsed = json.loads(card.image_urls)
            if isinstance(parsed, list):
                image_urls = [u for u in parsed if u]
        except (json.JSONDecodeError, TypeError):
            image_urls = []
    if not image_urls and card.image_url:
        image_urls = [card.image_url]

    card_description = card.description or ''

    # 组装文本部分
    if text_content:
        text_part = process_delivery_content_with_description(text_content, card_description, context)
    elif card_description:
        text_part = replace_order_context_variables(card_description, context)
    else:
        text_part = ''

    # 纯文本返回：将图片URL以换行附加在内容后
    parts = []
    if text_part:
        parts.append(text_part)
    if image_urls:
        parts.append('\n'.join(image_urls))

    if not parts:
        logger.warning(f"卡券 {card.id} 没有可发货的内容（文字/图片/备注均为空）")
        return None

    return '\n'.join(parts)
