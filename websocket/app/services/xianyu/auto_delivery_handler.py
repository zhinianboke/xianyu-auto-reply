"""
自动发货处理模块
负责处理自动发货相关的所有逻辑，包括：
- 发货触发检测
- 发货内容获取（API、文本、批量数据、图片）
- 发货确认
- 免拼发货
- 发货冷却检查
- 亦凡API委托给YifanApiHandler处理
"""

import asyncio
import json
import os
import time
import hashlib
import aiohttp
from decimal import Decimal, InvalidOperation
from functools import partial
from loguru import logger
from sqlalchemy import select

from app.services.shipping import ConfirmShippingService, FreeshippingService
from app.services.xianyu.delivery_utils import (
    process_delivery_content_with_description,
    replace_order_context_variables as _replace_order_context_variables,
    recursive_replace_params
)
from app.services.xianyu.delivery_precheck import DeliveryPrecheckMixin
from app.services.xianyu.internal_card_delivery import consume_authorized_dock_data, load_authorized_delivery_card
from app.services.xianyu.order_dock_delivery import (
    DeliveryCardBinding,
    DeliveryCardSelection,
    DockDeliveryBlocked,
    delivery_card_binding,
    get_order_dock_delivery_error,
    hold_order_dock_delivery,
    require_delivery_dock_codes,
    require_order_dock_delivery,
    select_automatic_delivery_card,
)
from app.services.xianyu.yifan_api_handler import YifanApiHandler
from common.core.config import get_settings
from common.db.compat import db_manager
from common.db.redis_client import release_delivery_lock, try_acquire_delivery_lock
from common.db.session import async_session_maker
from common.models.agent_order import AgentOrder
from common.models.card import Card as CardModel
from common.models.dock_record import DockRecord
from common.models.system_setting import SystemSetting
from common.models.xy_order import XYOrder
from common.services.card_access import CardAccessError
from common.services.card_api import CardApiBody, CardApiConfigurationError, CardApiError, parse_card_api_config, request_api_card_content
from common.services.card_consumption_errors import CardConsumptionConfigurationError
from common.services.agent_delivery_settlement import AgentSettlementCommitUncertainError, settle_agent_deliveries
from common.services.order_delivery_result import has_incomplete_delivery
from common.services.order_service import OrderDetailService, OrderService
from common.services.settlement_service import SettlementService
from common.utils.fish_nick_utils import get_buyer_fish_nick
from common.utils.xianyu_utils import trans_cookies
from common.db.query_conditions import not_deleted


# “卡券发送成功再确认发货”开关开启时，确认发货前同步等待服务端回执的最长超时（秒）。
# 闲鱼对违规内容会快速返回带 reason 的拦截响应；正常消息服务端通常不回带相同 mid 的响应，
# 故超时按“未拦截、视为已送达”处理，可通过环境变量 SEND_BEFORE_CONFIRM_WAIT_TIMEOUT 调整。
SEND_BEFORE_CONFIRM_WAIT_TIMEOUT = float(os.getenv('SEND_BEFORE_CONFIRM_WAIT_TIMEOUT', '8'))

# 发货前金额刷新必须为后续预检查和发货流程留出时间，
# 避免调用方 HTTP 超时（当前为 30 秒）后重试同一订单。
DELIVERY_AMOUNT_REFRESH_TIMEOUT = 15.0


class AutoDeliveryHandler(DeliveryPrecheckMixin):
    """自动发货处理器"""
    
    def __init__(self, parent):
        """
        初始化自动发货处理器
        
        Args:
            parent: XianyuLive实例，用于访问共享资源
        """
        self.parent = parent
        # 初始化亦凡API处理器
        self._yifan_api_handler = YifanApiHandler(self)
        # 最近一次发货失败原因（用于记录到数据库）
        self._last_delivery_fail_reason = None
        # 最近一次获取的买家闲鱼明文昵称（pre_check 阶段获取，供写库及备注/API 变量复用）
        self._current_buyer_fish_nick = None
    
    # ==================== 属性代理 ====================
    
    @property
    def cookie_id(self):
        return self.parent.cookie_id
    
    @property
    def cookies_str(self):
        return self.parent.cookies_str
    
    @cookies_str.setter
    def cookies_str(self, value):
        self.parent.cookies_str = value
    
    @property
    def cookies(self):
        return self.parent.cookies
    
    @cookies.setter
    def cookies(self, value):
        self.parent.cookies = value
    
    @property
    def session(self):
        return self.parent.session
    
    @property
    def current_token(self):
        return self.parent.current_token
    
    @current_token.setter
    def current_token(self, value):
        self.parent.current_token = value
    
    @property
    def last_token_refresh_time(self):
        return self.parent.last_token_refresh_time
    
    @last_token_refresh_time.setter
    def last_token_refresh_time(self, value):
        self.parent.last_token_refresh_time = value
    
    @property
    def token_refresh_interval(self):
        return self.parent.token_refresh_interval
    
    @property
    def ws(self):
        return self.parent.ws
    
    @property
    def delivery_sent_orders(self):
        return self.parent.delivery_sent_orders
    
    @property
    def last_delivery_time(self):
        return self.parent.last_delivery_time
    
    @property
    def delivery_cooldown(self):
        return self.parent.delivery_cooldown
    
    @property
    def order_status_handler(self):
        return getattr(self.parent, 'order_status_handler', None)
    
    @property
    def _order_locks(self):
        return self.parent._order_locks
    
    @property
    def _lock_usage_times(self):
        return self.parent._lock_usage_times
    
    @property
    def _lock_hold_info(self):
        return self.parent._lock_hold_info
    
    @property
    def confirmed_orders(self):
        return self.parent.confirmed_orders
    
    @property
    def order_confirm_cooldown(self):
        return self.parent.order_confirm_cooldown
    
    @property
    def yifan_account_lock(self):
        return self.parent.yifan_account_lock
    
    @property
    def yifan_account_waiting(self):
        return self.parent.yifan_account_waiting
    
    # ==================== 辅助方法代理 ====================
    
    def _safe_str(self, obj):
        return self.parent._safe_str(obj)
    
    def _handle_response_cookies(self, response) -> None:
        """处理响应中的set-cookie，更新本地cookie
        
        令牌过期时服务端会在响应头中返回新的cookie（包含新的_m_h5_tk），
        存储后重试请求即可使用新的token签名
        
        Args:
            response: HTTP响应对象
        """
        try:
            from common.utils.xianyu_utils import trans_cookies
            
            if 'set-cookie' in response.headers:
                new_cookies = {}
                for cookie in response.headers.getall('set-cookie', []):
                    if '=' in cookie:
                        name, value = cookie.split(';')[0].split('=', 1)
                        new_cookies[name.strip()] = value.strip()
                
                if new_cookies:
                    existing_cookies = trans_cookies(self.cookies_str)
                    existing_cookies.update(new_cookies)
                    self.cookies_str = '; '.join([f"{k}={v}" for k, v in existing_cookies.items()])
                    self.cookies = existing_cookies
                    logger.info(f"【{self.cookie_id}】已从响应中更新Cookie（含{len(new_cookies)}个字段）")
        except Exception as e:
            logger.warning(f"【{self.cookie_id}】处理响应Cookie失败: {self._safe_str(e)}")
    
    async def create_session(self):
        return await self.parent.create_session()
    
    async def send_msg(self, websocket, chat_id, send_user_id, content):
        return await self.parent.send_msg(websocket, chat_id, send_user_id, content)
    
    async def send_image_msg(self, websocket, chat_id, send_user_id, image_url, card_id=None, keyword=None,
                             default_reply_item_id=None, image_index=None, **kwargs):
        """委托账号发送图片，透传代销发货校验回调。"""
        return await self.parent.send_image_msg(websocket, chat_id, send_user_id, image_url, card_id=card_id,
                                              keyword=keyword, default_reply_item_id=default_reply_item_id,
                                              image_index=image_index, **kwargs)
    
    async def _send_msg_with_retry(self, websocket, chat_id: str, send_user_id: str,
                                    content: str, max_retries: int = 5, retry_delay: int = 2, *, before_send=None) -> dict:
        """发送文本消息（带重试机制）
        
        失败后等待指定秒数再重试，重试时尝试获取最新的WebSocket连接（可能已重连）。
        
        Args:
            websocket: WebSocket连接
            chat_id: 会话ID
            send_user_id: 接收者用户ID
            content: 消息内容
            max_retries: 最大重试次数
            retry_delay: 重试间隔（秒）
            before_send: 每次实际发送前执行的异步授权回调；抛错即退出，不重试。
            
        Returns:
            发送结果字典
        """
        current_ws = websocket
        result = None
        for attempt in range(max_retries + 1):
            if before_send is not None:
                guard = before_send()
                if hasattr(guard, "__aenter__"):
                    async with guard:
                        result = await self.send_msg(current_ws, chat_id, send_user_id, content)
                elif await guard is False:
                    return {"success": False, "mode": "text", "content": content,
                            "error_message": "发送前校验未通过，已停止发送"}
                else:
                    result = await self.send_msg(current_ws, chat_id, send_user_id, content)
            else:
                result = await self.send_msg(current_ws, chat_id, send_user_id, content)
            if isinstance(result, dict) and result.get("success"):
                if attempt > 0:
                    logger.info(f"【{self.cookie_id}】消息重试第{attempt}次发送成功: {content[:30]}...")
                return result
            # 最后一次不再重试
            if attempt >= max_retries:
                break
            error_msg = result.get("error_message", "未知错误") if isinstance(result, dict) else "返回值异常"
            logger.warning(f"【{self.cookie_id}】发送消息失败(第{attempt+1}次): {error_msg}，{retry_delay}秒后重试...")
            await asyncio.sleep(retry_delay)
            # 重试时尝试获取最新的WebSocket连接（连接可能已重建）
            try:
                latest_ws = self.ws
                if latest_ws is not None and latest_ws != current_ws:
                    current_ws = latest_ws
                    logger.info(f"【{self.cookie_id}】检测到新的WebSocket连接，使用新连接重试")
            except Exception:
                pass
        return result or {"success": False, "mode": "text", "content": content, "error_message": "重试耗尽仍失败"}
    
    async def _send_image_msg_with_retry(self, websocket, chat_id: str, send_user_id: str,
                                          image_url: str, max_retries: int = 5, retry_delay: int = 2,
                                          **kwargs) -> dict:
        """发送图片消息（带重试机制）
        
        Args:
            websocket: WebSocket连接
            chat_id: 会话ID
            send_user_id: 接收者用户ID
            image_url: 图片URL
            max_retries: 最大重试次数
            retry_delay: 重试间隔（秒）
            **kwargs: 传递给 send_image_msg 的其他参数
            
        Returns:
            发送结果字典
        """
        current_ws = websocket
        result = None
        for attempt in range(max_retries + 1):
            result = await self.send_image_msg(current_ws, chat_id, send_user_id, image_url, **kwargs)
            if isinstance(result, dict) and result.get("success"):
                if attempt > 0:
                    logger.info(f"【{self.cookie_id}】图片重试第{attempt}次发送成功: {image_url[:50]}...")
                return result
            if attempt >= max_retries:
                break
            error_msg = result.get("error_message", "未知错误") if isinstance(result, dict) else "返回值异常"
            logger.warning(f"【{self.cookie_id}】发送图片失败(第{attempt+1}次): {error_msg}，{retry_delay}秒后重试...")
            await asyncio.sleep(retry_delay)
            try:
                latest_ws = self.ws
                if latest_ws is not None and latest_ws != current_ws:
                    current_ws = latest_ws
                    logger.info(f"【{self.cookie_id}】检测到新的WebSocket连接，使用新连接重试")
            except Exception:
                pass
        return result or {"success": False, "mode": "image", "image_url": image_url, "error_message": "重试耗尽仍失败"}
    
    async def _send_text_with_separator(self, websocket, chat_id: str, send_user_id: str, text: str,
                                        msg_time: str = "", user_url: str = "", send_results: list = None,
                                        *, before_send=None) -> bool:
        """发送文本消息，支持 ###### 分隔符拆分为多条消息
        
        Args:
            websocket: WebSocket连接
            chat_id: 会话ID
            send_user_id: 接收者用户ID
            text: 消息内容
            msg_time: 消息时间（用于日志）
            user_url: 用户URL（用于日志）
            before_send: 每段内容及重试发出前重新校验；失败时停止剩余内容。
            
        Returns:
            是否全部发送成功
        """
        all_success = True
        # 检查是否包含分隔符
        if '######' in text:
            messages = [msg.strip() for msg in text.split('######') if msg.strip()]
            logger.info(f"【{self.cookie_id}】检测到分隔符，拆分为 {len(messages)} 条消息")
            
            for i, msg in enumerate(messages):
                result = await self._send_msg_with_retry(websocket, chat_id, send_user_id, msg, before_send=before_send)
                if send_results is not None and isinstance(result, dict):
                    send_results.append(result)
                send_ok = isinstance(result, dict) and result.get("success", False)
                if send_ok:
                    if msg_time and user_url:
                        logger.info(f'[{msg_time}] 【自动发货文字】第 {i+1}/{len(messages)} 条已向 {user_url} 发送: {msg[:50]}...')
                    else:
                        logger.info(f"【{self.cookie_id}】发送文本消息 {i+1}/{len(messages)}: {msg[:50]}...")
                else:
                    all_success = False
                    error_msg = result.get("error_message", "未知错误") if isinstance(result, dict) else "返回值异常"
                    if msg_time and user_url:
                        logger.error(f'[{msg_time}] 【自动发货文字】第 {i+1}/{len(messages)} 条发送失败(已重试5次): {error_msg}')
                    else:
                        logger.error(f"【{self.cookie_id}】发送文本消息 {i+1}/{len(messages)} 失败(已重试5次): {error_msg}")
                
                # 多条消息之间添加短暂延迟
                if i < len(messages) - 1:
                    await asyncio.sleep(0.5)
        else:
            # 单条消息直接发送
            result = await self._send_msg_with_retry(websocket, chat_id, send_user_id, text, before_send=before_send)
            if send_results is not None and isinstance(result, dict):
                send_results.append(result)
            send_ok = isinstance(result, dict) and result.get("success", False)
            if send_ok:
                if msg_time and user_url:
                    logger.info(f'[{msg_time}] 【自动发货文字】已向 {user_url} 发送: {text[:50]}...')
                else:
                    logger.info(f"【{self.cookie_id}】发送文本消息: {text[:50]}...")
            else:
                all_success = False
                error_msg = result.get("error_message", "未知错误") if isinstance(result, dict) else "返回值异常"
                if msg_time and user_url:
                    logger.error(f'[{msg_time}] 【自动发货文字】发送失败(已重试5次): {error_msg}')
                else:
                    logger.error(f"【{self.cookie_id}】发送文本消息失败(已重试5次): {error_msg}")
        return all_success
    
    async def send_notification(self, send_user_name, send_user_id, content, item_id, chat_id):
        """发送通知 - 直接调用NotificationManager"""
        try:
            from app.services.xianyu.notification_manager import NotificationManager
            notification_manager = NotificationManager(self.cookie_id)
            return await notification_manager.send_notification(send_user_name, send_user_id, content, item_id, chat_id)
        except Exception as e:
            logger.error(f"【{self.cookie_id}】发送通知失败: {self._safe_str(e)}")
    
    async def _update_delivery_fail_reason(self, order_no: str, fail_reason: str):
        """更新订单发货失败原因到数据库"""
        try:
            from common.services.order_service import OrderService
            from common.db.session import async_session_maker
            async with async_session_maker() as db_session:
                order_service = OrderService(db_session)
                await order_service.update_order_delivery_fail_reason(order_no, fail_reason)
                logger.info(f"【{self.cookie_id}】订单 {order_no} 发货失败原因已记录")
        except Exception as e:
            logger.error(f"【{self.cookie_id}】更新订单发货失败原因失败: {self._safe_str(e)}")

    async def _refresh_order_amount_before_delivery(
        self,
        order_id: str,
        item_id: str = None,
        buyer_id: str = None,
    ) -> bool:
        """发货前刷新订单详情并确认金额为正数。

        订单状态消息的详情拉取是异步的，自动发货可能在金额写入数据库前开始。
        该方法只由实际发货入口调用，用订单详情接口完成一次带令牌重试的刷新，
        随后重新读取数据库，避免用过期的 0 元缓存拦截正常订单。

        Args:
            order_id: 订单号
            item_id: 商品ID
            buyer_id: 买家ID

        Returns:
            刷新后订单金额大于 0 返回 True，否则返回 False。
        """
        try:
            detail_service = OrderDetailService(self.cookie_id, self.cookies_str)
            refreshed = await asyncio.wait_for(
                detail_service.fetch_and_update_order_detail(
                    order_id=order_id,
                    item_id=item_id,
                    buyer_id=buyer_id,
                ),
                timeout=DELIVERY_AMOUNT_REFRESH_TIMEOUT,
            )
            # 详情接口令牌过期重试后可能拿到新Cookie，立即同步到当前实例，
            # 确保后续免拼/确认发货使用新令牌，而不是继续使用旧Cookie。
            if detail_service.cookies_str and detail_service.cookies_str != self.cookies_str:
                self.cookies_str = detail_service.cookies_str
                self.cookies = trans_cookies(detail_service.cookies_str)
                logger.info(f"【{self.cookie_id}】订单 {order_id} 发货前刷新已同步最新Cookie")
            if not refreshed:
                logger.warning(f"【{self.cookie_id}】订单 {order_id} 发货前刷新订单详情未成功")
        except asyncio.TimeoutError:
            logger.warning(
                f"【{self.cookie_id}】订单 {order_id} 发货前刷新订单详情超时"
            )
        except Exception as e:
            logger.warning(
                f"【{self.cookie_id}】订单 {order_id} 发货前刷新订单详情异常: {self._safe_str(e)}"
            )

        try:
            latest_order = db_manager.get_order_by_id(order_id)
            latest_amount = latest_order.get("amount") if latest_order else None
            if latest_amount is not None and Decimal(str(latest_amount)) > 0:
                logger.info(
                    f"【{self.cookie_id}】订单 {order_id} 发货前刷新金额成功: {latest_amount}"
                )
                return True
        except (InvalidOperation, TypeError, ValueError) as e:
            logger.warning(
                f"【{self.cookie_id}】订单 {order_id} 发货前刷新金额解析失败: {self._safe_str(e)}"
            )
        except Exception as e:
            logger.warning(
                f"【{self.cookie_id}】订单 {order_id} 发货前读取最新金额异常: {self._safe_str(e)}"
            )

        return False

    async def _ensure_order_amount_before_delivery(
        self,
        order_id: str,
        item_id: str = None,
        buyer_id: str = None,
    ) -> bool:
        """发货前检查订单金额，必要时刷新订单详情。

        正常金额不会调用详情接口；只有数据库金额明确为 0 或负数时才刷新。
        订单不存在或金额为空时沿用原有流程，避免影响尚未完成建档的消息场景。

        Args:
            order_id: 订单号
            item_id: 商品ID
            buyer_id: 买家ID

        Returns:
            金额有效或无需执行金额校验返回 True，否则返回 False。
        """
        try:
            order_info = db_manager.get_order_by_id(order_id)
            if not order_info:
                return True

            order_amount = order_info.get('amount')
            if order_amount is None:
                return True

            if Decimal(str(order_amount)) > 0:
                return True
        except (InvalidOperation, TypeError, ValueError) as e:
            logger.warning(
                f"【{self.cookie_id}】订单 {order_id} 金额解析失败，拦截发货: {self._safe_str(e)}"
            )
            return False
        except Exception as e:
            logger.warning(
                f"【{self.cookie_id}】订单 {order_id} 发货前读取金额异常，拦截发货: {self._safe_str(e)}"
            )
            return False

        logger.warning(
            f"【{self.cookie_id}】订单 {order_id} 当前金额为 {order_amount}，发货前刷新订单详情"
        )
        return await self._refresh_order_amount_before_delivery(
            order_id=order_id,
            item_id=item_id,
            buyer_id=buyer_id,
        )

    async def send_delivery_failure_notification(self, send_user_name, send_user_id, item_id, error_message,
                                                 chat_id, order_id=None):
        """发送发货通知 - 直接调用NotificationManager"""
        try:
            from app.services.xianyu.notification_manager import NotificationManager
            notification_manager = NotificationManager(self.cookie_id)
            return await notification_manager.send_delivery_failure_notification(
                send_user_name,
                send_user_id,
                item_id,
                error_message,
                chat_id,
                order_id=order_id,
            )
        except Exception as e:
            logger.error(f"【{self.cookie_id}】发送发货通知失败: {self._safe_str(e)}")
    
    async def _record_delivery_log(self, chat_id: str, item_id: str, sender_user_id: str,
                                    sender_user_name: str, msg_time: str, order_id: str,
                                    delivery_contents: list, send_results: list,
                                    any_send_failed: bool,
                                    defer_send_status_writeback: bool = False,
                                    *, delivery_stop_reason: str | None = None,
                                    configuration_changed: bool = False,
                                    settlement_fail_reason: str | None = None) -> dict | None:
        """将自动发货的发送结果写入消息日志表
        
        Args:
            chat_id: 会话ID
            item_id: 商品ID
            sender_user_id: 买家用户ID
            sender_user_name: 买家用户名
            msg_time: 消息时间
            order_id: 订单号
            delivery_contents: 发货内容列表
            send_results: 每条消息的实际发送结果
            any_send_failed: 是否有发送失败
            defer_send_status_writeback: 是否延后发送状态回写。
                开启“卡券发送成功再确认发货”开关时置 True：不在此起后台回写任务，
                而是返回上下文（log_service/log_id/待确认的 future），交由确认发货前的
                同步等待统一判定并回写，避免后台任务与同步等待争用同一个 send_future。
            delivery_stop_reason: 已取部分卡券后停止的原因；业务处理失败与实际发送状态分别记录。
            configuration_changed: 是否因卡券配置异常中断。
            settlement_fail_reason: 已取对接卡券结算失败原因，不改变真实消息发送状态。

        Returns:
            defer_send_status_writeback=True 且存在待确认 future 时返回回写上下文 dict；
            其余情况返回 None。
        """
        try:
            from app.services.xianyu.auto_reply_log_service import AutoReplyLogService
            
            # 统计成功/失败数
            success_count = sum(1 for r in send_results if r.get("success"))
            fail_count = len(send_results) - success_count
            
            # 合并发货内容用于展示（去掉内部标记前缀）
            display_contents = []
            for content in delivery_contents:
                if content.startswith("__DELIVERY_WITH_IMAGES__"):
                    display_contents.append("[图文发货]")
                elif content.startswith("__MULTI_IMAGE_SEND__"):
                    display_contents.append("[多图片发货]")
                elif content.startswith("__IMAGE_SEND__"):
                    display_contents.append("[图片发货]")
                else:
                    display_contents.append(content[:200])
            
            # 提取失败原因
            error_message = None
            if any_send_failed:
                errors = [r.get("error_message", "发送失败") for r in send_results if not r.get("success")]
                error_message = "；".join(errors[:3]) if errors else "部分消息发送失败"
            if delivery_stop_reason:
                error_message = "；".join(filter(None, (delivery_stop_reason, error_message)))
            if settlement_fail_reason:
                error_message = "；".join(filter(None, (settlement_fail_reason, error_message)))

            # 发送状态：发送层（WebSocket 发送）失败直接判定 failed；
            # 全部发出成功则先置 unknown，由后台任务等服务端响应后回写 success/failed
            send_status = "failed" if any_send_failed else "unknown"
            send_fail_reason = error_message if any_send_failed else None
            # 收集本次发出文本消息的 (future, mid)，供异步检测是否被安全拦截
            pending_send_waiters = [
                (r.get("send_future"), r.get("mid"))
                for r in send_results
                if r.get("send_future") is not None
            ]

            log_payload = {
                "sender_user_id": sender_user_id,
                "sender_user_name": sender_user_name,
                "source_message": f"[自动发货] 订单: {order_id}",
                "chat_id": chat_id,
                "item_id": item_id or None,
                "order_no": order_id or None,
                "msg_time": msg_time,
                "process_status": "failed" if any_send_failed or delivery_stop_reason or settlement_fail_reason else "success",
                "decision_reason": "auto_delivery",
                "reply_strategy": "auto_delivery",
                "reply_mode": "text",
                "reply_text": "\n---\n".join(display_contents),
                "error_message": error_message,
                "send_status": send_status,
                "send_fail_reason": send_fail_reason,
                "send_result_json": send_results,
                "context_snapshot": {
                    "order_id": order_id,
                    "delivery_count": len(delivery_contents),
                    "send_success": success_count,
                    "send_fail": fail_count,
                    "delivery_configuration_changed": configuration_changed,
                    "agent_settlement_failed": bool(settlement_fail_reason),
                },
            }

            log_service = AutoReplyLogService(self.cookie_id)
            log_id = await log_service.record_message(log_payload)
            if log_id:
                logger.info(f"【{self.cookie_id}】自动发货消息日志已记录: 成功{success_count}/失败{fail_count}")
            else:
                logger.error(
                    f"【{self.cookie_id}】自动发货审计日志写入失败，未生成日志记录: "
                    f"成功{success_count}/失败{fail_count}"
                )

            # 发出成功且日志写入成功时，处理服务端响应并回写发送状态
            if log_id and not any_send_failed and pending_send_waiters:
                if defer_send_status_writeback:
                    # 开关“卡券发送成功再确认发货”开启：改由确认发货前的同步等待统一判定并回写，
                    # 此处不再起后台回写任务，避免两处争用同一个 send_future
                    return {
                        "log_service": log_service,
                        "log_id": log_id,
                        "pending_send_waiters": pending_send_waiters,
                    }
                # 默认：起后台任务异步等待发送结果并回写发送状态（不阻塞发货主流程）
                self._spawn_delivery_send_status_writeback(log_service, log_id, pending_send_waiters)
        except Exception as e:
            logger.error(f"【{self.cookie_id}】写入自动发货消息日志失败: {self._safe_str(e)}")
        return None

    def _spawn_delivery_send_status_writeback(
        self, log_service, log_id: int, waiters: list
    ) -> None:
        """起后台任务：异步等待自动发货的发送结果并回写日志发送状态

        不阻塞发货主流程。复用实例的任务追踪器创建后台任务。

        Args:
            log_service: 日志服务实例（复用同一个，避免重复构造）
            log_id: 日志主键ID
            waiters: 本次发出消息的 (send_future, mid) 列表
        """
        try:
            # handler 自身无任务追踪器，复用 parent（XianyuAsync）的追踪任务创建方法
            self.parent._create_tracked_task(
                self._writeback_delivery_send_status(log_service, log_id, waiters)
            )
        except Exception as e:
            logger.warning(f"【{self.cookie_id}】启动发货发送状态回写任务失败 log_id={log_id}: {self._safe_str(e)}")

    async def _writeback_delivery_send_status(
        self, log_service, log_id: int, waiters: list
    ) -> None:
        """等待各发送响应，按结果回写自动发货日志的发送状态

        - 任一消息被服务端拦截（返回 reason）→ send_status=failed，记录失败原因
        - 全部无拦截响应（含正常发送、超时）→ send_status=success

        Args:
            log_service: 日志服务实例
            log_id: 日志主键ID
            waiters: 本次发出消息的 (send_future, mid) 列表
        """
        try:
            wait_fn = getattr(self.parent, "wait_send_reject_reason", None)
            if not callable(wait_fn):
                return
            reasons = []
            for send_future, mid in waiters:
                reason = await wait_fn(send_future, mid)
                if reason:
                    reasons.append(reason)
            if reasons:
                await log_service.safe_update_send_status(log_id, "failed", "；".join(reasons))
                logger.warning(
                    f"【{self.cookie_id}】自动发货发送被拦截 log_id={log_id}: {'；'.join(reasons)}"
                )
            else:
                await log_service.safe_update_send_status(log_id, "success", None)
        except Exception as e:
            logger.warning(f"【{self.cookie_id}】回写发货发送状态异常 log_id={log_id}: {self._safe_str(e)}")

    async def _wait_card_delivery_confirmed(self, send_results: list,
                                            delivery_log_ctx: dict | None,
                                            msg_time: str, order_id: str) -> str | None:
        """开关“卡券发送成功再确认发货”开启时，确认发货前同步等待服务端回执。

        以本次发出消息的 send_future 为准等待服务端响应（不依赖日志是否写入成功），
        并在有日志上下文时同步回写发送状态（替代被跳过的后台回写任务）：
        - 任一被平台拦截（返回 reason，如 CSI_FORBID 安全拦截）→ 回写 failed，返回拦截原因
        - 全部未拦截（含正常发送、服务端未回执超时）→ 回写 success，返回 None

        注意：仅文本消息会注册 send_future，图片消息无回执 future，不参与拦截判定
        （与既有后台回写一致）。

        Args:
            send_results: 本次每条消息的发送结果（含 send_future / mid）
            delivery_log_ctx: _record_delivery_log 延后回写时返回的上下文
                （含 log_service / log_id），日志写入失败时可能为 None
            msg_time: 消息时间（日志用）
            order_id: 订单号（日志用）

        Returns:
            拦截原因明文（被拦截时），未拦截 / 无可等待项返回 None
        """
        waiters = [
            (r.get("send_future"), r.get("mid"))
            for r in (send_results or [])
            if isinstance(r, dict) and r.get("send_future") is not None
        ]
        ctx = delivery_log_ctx or {}
        log_service = ctx.get("log_service")
        log_id = ctx.get("log_id")

        wait_fn = getattr(self.parent, "wait_send_reject_reason", None)
        if not callable(wait_fn) or not waiters:
            return None

        logger.info(
            f'[{msg_time}] 【{self.cookie_id}】卡券发送成功再确认发货：确认发货前等待服务端回执，'
            f'order_id={order_id}，待确认 {len(waiters)} 条，最长等待 {SEND_BEFORE_CONFIRM_WAIT_TIMEOUT} 秒'
        )
        # 并发等待各条消息的服务端回执，使总等待时长收敛到约一个超时（避免多数量订单逐条累加）
        reasons = []
        wait_results = await asyncio.gather(
            *(wait_fn(send_future, mid, timeout=SEND_BEFORE_CONFIRM_WAIT_TIMEOUT)
              for send_future, mid in waiters),
            return_exceptions=True,
        )
        for r in wait_results:
            if isinstance(r, Exception):
                logger.warning(f"【{self.cookie_id}】等待卡券服务端回执异常: {self._safe_str(r)}")
                continue
            if r:
                reasons.append(r)

        # 同步回写日志发送状态（替代被跳过的后台回写任务）
        try:
            if log_service and log_id:
                if reasons:
                    await log_service.safe_update_send_status(log_id, "failed", "；".join(reasons))
                else:
                    await log_service.safe_update_send_status(log_id, "success", None)
        except Exception as e:
            logger.warning(f"【{self.cookie_id}】回写发货发送状态异常 log_id={log_id}: {self._safe_str(e)}")

        return "；".join(reasons) if reasons else None

    def is_lock_held(self, lock_key: str) -> bool:
        return self.parent.is_lock_held(lock_key)
    
    async def _delayed_lock_release(self, lock_key: str, delay_minutes: int = 10):
        return await self.parent._delayed_lock_release(lock_key, delay_minutes)
    
    async def fetch_order_detail_info(self, order_id: str, item_id: str = None, buyer_id: str = None):
        """获取订单详情信息，并同步更新到数据库
        
        获取逻辑（参照旧框架）：
        1. 先检查数据库缓存，如果有完整的规格信息则直接返回
        2. 如果数据库中没有规格信息，通过API获取订单详情
        3. 获取到详情后更新到数据库
        """
        try:
            from common.services.order_service import OrderService
            from common.db.session import async_session_maker
            
            async with async_session_maker() as db_session:
                order_service = OrderService(db_session)
                # 先尝试从数据库获取订单
                existing_order = await order_service.get_order_by_id(order_id)
                
                result = {}
                if existing_order:
                    result = {
                        'spec_name': existing_order.spec_name or '',
                        'spec_value': existing_order.spec_value or '',
                        'amount': existing_order.amount,
                        'quantity': str(existing_order.quantity) if existing_order.quantity else '1',
                        'receiver_name': existing_order.receiver_name or '',
                        'receiver_phone': existing_order.receiver_phone or '',
                        'receiver_address': existing_order.receiver_address or '',
                    }
                    
                    # 如果数据库中已有规格信息，直接返回
                    if result.get('spec_name') and result.get('spec_value'):
                        logger.info(f"【{self.cookie_id}】订单 {order_id} 从数据库获取规格信息: {result['spec_name']}={result['spec_value']}")
                        return result
                
                # 数据库中没有规格信息，通过API获取
                logger.info(f"【{self.cookie_id}】订单 {order_id} 数据库无规格信息，尝试通过API获取...")
                api_result = await self._fetch_order_detail_from_api(order_id)
                
                if api_result:
                    # 更新到数据库
                    await self._update_order_detail_to_db(
                        db_session=db_session,
                        order_id=order_id,
                        item_id=item_id,
                        buyer_id=buyer_id,
                        order_detail=api_result
                    )
                    logger.info(f"【{self.cookie_id}】订单 {order_id} API获取成功: 规格={api_result.get('spec_name')}:{api_result.get('spec_value')}")
                    return api_result
                else:
                    logger.warning(f"【{self.cookie_id}】订单 {order_id} API获取失败")
                    # API获取失败，返回数据库中的数据（可能不完整）
                    return result if result else None
                    
        except Exception as e:
            logger.error(f"【{self.cookie_id}】获取订单详情失败: {self._safe_str(e)}")
            return None
    
    async def _fetch_order_detail_from_api(self, order_id: str, retry_count: int = 0) -> dict:
        """通过API接口获取订单详情
        
        参照旧框架 backend/app/services/order/detail_fetcher.py 实现
        
        Args:
            order_id: 订单号
            retry_count: 当前重试次数
            
        Returns:
            订单详情字典，包含spec_name, spec_value, amount, quantity等
        """
        max_retry = 3
        
        if not self.cookies_str:
            logger.warning(f"【{self.cookie_id}】订单 {order_id} API获取失败：未提供Cookie")
            return None
        
        try:
            import json
            import time
            import aiohttp
            from common.utils.xianyu_utils import trans_cookies, generate_sign
            
            cookies = trans_cookies(self.cookies_str)
            timestamp = str(int(time.time() * 1000))
            data_val = json.dumps({"tid": order_id}, separators=(',', ':'))
            
            # 从Cookie中获取token用于签名
            token = cookies.get('_m_h5_tk', '').split('_')[0] if cookies.get('_m_h5_tk') else ''
            if not token:
                logger.warning(f"【{self.cookie_id}】订单 {order_id} Cookie中未找到_m_h5_tk token")
            
            sign = generate_sign(timestamp, token, data_val)
            
            params = {
                'jsv': '2.7.2',
                'appKey': '34839810',
                't': timestamp,
                'sign': sign,
                'v': '1.0',
                'type': 'originaljson',
                'accountSite': 'xianyu',
                'dataType': 'json',
                'timeout': '20000',
                'api': 'mtop.idle.web.trade.order.detail',
                'sessionOption': 'AutoLoginOnly',
                'spm_cnt': 'a21ybx.order-detail.0.0',
            }
            
            headers = {
                'accept': 'application/json',
                'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
                'content-type': 'application/x-www-form-urlencoded',
                'origin': 'https://www.goofish.com',
                'referer': 'https://www.goofish.com/',
                'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36',
                'cookie': self.cookies_str.replace('\n', '').replace('\r', '') if self.cookies_str else '',
            }
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    'https://h5api.m.goofish.com/h5/mtop.idle.web.trade.order.detail/1.0/',
                    params=params,
                    data={'data': data_val},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=20)
                ) as response:
                    res_json = await response.json()
                    
                    # 处理响应中的set-cookie，更新本地cookie（令牌过期时服务端会返回新cookie）
                    self._handle_response_cookies(response)
                    
                    # 检查响应是否成功
                    ret_list = res_json.get('ret', [])
                    logger.info(f"【{self.cookie_id}】订单 {order_id} API响应: ret={ret_list}")
                    
                    if not any('SUCCESS' in ret for ret in ret_list):
                        logger.warning(f"【{self.cookie_id}】订单 {order_id} API调用失败: {ret_list}")
                        # API失败重试（令牌过期时set-cookie已更新，重试可用新token）
                        if retry_count < max_retry - 1:
                            logger.info(f"【{self.cookie_id}】订单 {order_id} API请求失败，准备重试({retry_count + 1}/{max_retry - 1})...")
                            await asyncio.sleep(0.5)
                            return await self._fetch_order_detail_from_api(order_id, retry_count + 1)
                        return None
                    
                    # 解析返回数据
                    return self._parse_order_detail_response(order_id, res_json)
                    
        except asyncio.TimeoutError:
            logger.warning(f"【{self.cookie_id}】订单 {order_id} API请求超时（第{retry_count + 1}次）")
            if retry_count < max_retry - 1:
                await asyncio.sleep(0.5)
                return await self._fetch_order_detail_from_api(order_id, retry_count + 1)
            return None
        except Exception as e:
            logger.error(f"【{self.cookie_id}】订单 {order_id} API请求异常（第{retry_count + 1}次）: {self._safe_str(e)}")
            if retry_count < max_retry - 1:
                await asyncio.sleep(0.5)
                return await self._fetch_order_detail_from_api(order_id, retry_count + 1)
            return None
    
    def _parse_order_detail_response(self, order_id: str, res_json: dict) -> dict:
        """解析API返回的订单详情数据
        
        Args:
            order_id: 订单号
            res_json: API返回的JSON数据
            
        Returns:
            解析后的订单详情字典
        """
        try:
            data = res_json.get('data', {})
            components = data.get('components', [])
            
            result = {
                'spec_name': '',
                'spec_value': '',
                'quantity': '1',
                'amount': '',
                'receiver_name': '',
                'receiver_phone': '',
                'receiver_address': '',
            }
            
            for component in components:
                render_type = component.get('render', '')
                comp_data = component.get('data', {})
                
                # 解析订单信息（包含商品信息）
                if render_type == 'orderInfoVO':
                    item_info = comp_data.get('itemInfo', {})
                    
                    # 获取数量
                    buy_amount = item_info.get('buyAmount', '1')
                    result['quantity'] = str(buy_amount)
                    
                    # 获取价格
                    price = item_info.get('price', '')
                    if price:
                        result['amount'] = str(price)
                    
                    # 获取规格信息（格式：规格名:规格值）
                    sku_info = item_info.get('skuInfo', '')
                    if sku_info and ':' in sku_info:
                        parts = sku_info.split(':', 1)
                        result['spec_name'] = parts[0].strip()
                        result['spec_value'] = parts[1].strip() if len(parts) > 1 else ''
                    
                    logger.info(f"【{self.cookie_id}】订单 {order_id} 解析商品信息: 价格={result['amount']}, 数量={result['quantity']}, 规格={sku_info}")
                
                # 解析收货地址信息
                elif render_type == 'addressInfoVO':
                    result['receiver_name'] = comp_data.get('name', '')
                    result['receiver_phone'] = comp_data.get('phoneNumber', '')
                    result['receiver_address'] = comp_data.get('address', '')
                    
                    logger.info(f"【{self.cookie_id}】订单 {order_id} 解析收货信息: 姓名={result['receiver_name']}")
            
            return result
            
        except Exception as e:
            logger.error(f"【{self.cookie_id}】订单 {order_id} 解析API响应失败: {self._safe_str(e)}")
            return None
    
    async def _update_order_detail_to_db(self, db_session, order_id: str, item_id: str, buyer_id: str, order_detail: dict):
        """将订单详情更新到数据库"""
        try:
            from sqlalchemy import select, update
            from common.models.xy_order import XYOrder
            
            spec_name = order_detail.get('spec_name', '')
            spec_value = order_detail.get('spec_value', '')
            amount = order_detail.get('amount')
            quantity = order_detail.get('quantity', '1')
            receiver_name = order_detail.get('receiver_name', '')
            receiver_phone = order_detail.get('receiver_phone', '')
            receiver_address = order_detail.get('receiver_address', '')
            
            # 查询现有订单
            stmt = select(XYOrder).where(XYOrder.order_no == order_id)
            result = await db_session.execute(stmt)
            existing_order = result.scalars().first()
            
            if existing_order:
                update_values = {}
                
                # 基本信息：数据库为空时才更新
                if item_id and not existing_order.item_id:
                    update_values['item_id'] = item_id
                if buyer_id and not existing_order.buyer_id:
                    update_values['buyer_id'] = buyer_id
                
                # 订单详情：有值就更新
                if spec_name:
                    update_values['spec_name'] = spec_name
                if spec_value:
                    update_values['spec_value'] = spec_value
                if amount:
                    update_values['amount'] = amount
                if quantity:
                    update_values['quantity'] = int(quantity) if quantity else 1
                
                # 收货人信息：新值不为空，且（旧值为空 或 旧值包含脱敏字符*）时更新
                def should_update_receiver(new_val: str, old_val: str) -> bool:
                    if not new_val:
                        return False
                    if not old_val:
                        return True
                    if '*' in old_val and '*' not in new_val:
                        return True
                    return False
                
                if should_update_receiver(receiver_name, existing_order.receiver_name):
                    update_values['receiver_name'] = receiver_name
                if should_update_receiver(receiver_phone, existing_order.receiver_phone):
                    update_values['receiver_phone'] = receiver_phone
                if should_update_receiver(receiver_address, existing_order.receiver_address):
                    update_values['receiver_address'] = receiver_address
                
                if update_values:
                    stmt = update(XYOrder).where(XYOrder.order_no == order_id).values(**update_values)
                    await db_session.execute(stmt)
                    await db_session.commit()
                    logger.info(f"【{self.cookie_id}】订单 {order_id} 详情已更新: {list(update_values.keys())}")
            else:
                logger.warning(f"【{self.cookie_id}】订单 {order_id} 不存在，无法更新详情")
                
        except Exception as e:
            logger.error(f"【{self.cookie_id}】更新订单详情到数据库失败: {self._safe_str(e)}")
    
    def is_auto_confirm_enabled(self) -> bool:
        return self.parent.is_auto_confirm_enabled()
    
    def is_confirm_before_send_enabled(self) -> bool:
        """检查是否开启发货成功再发卡券开关"""
        return self.parent.is_confirm_before_send_enabled()

    def is_send_before_confirm_enabled(self) -> bool:
        """检查是否开启卡券发送成功再确认发货开关"""
        return self.parent.is_send_before_confirm_enabled()

    def is_only_send_card_enabled(self) -> bool:
        """检查是否开启只发卡券、不确认发货开关"""
        return self.parent.is_only_send_card_enabled()

    def get_agree_deliver_config(self) -> dict:
        """获取同意后发货配置（开关/通知信息/提货URL）"""
        return self.parent.get_agree_deliver_config()

    def is_agree_deliver_enabled(self) -> bool:
        """检查是否开启同意后发货开关（守卫用，仅判开关）"""
        return self.parent.is_agree_deliver_enabled()

    # ==================== 发货冷却检查 ====================
    
    def can_auto_delivery(self, order_id: str) -> bool:
        """检查是否可以进行自动发货（防重复发货）- 基于订单ID"""
        if not order_id:
            # 如果没有订单ID，则不进行冷却检查，允许发货
            return True

        current_time = time.time()
        last_delivery = self.last_delivery_time.get(order_id, 0)

        if current_time - last_delivery < self.delivery_cooldown:
            logger.info(f"【{self.cookie_id}】订单 {order_id} 在冷却期内，跳过自动发货")
            return False

        return True

    def mark_delivery_sent(self, order_id: str):
        """标记订单已发货"""
        current_time = time.time()
        # 记录发货时间（用于内存清理）
        self.delivery_sent_orders[order_id] = current_time
        # 更新发货时间，用于冷却检查
        self.last_delivery_time[order_id] = current_time
        logger.info(f"【{self.cookie_id}】订单 {order_id} 已标记为发货（冷却期已设置）")


    # ==================== 统一发货处理 ====================

    async def _handle_auto_delivery(self, websocket, message: dict, send_user_name: str, send_user_id: str,
                                   item_id: str, chat_id: str, msg_time: str, override_order_id: str = None,
                                   pre_check_result: dict | None = None):
        """统一处理自动发货逻辑

        Args:
            override_order_id: 如果指定，直接使用此订单ID，跳过从raw_message提取
            pre_check_result: 可选的预先 pre_delivery_check_and_close 结果。
                调用方（如 _handle_card_message / 重发货关键字）若需要在调用免拼接口
                之前先做禁止发货检查，可以预先调用 pre_delivery_check_and_close 拿到
                结果再传入此方法，避免本方法内部重复执行 pre_check 而造成
                "重复关闭订单 / 重复给买家发提示消息 / 重复写 fail_reason" 的副作用。
                若为 None，本方法仍按原逻辑自行调 pre_check。
        """
        try:
            # 检查商品是否属于当前cookies
            if item_id and item_id != "未知商品":
                try:
                    from common.db.compat import db_manager
                    item_info = db_manager.get_item_info(self.cookie_id, item_id)
                    if not item_info:
                        logger.warning(f'[{msg_time}] 【{self.cookie_id}】❌ 商品 {item_id} 不属于当前账号，跳过自动发货')
                        return
                    logger.warning(f'[{msg_time}] 【{self.cookie_id}】✅ 商品 {item_id} 归属验证通过')
                except Exception as e:
                    logger.error(f'[{msg_time}] 【{self.cookie_id}】检查商品归属失败: {self._safe_str(e)}，跳过自动发货')
                    return

            # 提取订单ID（如果指定了override_order_id则直接使用）
            if override_order_id:
                order_id = override_order_id
                logger.info(f'[{msg_time}] 【{self.cookie_id}】使用指定订单ID: {order_id}（重发货触发）')
            else:
                order_id = self.parent._extract_order_id(message)

            # 如果order_id不存在，直接返回
            if not order_id:
                logger.warning(f'[{msg_time}] 【{self.cookie_id}】❌ 未能提取到订单ID，跳过自动发货')
                return

            # 订单ID已提取，将在自动发货时进行确认发货处理
            logger.info(f'[{msg_time}] 【{self.cookie_id}】提取到订单ID: {order_id}，将在自动发货时处理确认发货')

            # 使用订单ID作为锁的键
            lock_key = order_id

            # 第一重检查：延迟锁状态（在获取锁之前检查，避免不必要的等待）
            if self.is_lock_held(lock_key):
                logger.info(f'[{msg_time}] 【{self.cookie_id}】🔒【提前检查】订单 {lock_key} 延迟锁仍在持有状态，跳过发货')
                return

            # 第二重检查：基于时间的冷却机制
            if not self.can_auto_delivery(order_id):
                logger.info(f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 在冷却期内，跳过发货')
                return

            # 非 Redis 模式必须持有跨进程订单锁。
            
            lock_result = None
            distributed_lock_acquired = False
            local_order_lock = None
            local_lock_acquired = False
            try:
                lock_result = await try_acquire_delivery_lock(order_id, expire=120, holder_info=self.cookie_id, wait_timeout=5)
                if lock_result.success:
                    distributed_lock_acquired = True
                    logger.info(f'[{msg_time}] 【{self.cookie_id}】获取分布式锁成功: {order_id}')
                elif lock_result.is_locked_by_other:
                    # 锁被其他进程持有，直接返回，不执行发货
                    logger.warning(f'[{msg_time}] 【{self.cookie_id}】分布式锁被其他进程持有，跳过发货: {order_id}')
                    return
                elif not get_settings().use_redis:
                    logger.error(f'[{msg_time}] 【{self.cookie_id}】分布式锁不可用，已停止发货: {order_id}')
                    return
                elif lock_result.has_error:
                    # Redis连接异常，降级为本地锁控制
                    logger.warning(f'[{msg_time}] 【{self.cookie_id}】Redis连接异常，降级为本地锁控制: {order_id}')
            except Exception as e:
                if not get_settings().use_redis:
                    logger.opt(exception=e).error("自动发货订单锁异常，已停止: account={} order={}", self.cookie_id, order_id)
                    return
                logger.warning(f'[{msg_time}] 【{self.cookie_id}】Redis分布式锁异常，降级为本地锁控制: {order_id}, error={e}')
            
            try:
                # Redis正常时作为同进程第二层保护；Redis异常时作为手动/定时/自动发货的降级锁。
                local_order_lock = self.parent._order_locks[order_id]
                try:
                    await asyncio.wait_for(local_order_lock.acquire(), timeout=5)
                    local_lock_acquired = True
                except asyncio.TimeoutError:
                    logger.warning(
                        f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 本地发货锁被占用，跳过重复处理'
                    )
                    return

                # 获取锁后检查数据库订单状态，如果已发货则跳过
                if order_id:
                    sqlite_database = get_settings().db_type == "sqlite"
                    try:
                        if sqlite_database:
                            # 兼容层会把查询故障当作无记录返回，SQLite 必须保留异常。
                            async with async_session_maker() as session:
                                result = await session.execute(
                                    select(
                                        XYOrder.status, XYOrder.card_only_delivered,
                                        XYOrder.metadata_json.label("metadata_json"),
                                    ).where(
                                        XYOrder.account_id == self.cookie_id,
                                        XYOrder.order_no == order_id,
                                    )
                                )
                                row = result.mappings().one_or_none()
                                existing_order = dict(row) if row is not None else None
                        else:
                            from common.db.compat import db_manager
                            existing_order = db_manager.get_order_by_id(order_id)
                        if existing_order and has_incomplete_delivery(existing_order):
                            logger.warning("订单发货或结算未完成，禁止重复耗卡: order_id={}", order_id)
                            return
                        if existing_order and (
                            existing_order.get('status') == 'shipped'
                            or existing_order.get('card_only_delivered')
                        ):
                            logger.info(f'[{msg_time}] 【{self.cookie_id}】获取锁后检查发现订单 {order_id} 已处理，跳过重复发货')
                            return
                    except Exception as e:
                        if sqlite_database:
                            logger.opt(exception=e).error(
                                "自动发货查询订单状态失败，已停止: account={} order={}", self.cookie_id, order_id,
                            )
                            return
                        logger.warning(f'[{msg_time}] 【{self.cookie_id}】获取锁后检查订单状态异常: {self._safe_str(e)}')

                # 第三重检查：获取锁后再次检查延迟锁状态（双重检查，防止在等待锁期间状态发生变化）
                if self.is_lock_held(lock_key):
                    logger.info(f'[{msg_time}] 【{self.cookie_id}】订单 {lock_key} 在获取锁后检查发现延迟锁仍持有，跳过发货')
                    return

                # 第四重检查：获取锁后再次检查冷却状态
                if not self.can_auto_delivery(order_id):
                    logger.info(f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 在获取锁后检查发现仍在冷却期，跳过发货')
                    return

                # 检查订单金额，金额为0时仅在实际发货入口刷新一次
                if not await self._ensure_order_amount_before_delivery(
                    order_id=order_id,
                    item_id=item_id,
                    buyer_id=send_user_id,
                ):
                    fail_reason = "订单金额为0，发货前刷新订单详情失败，请稍后重试"
                    logger.warning(
                        f'[{msg_time}] 【{self.cookie_id}】❌ 订单 {order_id} {fail_reason}'
                    )
                    # 记录真实失败原因，避免将金额/API问题误报为账号掉线。
                    await self._update_delivery_fail_reason(order_id, fail_reason)
                    return

                # 禁止发货统一拦截：调用 pre_delivery_check_and_close 完成"取设置→评价
                # 检查→命中后发消息+写 fail_reason+按开关关闭订单"全部链路。
                # 返回的 action 决定后续行为：
                #   'allow'     → 正常发货（含 confirm + 卡券）
                #   'block'     → 直接 return（不发卡券）
                #   'card_only' → 跳过 confirm 接口，仅向买家发送卡券（订单已被关闭）
                #
                # 若外部已经预先调用过 pre_check（如小刀卡片场景需要在 freeshipping 之前
                # 拿到 action 决策），则复用外部结果，避免重复执行造成副作用。
                if pre_check_result is not None:
                    pre_check = pre_check_result
                    logger.info(
                        f'[{msg_time}] 【{self.cookie_id}】使用外部传入的 pre_check 结果，'
                        f'跳过内部重复检查: action={pre_check.get("action", "allow")}'
                    )
                else:
                    pre_check = await self.pre_delivery_check_and_close(
                        websocket=websocket,
                        order_no=order_id,
                        buyer_id=send_user_id,
                        chat_id=chat_id,
                        log_prefix=f'[{msg_time}] 【{self.cookie_id}】',
                        item_id=item_id,
                    )
                pre_check_action = pre_check.get('action', 'allow')
                if pre_check_action == 'block':
                    return
                # 两类只发卡券场景都跳过平台发货接口，但订单落库语义不同：
                # 关闭后补卡券保留 closed；账号级只发卡券保留平台待发货状态并写防重复标记。
                closed_order_card_only = (pre_check_action == 'card_only')
                only_send_card_mode = self.is_only_send_card_enabled()
                skip_shipping_confirm = closed_order_card_only or only_send_card_mode

                # 同意后发货：开启且提货URL非空、且预检查允许发货时，
                # 跳过确认发货/免拼/卡券，改为发送「通知信息+提货URL」提货消息。
                # 仅在 pre_check_action == 'allow' 时生效；关单补卡券(card_only)维持原财务保护流程。
                agree_deliver_cfg = self.get_agree_deliver_config()
                agree_deliver_mode = (
                    bool(agree_deliver_cfg.get('enabled'))
                    and bool((agree_deliver_cfg.get('pickup_url') or '').strip())
                    and pre_check_action == 'allow'
                )

                # 将 buyer_fish_nick 保存为局部变量，避免并发场景下
                # self._current_buyer_fish_nick 被其他协程重置导致写入数据库时为空
                local_buyer_fish_nick = pre_check.get('buyer_fish_nick') or self._current_buyer_fish_nick

                # 构造用户URL
                user_url = f'https://www.goofish.com/personal?userId={send_user_id}'

                # 同意后发货分支：不确认发货、不免拼、不发卡券，
                # 改为把「通知信息+提货URL」拼成一条消息发给买家。
                # 发送成功 → 参照只发卡券语义：写防重复标记、保留平台待发货状态；
                # 发送失败 → 不写标记，仅记录失败原因，留给定时补发货重试。
                if agree_deliver_mode:
                    from common.utils.agree_deliver import build_agree_deliver_message, build_pickup_url
                    # 提货URL必须带上订单号与订单表主键；主键取不到就不发提货信息，
                    # 当成发货失败写入失败原因，交给定时补发货下一轮重试，
                    # 避免买家收到缺参数、上游无法定位订单的提货链接。
                    order_pk = None
                    try:
                        from common.db.compat import db_manager
                        order_row = db_manager.get_order_by_id(order_id)
                        order_pk = (order_row or {}).get('id')
                    except Exception as e:
                        logger.warning(f'[{msg_time}] 【{self.cookie_id}】查询订单主键异常: {self._safe_str(e)}')
                    if not order_pk:
                        fail_reason = "同意后发货取不到订单主键，无法拼接提货URL"
                        logger.error(f'[{msg_time}] 【{self.cookie_id}】❌ 订单 {order_id} {fail_reason}')
                        await self._update_delivery_fail_reason(order_id, fail_reason)
                        return
                    pickup_text = build_agree_deliver_message(
                        agree_deliver_cfg.get('notify_message'),
                        build_pickup_url(agree_deliver_cfg.get('pickup_url'), order_id, order_pk),
                    )
                    if not pickup_text:
                        fail_reason = "同意后发货未配置提货信息（通知信息与提货URL均为空）"
                        logger.warning(f'[{msg_time}] 【{self.cookie_id}】❌ 订单 {order_id} {fail_reason}')
                        await self._update_delivery_fail_reason(order_id, fail_reason)
                        return

                    logger.info(f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 命中同意后发货，发送提货信息（不确认发货/不免拼/不发卡券）')
                    try:
                        send_ok = await self._send_text_with_separator(
                            websocket, chat_id, send_user_id, pickup_text, msg_time=msg_time, user_url=user_url,
                            before_send=partial(hold_order_dock_delivery, order_id, self.cookie_id, self.parent.user_id, item_id),
                        )
                    except DockDeliveryBlocked as error:
                        await self._update_delivery_fail_reason(order_id, str(error))
                        return
                    if send_ok:
                        self.mark_delivery_sent(order_id)
                        self._lock_hold_info[lock_key] = {
                            'locked': True, 'lock_time': time.time(), 'release_time': None,
                            'task': asyncio.create_task(self._delayed_lock_release(lock_key, delay_minutes=10)),
                        }
                        try:
                            async with async_session_maker() as db_session:
                                await OrderService(db_session).record_card_only_delivery(
                                    order_no=order_id,
                                    delivery_method="auto",
                                    delivery_content=pickup_text,
                                    buyer_fish_nick=local_buyer_fish_nick,
                                )
                            logger.info(f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 同意后发货完成，已写防重复标记（平台状态保持待发货）')
                        except Exception as e:
                            logger.error(f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 同意后发货落库失败: {self._safe_str(e)}')
                    else:
                        fail_reason = "同意后发货提货信息发送失败（已重试）"
                        logger.error(f'[{msg_time}] 【{self.cookie_id}】❌ 订单 {order_id} {fail_reason}')
                        await self._update_delivery_fail_reason(order_id, fail_reason)
                    return

                # 自动发货逻辑
                try:
                    # 重置失败原因
                    self._last_delivery_fail_reason = None
                    # 设置默认标题（将通过API获取真实商品信息）
                    item_title = "待获取商品信息"

                    logger.info(f"【{self.cookie_id}】准备自动发货: item_id={item_id}, item_title={item_title}")

                    # 检查是否需要多数量发货
                    from common.db.compat import db_manager
                    quantity_to_send = 1  # 默认发送1个

                    # 检查商品是否开启了多数量发货
                    multi_quantity_delivery = db_manager.get_item_multi_quantity_delivery_status(self.cookie_id, item_id)

                    if multi_quantity_delivery and order_id:
                        logger.info(f"商品 {item_id} 开启了多数量发货，获取订单详情...")
                        try:
                            # 使用现有方法获取订单详情
                            order_detail = await self.fetch_order_detail_info(order_id, item_id, send_user_id)
                            if order_detail and order_detail.get('quantity'):
                                try:
                                    order_quantity = int(order_detail['quantity'])
                                    if order_quantity > 1:
                                        quantity_to_send = order_quantity
                                        logger.info(f"从订单详情获取数量: {order_quantity}，将发送 {quantity_to_send} 个卡券")
                                    else:
                                        logger.info(f"订单数量为 {order_quantity}，发送单个卡券")
                                except (ValueError, TypeError):
                                    logger.warning(f"订单数量格式无效: {order_detail.get('quantity')}，发送单个卡券")
                            else:
                                logger.info(f"未获取到订单数量信息，发送单个卡券")
                        except Exception as e:
                            logger.error(f"获取订单详情失败: {self._safe_str(e)}，发送单个卡券")
                    elif not multi_quantity_delivery:
                        logger.info(f"商品 {item_id} 未开启多数量发货，发送单个卡券")
                    else:
                        logger.info(f"无订单ID，发送单个卡券")

                    # card_only 多数量退化保护：订单已被关闭 + 仅补发卡券是商家"礼貌性安抚"语义，
                    # 业务上就是补 1 张固定卡券；多数量场景下 N 倍补发会让货主额外亏 N-1 张卡密成本
                    # （特别是 data/api 实际卡密会扣库存/调 API），强制退化为 1 张。
                    if quantity_to_send > 1 and closed_order_card_only:
                        logger.warning(
                            f"【{self.cookie_id}】订单 {order_id} card_only 模式仅补发 1 张固定卡券，"
                            f"已退化为 1 张（原数量 {quantity_to_send}）"
                        )
                        quantity_to_send = 1

                    # 多次调用自动发货方法，每次获取不同的内容
                    delivery_contents = []
                    success_count = 0
                    order_already_shipped = False  # 标记订单是否已发货
                    form_delivery_content = None  # 无需邮寄表单成功时记录凭证，但不发送聊天消息
                    # 对接卡券退化标记：多数量循环里若第 1 张匹配到对接卡券，强制 break 退化为 1 张
                    # 规避底层 _create_agent_order + settlement_service 在 N 次调用时引发的金额 bug
                    quantity_degraded_for_dock = False
                    # 固定内容类型（text/image）退化标记：循环 N 次只是把同一段话/同一张图重复发 N 次，
                    # 业务上无意义且会打扰买家。商家若需要多数量真正发不同内容，应使用 data 或 api 类型卡券
                    quantity_degraded_for_fixed_content = False
                    # 账号开关可能在发货过程中变化；最终必须以平台接口是否已经成功为准落库。
                    platform_shipping_confirmed = bool(pre_check.get('platform_shipping_confirmed'))
                    configuration_break = False
                    api_fetch_failed = False
                    delivery_stop_reason = None
                    agent_deliveries = []
                    settlement_fail_reason = None

                    # 同一账号的不同订单可并行；后续取卡只使用本订单先前选中的来源和模式。
                    delivery_selection = None
                    delivery_card_type = None

                    for i in range(quantity_to_send):
                        try:
                            # 每次调用都可能获取不同的内容（API卡券、批量数据等）
                            # 两类只发卡券场景均跳过确认接口；closed_order_card_only 仅控制关单后的对接卡券保护。
                            delivery_result = await self._auto_delivery(
                                item_id, item_title, order_id, send_user_id, chat_id, send_user_name,
                                skip_confirm=skip_shipping_confirm,
                                closed_order_card_only=closed_order_card_only,
                                expected_selection=delivery_selection,
                            )
                            if isinstance(delivery_result, dict):
                                delivery_content = delivery_result.get('content')
                                if delivery_content:
                                    delivery_selection = delivery_result['delivery_selection']
                                    delivery_card_type = delivery_selection.card_type
                                if delivery_content and delivery_result.get('agent_settlement_card'):
                                    agent_deliveries.append((delivery_result['agent_settlement_card'], delivery_content))
                                if delivery_result.get('form_only_delivered'):
                                    form_delivery_content = delivery_content
                                platform_shipping_confirmed = (
                                    platform_shipping_confirmed
                                    or bool(delivery_result.get('platform_shipping_confirmed'))
                                )
                                if delivery_result.get('skipped_only_send_card'):
                                    only_send_card_mode = True
                                    skip_shipping_confirm = True
                                configuration_break = bool(delivery_result.get('delivery_configuration_changed'))
                                api_fetch_failed = bool(delivery_result.get('api_fetch_failed'))
                                if configuration_break or api_fetch_failed:
                                    delivery_stop_reason = (
                                        delivery_result.get('early_break_reason')
                                        or self._last_delivery_fail_reason
                                        or "获取卡券失败"
                                    )
                                    logger.warning(
                                        f"【{self.cookie_id}】订单 {order_id} 已取 {success_count}/{quantity_to_send} 张，"
                                        f"停止后续取卡：{delivery_stop_reason}"
                                    )
                                    break
                            else:
                                delivery_content = delivery_result
                            if delivery_content:
                                delivery_contents.append(delivery_content)
                                success_count += 1
                                if quantity_to_send > 1:
                                    logger.info(f"第 {i+1}/{quantity_to_send} 个卡券内容获取成功")

                                # 对接卡券退化保护：第 1 张发货完成后，若卡券来源是 dock_l1/dock_l2，
                                # 立即 break 退化为 1 张，避免后续 N-1 张触发代理订单结算的金额 bug。
                                # 退化原因详见 internal API deliver_order 注释（手续费重复扣等）。
                                if quantity_to_send > 1 and agent_deliveries:
                                    quantity_degraded_for_dock = True
                                    logger.warning(
                                        f"【{self.cookie_id}】订单 {order_id} 对接卡券暂不支持多数量发货，"
                                        f"已退化为 1 张（原数量 {quantity_to_send}，card_source={delivery_selection.binding.source}）。"
                                        f"剩余 {quantity_to_send - 1} 张请商家手动补发或改用自有卡券"
                                    )
                                    break

                                # text/image 固定内容卡券退化保护：第 1 张发货完成后，若卡券类型是
                                # text 或 image，立即 break。这两种类型每次返回相同 text_content/image_url，
                                # 循环 N 次发同样内容没有业务意义且会打扰买家。
                                if quantity_to_send > 1 and delivery_card_type in ('text', 'image'):
                                    quantity_degraded_for_fixed_content = True
                                    logger.warning(
                                        f"【{self.cookie_id}】订单 {order_id} 固定内容卡券（{delivery_card_type} 类型）"
                                        f"不支持多数量发货，已退化为 1 张（原数量 {quantity_to_send}）。"
                                        f"如需为多数量订单发送不同卡密，请改用 data（批量数据）或 api（接口拉取）类型卡券"
                                    )
                                    break
                            elif delivery_content is None and i == 0:
                                # 第一次调用返回None，可能是订单已发货，检查订单状态
                                from common.db.compat import db_manager
                                existing_order = db_manager.get_order_by_id(order_id)
                                if existing_order and existing_order.get('status') == 'shipped':
                                    logger.info(f"【{self.cookie_id}】订单 {order_id} 已发货，跳过发送卡券")
                                    order_already_shipped = True
                                    break
                                else:
                                    logger.warning(f"第 {i+1}/{quantity_to_send} 个卡券内容获取失败")
                            else:
                                logger.warning(f"第 {i+1}/{quantity_to_send} 个卡券内容获取失败")
                        except Exception as e:
                            logger.error(f"第 {i+1}/{quantity_to_send} 个卡券获取异常: {self._safe_str(e)}")

                    blocked_send_reason = None
                    blocked_confirm_reason = None
                    agent_binding = delivery_card_binding(agent_deliveries[0][0]) if agent_deliveries else None
                    if agent_deliveries and not form_delivery_content:
                        agent_card = agent_deliveries[0][0]
                        blocked_send_reason = await get_order_dock_delivery_error(
                            order_id, self.cookie_id, self.parent.user_id, item_id,
                            binding=agent_binding,
                        )
                        if blocked_send_reason and agent_card.get('type') not in ('data', 'api', 'yifan_api'):
                            self._last_delivery_fail_reason = blocked_send_reason
                            agent_deliveries.clear()
                            delivery_contents.clear()
                    if blocked_send_reason:
                        configuration_break = True
                        delivery_stop_reason = blocked_send_reason
                    if agent_deliveries:
                        agent_content = form_delivery_content or "\n---\n".join(delivery_contents)
                        try:
                            async with async_session_maker() as record_session:
                                service = OrderService(record_session)
                                pending_result = {"delivery_incomplete": False, "delivery_configuration_changed": False,
                                                  "agent_settlement_failed": True, "quantity_requested": quantity_to_send,
                                                  "quantity_sent": 1 if form_delivery_content else 0,
                                                  "platform_shipping_confirmed": platform_shipping_confirmed,
                                                  "dock_binding": agent_binding.as_result(),
                                                  "message": "已取卡券，代理结算处理中，请勿重复发卡"}
                                if platform_shipping_confirmed:
                                    saved = await service.update_order_delivery_info(order_id, "shipped", "auto", agent_content, local_buyer_fish_nick, delivery_result=pending_result)
                                else:
                                    saved = await service.record_card_only_delivery(order_id, "auto", agent_content, local_buyer_fish_nick, delivery_result=pending_result)
                                if not saved:
                                    raise RuntimeError("已取卡内容和防重状态未能保存")
                        except Exception as error:
                            logger.opt(exception=error).error("代销发货保存卡券失败: order_id={}", order_id)
                            settlement_fail_reason = f"卡券已取出，但内容和防重记录保存失败：{error}；本次未执行结算，请核实后处理"

                    delivery_stopped = configuration_break or api_fetch_failed

                    # 无需邮寄表单已经在确认发货接口提交成功，只落库，不再发送聊天消息。
                    if form_delivery_content:
                        if agent_deliveries and not settlement_fail_reason:
                            db_manager.increment_delivery_count(agent_binding.card_id)
                            settlement_fail_reason = await settle_agent_deliveries(
                                self, order_no=order_id, item_id=item_id, buyer_id=send_user_id,
                                owner_id=self.parent.user_id, deliveries=agent_deliveries,
                            )
                        self.mark_delivery_sent(order_id)
                        try:
                            async with async_session_maker() as db_session:
                                form_saved = await OrderService(db_session).update_order_delivery_info(
                                    order_no=order_id,
                                    status="shipped",
                                    delivery_method="auto",
                                    delivery_content=form_delivery_content,
                                    buyer_fish_nick=local_buyer_fish_nick,
                                    **({"delivery_result": {"delivery_incomplete": False, "delivery_configuration_changed": False,
                                                            "agent_settlement_failed": bool(settlement_fail_reason),
                                                            "message": settlement_fail_reason or "无需邮寄表单及代理结算已完成"}}
                                       if agent_deliveries else {}),
                                )
                                if agent_deliveries and not form_saved:
                                    raise RuntimeError("表单发货及代理结算结果未能保存，待核实标记保持不变")
                            logger.info(
                                f"【{self.cookie_id}】订单 {order_id} 已通过无需邮寄表单发货，未发送聊天消息"
                            )
                        except Exception as e:
                            logger.error(f"【{self.cookie_id}】更新表单发货订单状态失败: {self._safe_str(e)}")
                            if agent_deliveries:
                                await self.send_delivery_failure_notification(send_user_name, send_user_id, item_id,
                                    f"表单已提交，但发货及结算结果保存失败：{e}；请人工核实，勿重复发卡或扣款", chat_id, order_id=order_id)
                        if settlement_fail_reason:
                            await self.send_delivery_failure_notification(send_user_name, send_user_id, item_id,
                                                                          settlement_fail_reason, chat_id, order_id=order_id)
                            await self._update_delivery_fail_reason(order_id, settlement_fail_reason)
                    # 如果订单已发货，不需要发送通知
                    elif order_already_shipped:
                        logger.info(f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 已发货，无需重复处理')
                    elif delivery_contents:
                        # 标记已发货（防重复）- 基于订单ID
                        self.mark_delivery_sent(order_id)

                        # 标记锁为持有状态，并启动延迟释放任务
                        self._lock_hold_info[lock_key] = {
                            'locked': True,
                            'lock_time': time.time(),
                            'release_time': None,
                            'task': None
                        }

                        # 启动延迟释放锁的异步任务（10分钟后释放）
                        delay_task = asyncio.create_task(self._delayed_lock_release(lock_key, delay_minutes=10))
                        self._lock_hold_info[lock_key]['task'] = delay_task

                        # 发送所有获取到的发货内容，跟踪发送结果
                        # 已取内容留在订单中，不能在对接码撤销后发送或重新取卡。
                        suppressed_send = blocked_send_reason or settlement_fail_reason
                        send_options = {"before_send": partial(
                            hold_order_dock_delivery, order_id, self.cookie_id, self.parent.user_id, item_id,
                            binding=agent_binding,
                        )} if agent_binding else {}
                        any_send_failed = bool(suppressed_send)
                        send_results = []  # 收集所有发送结果用于写入消息日志
                        if suppressed_send:
                            send_results.append({"success": False, "error_message": suppressed_send})
                        for i, delivery_content in enumerate(() if suppressed_send else delivery_contents):
                            try:
                                # 检查是否是带图片的发货内容
                                if delivery_content.startswith("__DELIVERY_WITH_IMAGES__"):
                                    # 格式: __DELIVERY_WITH_IMAGES__卡券ID|图片数量|图片URL1|图片URL2|...|文字内容
                                    data = delivery_content.replace("__DELIVERY_WITH_IMAGES__", "")
                                    parts = data.split("|")
                                    if len(parts) >= 3:
                                        try:
                                            card_id = int(parts[0])
                                        except ValueError:
                                            logger.error(f"无效的卡券ID: {parts[0]}")
                                            card_id = None
                                        
                                        try:
                                            image_count = int(parts[1])
                                        except ValueError:
                                            logger.error(f"无效的图片数量: {parts[1]}")
                                            image_count = 0
                                        
                                        # 提取图片URL和文字内容
                                        image_urls = parts[2:2+image_count] if image_count > 0 else []
                                        text_content = parts[2+image_count] if len(parts) > 2+image_count else ""
                                        
                                        # 先发送所有图片，无间隔
                                        for img_idx, image_url in enumerate(image_urls):
                                            if image_url:
                                                img_result = await self._send_image_msg_with_retry(websocket, chat_id, send_user_id, image_url, card_id=card_id, image_index=img_idx, **send_options)
                                                if isinstance(img_result, dict):
                                                    send_results.append(img_result)
                                                img_ok = isinstance(img_result, dict) and img_result.get("success", False)
                                                if img_ok:
                                                    logger.info(f'[{msg_time}] 【自动发货图片】第 {img_idx+1}/{len(image_urls)} 张已向 {user_url} 发送图片')
                                                else:
                                                    any_send_failed = True
                                                    img_err = img_result.get("error_message", "未知错误") if isinstance(img_result, dict) else "返回值异常"
                                                    logger.error(f'[{msg_time}] 【自动发货图片】第 {img_idx+1}/{len(image_urls)} 张发送失败(已重试5次): {img_err}')
                                        
                                        # 再发送文字内容，支持 ###### 分隔符拆分为多条消息
                                        if text_content:
                                            text_ok = await self._send_text_with_separator(websocket, chat_id, send_user_id, text_content, msg_time, user_url, send_results=send_results, **send_options)
                                            if not text_ok:
                                                any_send_failed = True
                                    else:
                                        logger.error(f"发货内容格式错误: {delivery_content[:100]}")
                                
                                # 兼容旧的多图片发送标记
                                elif delivery_content.startswith("__MULTI_IMAGE_SEND__"):
                                    # 提取卡券ID和多个图片URL
                                    image_data = delivery_content.replace("__MULTI_IMAGE_SEND__", "")
                                    parts = image_data.split("|")
                                    if len(parts) >= 2:
                                        try:
                                            card_id = int(parts[0])
                                        except ValueError:
                                            logger.error(f"无效的卡券ID: {parts[0]}")
                                            card_id = None
                                        image_urls = parts[1:]  # 剩余的都是图片URL
                                        
                                        # 逐张发送图片，无间隔
                                        for img_idx, image_url in enumerate(image_urls):
                                            if image_url:
                                                img_result = await self._send_image_msg_with_retry(websocket, chat_id, send_user_id, image_url, card_id=card_id, image_index=img_idx, **send_options)
                                                if isinstance(img_result, dict):
                                                    send_results.append(img_result)
                                                img_ok = isinstance(img_result, dict) and img_result.get("success", False)
                                                if img_ok:
                                                    logger.info(f'[{msg_time}] 【自动发货多图片】第 {img_idx+1}/{len(image_urls)} 张已向 {user_url} 发送图片: {image_url}')
                                                else:
                                                    any_send_failed = True
                                                    img_err = img_result.get("error_message", "未知错误") if isinstance(img_result, dict) else "返回值异常"
                                                    logger.error(f'[{msg_time}] 【自动发货多图片】第 {img_idx+1}/{len(image_urls)} 张发送失败(已重试5次): {img_err}')
                                                # 图片之间无间隔，发送成功后直接发送下一张
                                    else:
                                        logger.error(f"多图片发送标记格式错误: {delivery_content}")
                                
                                # 兼容旧的单图片发送标记
                                elif delivery_content.startswith("__IMAGE_SEND__"):
                                    # 提取卡券ID和图片URL
                                    image_data = delivery_content.replace("__IMAGE_SEND__", "")
                                    if "|" in image_data:
                                        card_id_str, image_url = image_data.split("|", 1)
                                        try:
                                            card_id = int(card_id_str)
                                        except ValueError:
                                            logger.error(f"无效的卡券ID: {card_id_str}")
                                            card_id = None
                                    else:
                                        # 兼容旧格式（没有卡券ID）
                                        card_id = None
                                        image_url = image_data

                                    # 发送图片消息
                                    img_result = await self._send_image_msg_with_retry(websocket, chat_id, send_user_id, image_url, card_id=card_id, **send_options)
                                    if isinstance(img_result, dict):
                                        send_results.append(img_result)
                                    img_ok = isinstance(img_result, dict) and img_result.get("success", False)
                                    if img_ok:
                                        if len(delivery_contents) > 1:
                                            logger.info(f'[{msg_time}] 【多数量自动发货图片】第 {i+1}/{len(delivery_contents)} 张已向 {user_url} 发送图片: {image_url}')
                                        else:
                                            logger.info(f'[{msg_time}] 【自动发货图片】已向 {user_url} 发送图片: {image_url}')
                                    else:
                                        any_send_failed = True
                                        img_err = img_result.get("error_message", "未知错误") if isinstance(img_result, dict) else "返回值异常"
                                        logger.error(f'[{msg_time}] 【自动发货图片】发送失败(已重试5次): {img_err}')

                                    # 多数量发货时，消息间隔1秒
                                    if len(delivery_contents) > 1 and i < len(delivery_contents) - 1:
                                        await asyncio.sleep(1)

                                else:
                                    # 普通文本发货内容，支持 ###### 分隔符拆分为多条消息
                                    text_ok = await self._send_text_with_separator(websocket, chat_id, send_user_id, delivery_content, msg_time, user_url, send_results=send_results, **send_options)
                                    if not text_ok:
                                        any_send_failed = True

                                    # 多数量发货时，消息间隔1秒
                                    if len(delivery_contents) > 1 and i < len(delivery_contents) - 1:
                                        await asyncio.sleep(1)

                            except DockDeliveryBlocked as error:
                                blocked_send_reason = suppressed_send = delivery_stop_reason = str(error)
                                configuration_break = delivery_stopped = any_send_failed = True
                                send_results.append({"success": False, "error_message": blocked_send_reason})
                                break
                            except Exception as e:
                                any_send_failed = True
                                logger.error(f"发送第 {i+1} 条消息失败: {self._safe_str(e)}")

                        if agent_deliveries and not suppressed_send:
                            if not any_send_failed:
                                db_manager.increment_delivery_count(agent_binding.card_id)
                            settlement_fail_reason = await settle_agent_deliveries(
                                self, order_no=order_id, item_id=item_id, buyer_id=send_user_id,
                                owner_id=self.parent.user_id, deliveries=agent_deliveries,
                            )

                        # 请求处理中若账号刚切换到只发卡券，后续也必须禁止确认发货，
                        # 并按只发卡券语义写入持久化防重复标记。
                        if (
                            not only_send_card_mode
                            and not platform_shipping_confirmed
                            and self.is_only_send_card_enabled()
                        ):
                            only_send_card_mode = True
                            skip_shipping_confirm = True
                            logger.info(
                                f"【{self.cookie_id}】订单 {order_id} 处理期间开启了只发卡券，"
                                f"后续跳过确认发货并按只发卡券结果落库"
                            )

                        # “卡券发送成功再确认发货”开关：开启时需在确认发货前同步等待服务端回执
                        send_before_confirm_active = (
                            not skip_shipping_confirm
                            and self.is_send_before_confirm_enabled()
                            and bool(order_id)
                        )
                        only_send_card_result = only_send_card_mode and not platform_shipping_confirmed
                        wait_card_receipt = (
                            (send_before_confirm_active or only_send_card_result)
                            and not any_send_failed
                        )

                        # 写入消息日志，记录真实发送结果
                        # 开关开启且发送层无失败时延后发送状态回写：改由下方同步等待统一判定，
                        # 避免后台回写任务与同步等待争用同一个 send_future
                        delivery_log_ctx = await self._record_delivery_log(
                            chat_id=chat_id,
                            item_id=item_id,
                            sender_user_id=send_user_id,
                            sender_user_name=send_user_name,
                            msg_time=msg_time,
                            order_id=order_id,
                            delivery_contents=delivery_contents,
                            send_results=send_results,
                            any_send_failed=any_send_failed,
                            defer_send_status_writeback=wait_card_receipt,
                            **({"settlement_fail_reason": settlement_fail_reason} if settlement_fail_reason else {}),
                            **({"delivery_stop_reason": (
                                f"仅取出 {len(delivery_contents)}/{quantity_to_send} 张卡券，后续发货已停止："
                                f"{delivery_stop_reason}；请人工核实后补发"
                            ), "configuration_changed": configuration_break} if delivery_stopped else {}),
                        )

                        # "卡券发送成功再确认发货"模式：卡券已发送，现在执行确认发货
                        send_before_confirm_fail_msg = None  # 记录确认发货失败原因，延后到 update_order_delivery_info 之后写入
                        # 开关开启时：确认发货前等待服务端回执，确认卡券真实送达（未被平台拦截）再确认发货
                        # 以 send_results 中的 future 为准，不因日志写入失败而跳过等待
                        card_intercept_reason = None
                        if wait_card_receipt:
                            card_intercept_reason = await self._wait_card_delivery_confirmed(
                                send_results, delivery_log_ctx, msg_time, order_id
                            )

                        if delivery_stopped:
                            logger.warning(
                                f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 发货已中断，跳过后置确认发货：{delivery_stop_reason}'
                            )
                        elif settlement_fail_reason:
                            logger.error("已耗卡结算失败，跳过后置确认: order_id={}, reason={}", order_id, settlement_fail_reason)
                        elif send_before_confirm_active and not any_send_failed and not card_intercept_reason:
                            logger.info(f'[{msg_time}] 【{self.cookie_id}】卡券发送成功，开始执行确认发货: order_id={order_id}')
                            if self.is_auto_confirm_enabled():
                                confirm_result = await self.auto_confirm(
                                    order_id, item_id, delivery_binding=delivery_selection.binding if delivery_selection else None,
                                )
                                if confirm_result.get('skipped_only_send_card'):
                                    only_send_card_mode = True
                                    skip_shipping_confirm = True
                                    logger.info(
                                        f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} 后置确认发货已被只发卡券开关拦截，'
                                        f'按只发卡券结果落库'
                                    )
                                elif confirm_result.get('dock_binding_blocked'):
                                    configuration_break = delivery_stopped = True
                                    blocked_confirm_reason = delivery_stop_reason = confirm_result['error']
                                    send_before_confirm_fail_msg = f"卡券已发送，后续平台发货已停止：{blocked_confirm_reason}"
                                elif confirm_result.get('success'):
                                    platform_shipping_confirmed = True
                                    logger.info(f'[{msg_time}] 【{self.cookie_id}】🎉 卡券发送后确认发货成功: order_id={order_id}')
                                else:
                                    confirm_error = confirm_result.get('error', '未知错误')
                                    send_before_confirm_fail_msg = f"⚠️ 卡券已发送成功，但确认发货失败: {confirm_error}，请手动确认发货"
                                    logger.warning(f'[{msg_time}] 【{self.cookie_id}】{send_before_confirm_fail_msg}，order_id={order_id}')
                                    await self.send_delivery_failure_notification(
                                        send_user_name, send_user_id, item_id,
                                        send_before_confirm_fail_msg,
                                        chat_id,
                                        order_id=order_id,
                                    )
                            else:
                                send_before_confirm_fail_msg = "⚠️ 卡券已发送成功，但自动确认发货已关闭，请手动确认发货"
                                logger.info(f'[{msg_time}] 【{self.cookie_id}】自动确认发货已关闭，卡券已发送但跳过确认发货: order_id={order_id}')
                        elif send_before_confirm_active and card_intercept_reason:
                            send_before_confirm_fail_msg = f"⚠️ 卡券疑似被平台拦截未送达（{card_intercept_reason}），已跳过确认发货，请人工核实买家是否收到后再手动确认发货"
                            logger.warning(f'[{msg_time}] 【{self.cookie_id}】卡券被平台拦截未送达，跳过确认发货: order_id={order_id}，原因: {card_intercept_reason}')
                            await self.send_delivery_failure_notification(
                                send_user_name, send_user_id, item_id,
                                send_before_confirm_fail_msg,
                                chat_id,
                                order_id=order_id,
                            )
                        elif send_before_confirm_active and any_send_failed:
                            send_before_confirm_fail_msg = "⚠️ 卡券发送存在失败，已跳过确认发货，请检查买家是否收到完整内容后手动确认发货"
                            logger.warning(f'[{msg_time}] 【{self.cookie_id}】卡券发送存在失败，跳过确认发货: order_id={order_id}')
                            await self.send_delivery_failure_notification(
                                send_user_name, send_user_id, item_id,
                                send_before_confirm_fail_msg,
                                chat_id,
                                order_id=order_id,
                            )

                        # 后置确认流程结束后再做一次终态复查，覆盖开关在最后几步才开启的窗口。
                        if (
                            not only_send_card_mode
                            and not platform_shipping_confirmed
                            and self.is_only_send_card_enabled()
                        ):
                            only_send_card_mode = True
                            skip_shipping_confirm = True

                        # 后置确认流程可能在执行期间才发现账号已切换到只发卡券，
                        # 或确认接口已经实际成功。这里必须以最终平台调用结果重新计算，
                        # 否则会把“只发卡券”订单错误更新为 shipped。
                        only_send_card_result = only_send_card_mode and not platform_shipping_confirmed
                        delivery_incomplete = api_fetch_failed or (
                            (configuration_break or bool(settlement_fail_reason)) and not platform_shipping_confirmed
                        )
                        delivery_stop_msg = None
                        result_values = {}
                        if delivery_stopped:
                            platform_notice = (
                                "订单已关闭" if closed_order_card_only
                                else "平台已确认发货" if platform_shipping_confirmed
                                else "平台尚未确认发货"
                            )
                            delivery_stop_msg = (
                                f"已取出 {len(delivery_contents)}/{quantity_to_send} 张卡券，后续发货已停止，"
                                f"{platform_notice}，请人工核实后补发：{delivery_stop_reason}"
                            )
                            if blocked_send_reason:
                                send_notice = "已停止发送其余内容" if any(r.get("success") for r in send_results) else "本次未发送卡券"
                                delivery_stop_msg = f"{blocked_send_reason}；{send_notice}，已取出的卡券已保存、未自动结算；{platform_notice}"
                            elif blocked_confirm_reason:
                                delivery_stop_msg = f"{send_before_confirm_fail_msg}；{platform_notice}，请补齐对接码后核实原单，勿重复发卡"
                            elif any_send_failed:
                                delivery_stop_msg += "；部分卡券消息发送失败，请核实已取内容并手动补发"
                            if card_intercept_reason:
                                delivery_stop_msg += f"；卡券疑似被平台拦截（{card_intercept_reason}），请核实买家是否收到"
                            result_values["delivery_result"] = {
                                "order_no": order_id,
                                "delivery_method": "auto",
                                "delivery_type": delivery_card_type,
                                "delivery_incomplete": delivery_incomplete,
                                "delivery_configuration_changed": configuration_break,
                                "quantity_requested": quantity_to_send,
                                "quantity_sent": 0 if suppressed_send else len(delivery_contents),
                                "only_send_card": only_send_card_result,
                                "is_card_only": closed_order_card_only,
                                "platform_shipping_confirmed": platform_shipping_confirmed,
                                "early_break_reason": delivery_stop_reason,
                                "send_failed": any_send_failed,
                                "send_intercepted": bool(card_intercept_reason),
                                "send_intercept_reason": card_intercept_reason,
                                "message": delivery_stop_msg,
                            }
                            if blocked_send_reason or blocked_confirm_reason:
                                result_values["delivery_result"]["dock_binding_blocked"] = True
                        if settlement_fail_reason:
                            result_values.setdefault("delivery_result", {
                                "delivery_incomplete": delivery_incomplete,
                                "delivery_configuration_changed": configuration_break,
                                "quantity_requested": quantity_to_send,
                                "quantity_sent": 0 if suppressed_send else len(delivery_contents),
                                "platform_shipping_confirmed": platform_shipping_confirmed,
                            }).update(agent_settlement_failed=True, message=settlement_fail_reason)
                        elif agent_deliveries and not blocked_send_reason:
                            result_values.setdefault("delivery_result", {
                                "delivery_incomplete": delivery_incomplete,
                                "delivery_configuration_changed": configuration_break,
                                "message": "发货及代理结算已完成",
                            })["agent_settlement_failed"] = False
                        if agent_binding and "delivery_result" in result_values:
                            result_values["delivery_result"]["dock_binding"] = agent_binding.as_result()
                        card_only_send_fail_msg = None
                        if only_send_card_result:
                            if card_intercept_reason:
                                card_only_send_fail_msg = (
                                    f"卡券疑似被平台拦截未送达（{card_intercept_reason}），"
                                    "已记录卡券内容，请人工核实买家是否收到"
                                )
                            elif any_send_failed:
                                card_only_send_fail_msg = (
                                    "部分卡券消息发送失败，已记录卡券内容；"
                                    "请检查买家是否收到并手动补发失败内容"
                                )
                            if card_only_send_fail_msg and not delivery_stopped:
                                await self.send_delivery_failure_notification(
                                    send_user_name, send_user_id, item_id,
                                    card_only_send_fail_msg,
                                    chat_id,
                                    order_id=order_id,
                                )

                        # 如果有消息发送失败，额外发通知告知（不影响订单状态）
                        if any_send_failed and not suppressed_send:
                            fail_notify_msg = "部分发货消息发送失败（WebSocket连接断开），请检查买家是否收到完整内容"
                            logger.error(f'[{msg_time}] 【{self.cookie_id}】订单 {order_id} {fail_notify_msg}')
                            await self.send_delivery_failure_notification(
                                send_user_name, send_user_id, item_id, fail_notify_msg, chat_id,
                                order_id=order_id,
                            )

                        # 发送成功通知（仅 IM 通知，fail_reason 写库延后到 update_order_delivery_info 之后，
                        # 否则会被 update_order_delivery_info 内部的 delivery_fail_reason=None 清空）
                        if settlement_fail_reason:
                            logger.error("代理结算未完成: order_id={}, reason={}", order_id, settlement_fail_reason)
                        elif delivery_stopped:
                            # 中断结果通知在实际保存后发送，不能提前报告普通发货成功。
                            logger.warning(f"【{self.cookie_id}】订单 {order_id} {delivery_stop_msg}")
                        elif agent_deliveries:
                            logger.info("代理结算已完成，等待最终发货结果保存后通知: order_id={}", order_id)
                        elif quantity_degraded_for_dock:
                            # 对接卡券退化场景：商家必须明确知道还要手动补发剩余卡密
                            remaining = max(quantity_to_send - len(delivery_contents), 0)
                            await self.send_delivery_failure_notification(
                                send_user_name, send_user_id, item_id,
                                f"⚠️ 对接卡券暂不支持多数量发货：订单数量 {quantity_to_send} 张，"
                                f"已自动发送 {len(delivery_contents)} 张，剩余 {remaining} 张请手动补发或改用自有卡券",
                                chat_id,
                                order_id=order_id,
                            )
                        elif quantity_degraded_for_fixed_content:
                            # text/image 固定内容卡券退化场景：商家应改用 data/api 类型卡券支持多数量
                            remaining = max(quantity_to_send - len(delivery_contents), 0)
                            await self.send_delivery_failure_notification(
                                send_user_name, send_user_id, item_id,
                                f"⚠️ 固定内容卡券（{delivery_card_type} 类型）不支持多数量发货："
                                f"订单数量 {quantity_to_send} 张，仅发送 1 张固定内容（剩余 {remaining} 张未发）。"
                                f"如需多数量发送不同卡密，请改用 data 或 api 类型卡券",
                                chat_id,
                                order_id=order_id,
                            )
                        elif only_send_card_result:
                            if not card_only_send_fail_msg:
                                card_only_success_msg = "卡券发送成功（平台订单保持待发货）"
                                if len(delivery_contents) > 1:
                                    card_only_success_msg = (
                                        f"卡券发送成功，共发送 {len(delivery_contents)} 个卡券"
                                        f"（平台订单保持待发货）"
                                    )
                                await self.send_delivery_failure_notification(
                                    send_user_name,
                                    send_user_id,
                                    item_id,
                                    card_only_success_msg,
                                    chat_id,
                                    order_id=order_id,
                                )
                        elif len(delivery_contents) > 1:
                            await self.send_delivery_failure_notification(
                                send_user_name, send_user_id, item_id,
                                f"多数量发货成功，共发送 {len(delivery_contents)} 个卡券", chat_id,
                                order_id=order_id,
                            )
                        else:
                            await self.send_delivery_failure_notification(
                                send_user_name, send_user_id, item_id, "发货成功", chat_id,
                                order_id=order_id,
                            )
                        
                        # 更新订单状态和发货信息（不受消息发送结果影响）
                        # card_only 场景：订单已被关闭，仅记录补发卡券内容，不动 status / fail_reason
                        delivery_record_saved = False
                        combined_content = "\n---\n".join(delivery_contents) if len(delivery_contents) > 1 else delivery_contents[0]
                        try:
                            async with async_session_maker() as db_session:
                                order_service = OrderService(db_session)
                                if closed_order_card_only:
                                    # card_only：仅记录 delivery_method/content，保留 status='closed' 和 fail_reason
                                    delivery_record_saved = await order_service.record_delivery_for_closed_order(
                                        order_no=order_id,
                                        delivery_method="auto",
                                        delivery_content=combined_content,
                                        buyer_fish_nick=local_buyer_fish_nick,
                                        **result_values,
                                    )
                                    delivery_record_notice = (
                                        f"【{self.cookie_id}】订单 {order_id} card_only 模式：已记录补发卡券内容（订单状态保持已关闭）"
                                    )
                                elif only_send_card_result or (delivery_incomplete and not platform_shipping_confirmed):
                                    delivery_record_saved = await order_service.record_card_only_delivery(
                                        order_no=order_id,
                                        delivery_method="auto",
                                        delivery_content=combined_content,
                                        buyer_fish_nick=local_buyer_fish_nick,
                                        **result_values,
                                    )
                                    delivery_record_notice = (
                                        f"【{self.cookie_id}】订单 {order_id} 已取卡券内容已记录，"
                                        f"已写入防重复标记，平台订单状态保持不变"
                                    )
                                else:
                                    # 正常发货：记录发货方式为"自动发货"
                                    delivery_record_saved = await order_service.update_order_delivery_info(
                                        order_no=order_id,
                                        status="shipped",
                                        delivery_method="auto",
                                        delivery_content=combined_content,
                                        buyer_fish_nick=local_buyer_fish_nick,
                                        **result_values,
                                    )
                                    delivery_record_notice = f"【{self.cookie_id}】订单 {order_id} 状态已更新为已发货（自动发货）"
                                if (delivery_stopped or settlement_fail_reason or agent_deliveries) and not delivery_record_saved:
                                    raise RuntimeError("发货状态、已取内容与中断结果未能保存")
                                logger.info(delivery_record_notice)
                                if delivery_stopped:
                                    failure_reason_saved = await order_service.update_order_delivery_fail_reason(
                                        order_id, delivery_stop_msg,
                                    )
                                    if not failure_reason_saved:
                                        raise RuntimeError("发货结果已保存，但失败原因字段未能保存")
                                    logger.warning(f"【{self.cookie_id}】订单 {order_id} 发货中断结果已保存：{delivery_stop_msg}")
                                if settlement_fail_reason:
                                    if not await order_service.update_order_delivery_fail_reason(order_id, settlement_fail_reason):
                                        raise RuntimeError("代理结算失败原因未能保存")

                                # 退化提示写入：必须在 update_order_delivery_info 之后，否则会被其内部
                                # delivery_fail_reason=None 清空。card_only 走 record_delivery_for_closed_order
                                # 不清空 fail_reason 但仍走相同写入路径，保持文案一致便于商家查看。
                                degraded_warn_msg = None
                                if not delivery_stopped and not settlement_fail_reason and quantity_degraded_for_dock:
                                    remaining = max(quantity_to_send - len(delivery_contents), 0)
                                    degraded_warn_msg = (
                                        f"⚠️ 对接卡券暂不支持多数量发货：订单数量 {quantity_to_send} 张，"
                                        f"已自动发送 {len(delivery_contents)} 张，剩余 {remaining} 张请手动补发或改用自有卡券"
                                    )
                                elif not delivery_stopped and not settlement_fail_reason and quantity_degraded_for_fixed_content:
                                    remaining = max(quantity_to_send - len(delivery_contents), 0)
                                    degraded_warn_msg = (
                                        f"⚠️ 固定内容卡券（{delivery_card_type} 类型）不支持多数量发货："
                                        f"订单数量 {quantity_to_send} 张，仅发送 1 张固定内容（剩余 {remaining} 张未发）。"
                                        f"如需多数量发送不同卡密，请改用 data 或 api 类型卡券"
                                    )

                                if degraded_warn_msg:
                                    try:
                                        await order_service.update_order_delivery_fail_reason(
                                            order_id, degraded_warn_msg
                                        )
                                        logger.warning(
                                            f"【{self.cookie_id}】订单 {order_id} 退化提示已写入 delivery_fail_reason: {degraded_warn_msg}"
                                        )
                                    except Exception as _warn_err:
                                        logger.warning(
                                            f"【{self.cookie_id}】订单 {order_id} 写入退化提示失败: {self._safe_str(_warn_err)}"
                                        )

                                # 记录确认发货或只发卡券流程中的异常原因
                                # 必须在 update_order_delivery_info 之后，否则会被其内部 delivery_fail_reason=None 清空
                                delivery_fail_msg = card_only_send_fail_msg or send_before_confirm_fail_msg
                                if not delivery_stopped and delivery_fail_msg and not degraded_warn_msg:
                                    try:
                                        await order_service.update_order_delivery_fail_reason(
                                            order_id, delivery_fail_msg
                                        )
                                        logger.warning(
                                            f"【{self.cookie_id}】订单 {order_id} 发货异常原因已写入: {delivery_fail_msg}"
                                        )
                                    except Exception as _sbc_err:
                                        logger.warning(
                                            f"【{self.cookie_id}】订单 {order_id} 写入发货异常原因失败: {self._safe_str(_sbc_err)}"
                                        )
                                elif not delivery_stopped and delivery_fail_msg and degraded_warn_msg:
                                    # 两者都有时合并写入
                                    combined_reason = f"{degraded_warn_msg}；{delivery_fail_msg}"
                                    try:
                                        await order_service.update_order_delivery_fail_reason(
                                            order_id, combined_reason
                                        )
                                        logger.warning(
                                            f"【{self.cookie_id}】订单 {order_id} 合并失败原因已写入: {combined_reason}"
                                        )
                                    except Exception as _sbc_err:
                                        logger.warning(
                                            f"【{self.cookie_id}】订单 {order_id} 写入合并失败原因失败: {self._safe_str(_sbc_err)}"
                                        )
                        except Exception as e:
                            logger.exception(f"【{self.cookie_id}】更新订单状态失败: order_id={order_id}, {e}")
                            if agent_deliveries and not settlement_fail_reason:
                                await self.send_delivery_failure_notification(send_user_name, send_user_id, item_id,
                                    f"卡券已取出且已尝试结算，但最终发货结果保存失败：{e}；请人工核实，勿重复发卡或扣款", chat_id, order_id=order_id)
                            if settlement_fail_reason:
                                await self.send_delivery_failure_notification(send_user_name, send_user_id, item_id,
                                    f"{settlement_fail_reason}；发货结果保存失败：{e}；请立即人工核实，勿重复发卡", chat_id, order_id=order_id)
                            if delivery_stopped:
                                saved_notice = "发货结果已保存，但失败原因记录失败" if delivery_record_saved else "发货结果保存失败"
                                logger.error(
                                    f"【{self.cookie_id}】发货中断落库异常: order_id={order_id}, error={e}, "
                                    f"delivery_result={result_values}, delivery_record_saved={delivery_record_saved}, "
                                    f"delivery_content={combined_content}"
                                )
                                await self.send_delivery_failure_notification(
                                    send_user_name, send_user_id, item_id,
                                    f"{saved_notice}：{e}；{delivery_stop_msg}；"
                                    "请立即人工核实本次已取卡券内容、订单和库存，勿直接重试以免重复耗卡",
                                    chat_id, order_id=order_id,
                                )
                        else:
                            if agent_deliveries and not settlement_fail_reason and not delivery_stopped:
                                result_message = ("卡券发送成功（平台订单保持待发货）" if only_send_card_result
                                                  else "发货成功")
                                if quantity_degraded_for_dock:
                                    result_message = f"已发送 1 张对接卡券，订单数量 {quantity_to_send} 张，剩余卡密请手动补发"
                                await self.send_delivery_failure_notification(send_user_name, send_user_id, item_id,
                                                                              result_message, chat_id, order_id=order_id)
                            if settlement_fail_reason:
                                await self.send_delivery_failure_notification(send_user_name, send_user_id, item_id,
                                                                              settlement_fail_reason, chat_id, order_id=order_id)
                            if delivery_stopped:
                                await self.send_delivery_failure_notification(
                                    send_user_name, send_user_id, item_id,
                                    delivery_stop_msg if blocked_send_reason or blocked_confirm_reason else
                                    f"{delivery_stop_msg}；已取卡券内容已保存到订单，请核实后补发",
                                    chat_id, order_id=order_id,
                                )
                    else:
                        fail_msg = delivery_stop_reason or self._last_delivery_fail_reason or "未找到匹配的发货规则或获取发货内容失败"
                        if configuration_break and platform_shipping_confirmed:
                            fail_msg += "；平台已确认发货，但本次未发送卡券，请先核实订单状态"
                        logger.warning(f'[{msg_time}] 【自动发货】{fail_msg}')
                        # card_only 模式：pre_check 已写入"禁止发货原因"且已向买家发送过拦截消息，
                        # 这里若再覆盖 fail_reason 会丢失更精确的禁止发货原因，
                        # 再次给买家发通知则造成重复打扰，故跳过这两步
                        if closed_order_card_only:
                            logger.info(
                                f'[{msg_time}] 【{self.cookie_id}】card_only 模式且卡券获取失败：'
                                f'保留 pre_check 写入的禁止发货原因，不重复通知买家。order_id={order_id}'
                            )
                        else:
                            # 更新订单发货失败原因
                            await self._update_delivery_fail_reason(order_id, fail_msg)
                            # 发送自动发货失败通知
                            await self.send_delivery_failure_notification(
                                send_user_name, send_user_id, item_id, fail_msg, chat_id,
                                order_id=order_id,
                            )

                except Exception as e:
                    fail_msg = f"自动发货处理异常: {str(e)}"
                    # 记录完整堆栈，便于定位真实报错位置（fail_msg 仍用简短消息通知买家，不泄露堆栈）
                    logger.exception(f"【{self.cookie_id}】{fail_msg}")
                    # card_only 模式同上：避免覆盖禁止发货原因 + 重复通知买家
                    if closed_order_card_only:
                        logger.info(
                            f'[{msg_time}] 【{self.cookie_id}】card_only 模式发生异常：'
                            f'保留 pre_check 写入的禁止发货原因，不重复通知买家。order_id={order_id}'
                        )
                    else:
                        # 更新订单发货失败原因
                        await self._update_delivery_fail_reason(order_id, fail_msg)
                        # 发送自动发货异常通知
                        await self.send_delivery_failure_notification(
                            send_user_name, send_user_id, item_id, fail_msg, chat_id,
                            order_id=order_id,
                        )

                logger.info(f'[{msg_time}] 【{self.cookie_id}】自动发货处理完成: {lock_key}')
            
            finally:
                if local_lock_acquired and local_order_lock and local_order_lock.locked():
                    local_order_lock.release()
                # 处理完成后主动释放分布式锁。
                if distributed_lock_acquired and lock_result:
                    try:
                        released = await release_delivery_lock(lock_result)
                        if released:
                            logger.info(f'[{msg_time}] 【{self.cookie_id}】分布式锁已释放: {order_id}')
                        else:
                            logger.warning(f'[{msg_time}] 【{self.cookie_id}】分布式锁释放失败: {order_id}')
                    except Exception as e:
                        logger.warning(f'[{msg_time}] 【{self.cookie_id}】分布式锁释放异常: {order_id}, error={e}')

        except Exception as e:
            # 记录完整堆栈，便于定位真实报错位置
            logger.exception(f"统一自动发货处理异常: {self._safe_str(e)}")


    # ==================== 确认发货 ====================

    async def auto_confirm(self, order_id, item_id=None, retry_count=0, trade_text=None, force: bool = False,
                           *, delivery_binding: DeliveryCardBinding | None = None):
        """自动确认发货 - 使用重构后的确认发货服务

        force=True 用于「同意后发货」买家在提货页点击「同意」后的显式发货动作：
        仅跳过模式守卫，仍须通过对接码校验。delivery_binding 为服务端实际选中的卡券来源。
        """
        try:
            async with hold_order_dock_delivery(
                order_id, self.cookie_id, self.parent.user_id, item_id,
                binding=delivery_binding,
            ):
                return await self._auto_confirm_with_distribution_lock(
                    order_id, item_id, retry_count, trade_text, force, delivery_binding,
                )
        except DockDeliveryBlocked as error:
            return {"success": False, "dock_binding_blocked": True, "error": str(error), "order_id": order_id}

    async def _auto_confirm_with_distribution_lock(
        self, order_id, item_id, retry_count, trade_text, force, delivery_binding,
    ):
        """持有代销总开关锁调用确认发货服务，内部重试沿用外层锁。"""
        try:
            if self.is_only_send_card_enabled() and not force:
                logger.warning(
                    f"【{self.cookie_id}】只发卡券模式已开启，拒绝调用确认发货接口: order_id={order_id}"
                )
                return {
                    "success": False,
                    "skipped_only_send_card": True,
                    "error": "账号已开启只发卡券不确认发货",
                    "order_id": order_id,
                }
            # 同意后发货纵深防御：正常入口已在调用前拦截，此处兜底防止未来新增入口漏拦导致
            # 误调平台确认发货接口。不带 skipped_only_send_card 标记，避免调用方误转为"继续发卡券"。
            if self.is_agree_deliver_enabled() and not force:
                logger.warning(
                    f"【{self.cookie_id}】同意后发货模式已开启，拒绝调用确认发货接口: order_id={order_id}"
                )
                return {
                    "success": False,
                    "skipped_agree_deliver": True,
                    "error": "账号已开启同意后发货不确认发货",
                    "order_id": order_id,
                }
            logger.warning(f"【{self.cookie_id}】开始确认发货，订单ID: {order_id}")

            # 获取 account_pk
            account_pk = await db_manager.get_account_pk_by_cookie_id(self.cookie_id)
            if not account_pk:
                logger.error(f"【{self.cookie_id}】未找到账号信息")
                return {"error": "未找到账号信息", "order_id": order_id}

            async with async_session_maker() as db_session:
                # 创建确认发货服务实例
                confirm_service = ConfirmShippingService(db_session, self.session, account_pk)
                
                # 调用确认方法
                result = await confirm_service.auto_confirm(
                    order_id, item_id, retry_count, trade_text=trade_text, delivery_binding=delivery_binding,
                    dock_delivery_guarded=True,
                )
                
                # 同步更新后的cookies
                if confirm_service.cookies_str and confirm_service.cookies_str != self.cookies_str:
                    self.cookies_str = confirm_service.cookies_str
                    self.cookies = confirm_service.cookies_dict
                    logger.warning(f"【{self.cookie_id}】已同步确认发货模块更新的cookies")

                return result

        except DockDeliveryBlocked as error:
            return {"success": False, "dock_binding_blocked": True, "error": str(error), "order_id": order_id}
        except Exception as e:
            logger.error(f"【{self.cookie_id}】确认发货模块调用失败: {self._safe_str(e)}")
            return {"error": f"确认发货模块调用失败: {self._safe_str(e)}", "order_id": order_id}

    async def auto_freeshipping(self, order_id, item_id, buyer_id, retry_count=0, force: bool = False,
                                *, delivery_binding: DeliveryCardBinding | None = None):
        """自动免拼发货 - 使用重构后的免拼发货服务

        force=True 用于「同意后发货」买家在提货页点击「同意」后的显式发货动作：
        仅跳过模式守卫，仍须通过对接码校验。delivery_binding 为服务端实际选中的卡券来源。
        """
        try:
            async with hold_order_dock_delivery(
                order_id, self.cookie_id, self.parent.user_id, item_id,
                binding=delivery_binding,
            ):
                return await self._auto_freeshipping_with_distribution_lock(
                    order_id, item_id, buyer_id, retry_count, force, delivery_binding,
                )
        except DockDeliveryBlocked as error:
            return {"success": False, "dock_binding_blocked": True, "error": str(error), "order_id": order_id}

    async def _auto_freeshipping_with_distribution_lock(
        self, order_id, item_id, buyer_id, retry_count, force, delivery_binding,
    ):
        """持有代销总开关锁调用免拼发货服务，内部重试沿用外层锁。"""
        try:
            if self.is_only_send_card_enabled() and not force:
                logger.warning(
                    f"【{self.cookie_id}】只发卡券模式已开启，拒绝调用免拼发货接口: order_id={order_id}"
                )
                return {
                    "success": False,
                    "skipped_only_send_card": True,
                    "error": "账号已开启只发卡券不确认发货",
                    "order_id": order_id,
                }
            # 同意后发货纵深防御：正常入口已在调用前拦截，此处兜底防止未来新增入口漏拦导致
            # 误调平台免拼发货接口。不带 skipped_only_send_card 标记，避免调用方误转为"继续发卡券"。
            if self.is_agree_deliver_enabled() and not force:
                logger.warning(
                    f"【{self.cookie_id}】同意后发货模式已开启，拒绝调用免拼发货接口: order_id={order_id}"
                )
                return {
                    "success": False,
                    "skipped_agree_deliver": True,
                    "error": "账号已开启同意后发货不确认发货",
                    "order_id": order_id,
                }
            logger.warning(f"【{self.cookie_id}】开始免拼发货，订单ID: {order_id}")

            # 获取 account_pk
            account_pk = await db_manager.get_account_pk_by_cookie_id(self.cookie_id)
            if not account_pk:
                logger.error(f"【{self.cookie_id}】未找到账号信息")
                return {"error": "未找到账号信息", "order_id": order_id}

            async with async_session_maker() as db_session:
                # 创建免拼发货服务实例
                freeshipping_service = FreeshippingService(db_session, self.session, account_pk)
                
                # 调用免拼发货方法
                result = await freeshipping_service.auto_freeshipping(
                    order_id, item_id, buyer_id, retry_count, delivery_binding=delivery_binding,
                    dock_delivery_guarded=True,
                )
                
                # 同步更新后的cookies
                if freeshipping_service.cookies_str and freeshipping_service.cookies_str != self.cookies_str:
                    self.cookies_str = freeshipping_service.cookies_str
                    self.cookies = freeshipping_service.cookies_dict
                    logger.warning(f"【{self.cookie_id}】已同步免拼发货模块更新的cookies")

                return result

        except DockDeliveryBlocked as error:
            return {"success": False, "dock_binding_blocked": True, "error": str(error), "order_id": order_id}
        except Exception as e:
            logger.error(f"【{self.cookie_id}】免拼发货模块调用失败: {self._safe_str(e)}")
            return {"error": f"免拼发货模块调用失败: {self._safe_str(e)}", "order_id": order_id}


    # ==================== 自动发货核心逻辑 ====================

    async def _resolve_buyer_name_for_variable(
        self,
        card_description: str,
        chat_id: str,
        send_user_name: str,
    ) -> str:
        """解析备注变量 {buyer_name} 应使用的买家昵称

        仅当卡券备注中确实包含 {buyer_name} 变量时，才尝试获取买家闲鱼明文昵称
        （复用订单 buyer_fish_nick 的 mtop user.query 逻辑），避免无谓的接口请求。

        取值优先级：
          1. 预检查阶段已获取的 self._current_buyer_fish_nick（命中则直接复用）
          2. 备注含变量且上面为空时，用 chat_id 实时调用 get_buyer_fish_nick 获取明文昵称
          3. 仍取不到则回退到推送消息携带的昵称 send_user_name；
             但自动发货多由「我已付款，等待你发货」等系统提醒消息触发，此时
             send_user_name 实为系统提醒标题（reminderTitle）而非真实昵称，
             这类系统占位文案不能当作买家昵称，需过滤为空。

        Args:
            card_description: 卡券备注内容
            chat_id: 聊天会话ID（user.query 的 sessionId）
            send_user_name: 推送消息携带的买家昵称（兜底）

        Returns:
            用于替换 {buyer_name} 的昵称字符串
        """
        # 推送昵称兜底：过滤掉系统提醒标题等占位文案
        fallback = send_user_name or ''
        if self._is_system_placeholder_name(fallback):
            fallback = ''

        # 备注无 {buyer_name} 变量，无需额外获取，直接返回兜底值
        if not card_description or '{buyer_name}' not in card_description:
            return fallback

        # 优先复用预检查阶段已获取的明文昵称
        cached_nick = getattr(self, '_current_buyer_fish_nick', None)
        if cached_nick:
            return cached_nick

        # 备注需要变量但缓存为空，用 chat_id 实时获取明文昵称
        if chat_id:
            try:
                fish_nick = await get_buyer_fish_nick(
                    self.cookies_str, chat_id, self.cookie_id
                )
                if fish_nick:
                    # 回写实例属性，供后续写库等复用
                    self._current_buyer_fish_nick = fish_nick
                    return fish_nick
            except Exception as e:
                logger.warning(
                    f"【{self.cookie_id}】备注变量获取买家明文昵称失败，"
                    f"回退推送昵称: {self._safe_str(e)}"
                )

        return fallback

    # 自动发货常由系统提醒消息触发，reminderTitle 会落到这些系统占位文案上，
    # 它们不是真实买家昵称，替换 {buyer_name} 时需排除
    _SYSTEM_PLACEHOLDER_NAMES = {
        '系统',
        '等待你发货',
        '等待您发货',
        '我已付款，等待你发货',
        '我已付款，等待您发货',
        '我已付款，请添加自提信息',
        '已付款，待发货',
        '记得及时发货',
        '我已拍下，待付款',
        '买家已付款',
        '付款完成',
    }

    def _is_system_placeholder_name(self, name: str) -> bool:
        """判断昵称是否为系统提醒占位文案（非真实买家昵称）"""
        if not name:
            return True
        cleaned = name.strip().strip('[]【】')
        return cleaned in self._SYSTEM_PLACEHOLDER_NAMES

    async def _auto_delivery(
        self,
        item_id: str,
        item_title: str = None,
        order_id: str = None,
        send_user_id: str = None,
        chat_id: str = None,
        send_user_name: str = None,
        skip_confirm: bool = False,
        closed_order_card_only: bool = False,
        *,
        expected_selection: DeliveryCardSelection | None = None,
    ):
        """自动发货功能 - 根据商品ID获取卡券，执行延时，确认发货，发送内容

        Args:
            skip_confirm: 跳过确认发货接口（auto_confirm）。
            closed_order_card_only: 是否属于"禁止发货 + 关闭订单后只发卡券"场景。
                该场景下对接卡券不发送，避免订单关闭后的额外财务损失；账号级只发卡券模式
                虽然同样跳过确认接口，但仍按正常规则发送对接卡券。
            expected_selection: 本订单前一轮已取卡券的来源和模式；变化时不继续取卡。
        """
        try:
            from common.db.compat import db_manager

            # 处理过程中刚开启账号级开关时，也必须立即停止后续确认发货调用。
            account_only_send_card = self.is_only_send_card_enabled()
            skip_confirm = skip_confirm or account_only_send_card
            platform_shipping_confirmed = False
            skipped_only_send_card = account_only_send_card

            logger.info(f"开始自动发货检查: 商品ID={item_id}")

            if not item_id or item_id == "未知商品":
                self._last_delivery_fail_reason = f"商品ID无效，无法自动发货: {item_id}"
                logger.warning(f"商品ID无效，无法自动发货: {item_id}")
                return None

            # 检查商品是否为多规格商品
            is_multi_spec = db_manager.get_item_multi_spec_status(self.cookie_id, item_id)
            logger.info(f"商品 {item_id} 多规格状态: {is_multi_spec}")
            
            spec_name = None
            spec_value = None

            # 如果是多规格商品且有订单ID，获取规格信息
            if is_multi_spec and order_id:
                logger.info(f"检测到多规格商品，获取订单规格信息: {order_id}")
                try:
                    order_detail = await self.fetch_order_detail_info(order_id, item_id, send_user_id)
                    if order_detail and isinstance(order_detail, dict):
                        spec_name = order_detail.get('spec_name', '')
                        spec_value = order_detail.get('spec_value', '')
                        if spec_name and spec_value:
                            logger.info(f"获取到规格信息: {spec_name} = {spec_value}")
                        else:
                            logger.warning(f"未能获取到规格信息")
                    else:
                        logger.warning(f"获取订单详情失败")
                except Exception as e:
                    logger.error(f"获取订单规格信息失败: {self._safe_str(e)}")

            # 根据商品ID获取卡券（含来源信息：own/dock_l1/dock_l2）
            logger.info(f"根据商品ID获取卡券: {item_id}")
            try:
                cards = db_manager.get_cards_by_item_id(
                    item_id, spec_name, spec_value, user_id=self.parent.user_id
                )
            except Exception as error:
                self._last_delivery_fail_reason = f"查询当前卡券授权失败：{error}"
                logger.exception(f"【{self.cookie_id}】订单 {order_id} {self._last_delivery_fail_reason}")
                return {
                    "content": None,
                    "delivery_configuration_changed": True,
                    "early_break_reason": self._last_delivery_fail_reason,
                    "platform_shipping_confirmed": platform_shipping_confirmed,
                }
            
            if not cards:
                self._last_delivery_fail_reason = f"商品 {item_id} 未配置卡券，无法自动发货"
                logger.warning(f"❌ 商品 {item_id} 未配置卡券，无法自动发货")
                return {
                    "content": None,
                    "delivery_configuration_changed": True,
                    "early_break_reason": self._last_delivery_fail_reason,
                    "platform_shipping_confirmed": platform_shipping_confirmed,
                }
            
            card = select_automatic_delivery_card(cards)
            
            if not card:
                self._last_delivery_fail_reason = f"商品 {item_id} 未在任何来源中唯一匹配到卡券，跳过自动发货（共 {len(cards)} 条关联）"
                logger.warning(f"⚠️ 商品 {item_id} 未在任何来源中唯一匹配到卡券，跳过自动发货（共 {len(cards)} 条关联）")
                return {
                    "content": None,
                    "delivery_configuration_changed": True,
                    "early_break_reason": self._last_delivery_fail_reason,
                    "platform_shipping_confirmed": platform_shipping_confirmed,
                }
            
            # 对接卡券发货前校验：最低售价 + 金额覆盖手续费和成本
            binding = delivery_card_binding(card)
            card_source, dock_record_id = binding.source, binding.dock_id
            selection = DeliveryCardSelection(binding, card['type'], bool(card.get('use_no_logistics_form')))
            if expected_selection is not None and selection != expected_selection:
                return {"content": None, "delivery_configuration_changed": True,
                        "early_break_reason": "订单商品的卡券来源或发货模式已变更，已停止继续取卡",
                        "platform_shipping_confirmed": platform_shipping_confirmed}

            # card_only 模式（禁止发货 + 主动关闭订单 + 仅发卡券）下，对接卡券会让货主双重亏损：
            #   - 闲鱼订单被关闭 → 买家拿到全额退款
            #   - 但 _create_agent_order 仍会扣货主对接账户余额并分润给上下级代理
            # 为避免这种意外财务损失，对接卡券一律不走 card_only 流程，等同于 block：
            # 订单已被关闭，但卡券不发送。
            if closed_order_card_only and card_source in ('dock_l1', 'dock_l2'):
                self._last_delivery_fail_reason = (
                    f"card_only 模式不适用于对接卡券（card_source={card_source}），"
                    f"为避免货主财务损失，跳过卡券发送（订单已被关闭）"
                )
                logger.warning(
                    f"⚠️ 【{self.cookie_id}】card_only 模式 + 对接卡券：跳过卡券发送，"
                    f"order_id={order_id}, card_source={card_source}"
                )
                return None

            if card_source in ('dock_l1', 'dock_l2') and order_id:
                if not await self._validate_dock_delivery(order_id, card, item_id=item_id):
                    # _validate_dock_delivery 已在内部设置 self._last_delivery_fail_reason
                    logger.warning(f"⚠️ 对接卡券发货校验未通过，跳过自动发货: 订单={order_id}, 来源={card_source}"
                                   f", 原因={self._last_delivery_fail_reason}")
                    return {"content": None, "delivery_configuration_changed": True,
                            "early_break_reason": self._last_delivery_fail_reason,
                            "platform_shipping_confirmed": platform_shipping_confirmed}
            
            # 构建与原有rule格式兼容的数据结构
            rule = {
                'card_id': card.get('id'),
                'card_name': card.get('name'),
                'card_type': card.get('type'),
                'card_text_content': card.get('text_content'),
                'card_data_content': card.get('data_content'),
                'card_image_url': card.get('image_url'),
                'card_image_urls': card.get('image_urls'),  # 多图片URL列表
                'card_api_config': card.get('api_config'),
                'card_delay_seconds': card.get('delay_seconds', 0),
                'use_no_logistics_form': bool(card.get('use_no_logistics_form', False)),
                'card_description': card.get('description'),
                'is_multi_spec': card.get('is_multi_spec', False),
                'spec_name': card.get('spec_name'),
                'spec_value': card.get('spec_value'),
                'keyword': item_id,  # 使用商品ID作为关键字标识
            }

            # 匹配结果日志
            if rule.get('is_multi_spec'):
                logger.info(f"🎯 匹配多规格卡券: {rule['card_name']} ({rule['card_type']}) [{rule['spec_name']}:{rule['spec_value']}]")
            else:
                logger.info(f"✅ 匹配卡券: {rule['card_name']} ({rule['card_type']})")

            # 获取延时设置
            delay_seconds = rule.get('card_delay_seconds', 0)

            # 执行延时（不管是否确认发货，只要有延时设置就执行）
            if delay_seconds and delay_seconds > 0:
                logger.info(f"检测到发货延时设置: {delay_seconds}秒，开始延时...")
                await asyncio.sleep(delay_seconds)
                logger.info(f"延时完成")

                # 延时期间可能解绑、删除或停用，平台确认前重新检查实际用户的授权。
                try:
                    current_cards = db_manager.get_cards_by_item_id(
                        item_id, spec_name, spec_value, user_id=self.parent.user_id
                    )
                except Exception as error:
                    self._last_delivery_fail_reason = f"发货延时后重新校验卡券授权失败：{error}"
                    logger.exception(
                        f"【{self.cookie_id}】订单 {order_id} {self._last_delivery_fail_reason}"
                    )
                    return {
                        "content": None,
                        "delivery_configuration_changed": True,
                        "early_break_reason": self._last_delivery_fail_reason,
                        "platform_shipping_confirmed": platform_shipping_confirmed,
                    }
                if not any(
                    current.get('id') == card.get('id')
                    and current.get('card_source', 'own') == card_source
                    and (current.get('dock_record_id') or 0) == (dock_record_id or 0)
                    for current in current_cards
                ):
                    self._last_delivery_fail_reason = "发货延时期间卡券已删除、停用或解绑，请重新检查配置"
                    logger.warning(self._last_delivery_fail_reason)
                    return {
                        "content": None,
                        "delivery_configuration_changed": True,
                        "early_break_reason": self._last_delivery_fail_reason,
                        "platform_shipping_confirmed": platform_shipping_confirmed,
                    }

            if rule['card_type'] == 'api':
                try:
                    parse_card_api_config(rule.get('api_config') or rule.get('card_api_config'))
                except CardApiConfigurationError as error:
                    self._last_delivery_fail_reason = str(error)
                    logger.opt(exception=error).error("API卡券配置无效：order_id={} card_id={}", order_id, rule['card_id'])
                    return {"content": None, "delivery_configuration_changed": True,
                            "early_break_reason": str(error), "platform_shipping_confirmed": platform_shipping_confirmed}

            use_no_logistics_form = rule.get('use_no_logistics_form', False)
            form_trade_text = str(rule.get('card_text_content') or '').strip()
            if use_no_logistics_form:
                if rule['card_type'] != 'text' or not form_trade_text:
                    self._last_delivery_fail_reason = "无需邮寄表单发货仅支持非空的固定文字卡券"
                    return None
                if not order_id or skip_confirm or not self.is_auto_confirm_enabled():
                    self._last_delivery_fail_reason = "无需邮寄表单发货需要订单ID并开启自动确认发货"
                    return None

            # 如果调用方明确指示跳过确认发货（如"禁止发货 + 关闭订单后只发卡券"场景），
            # 直接跳过 confirm 步骤，但仍要继续走下方的卡券生成与发送流程。
            if skip_confirm and order_id:
                logger.info(
                    f"【{self.cookie_id}】skip_confirm=True，跳过确认发货接口，"
                    f"直接进入卡券生成流程: order_id={order_id}"
                )

            # 如果开启了"卡券发送成功再确认发货"开关，跳过此处的确认发货，
            # 由外层 _handle_auto_delivery 在卡券发送成功后再执行确认发货。
            # 前提：自动确认发货必须开启，否则整个发货流程都不应执行。
            send_before_confirm_mode = (
                not use_no_logistics_form
                and not skip_confirm
                and self.is_send_before_confirm_enabled()
            )
            if send_before_confirm_mode and order_id:
                if not self.is_auto_confirm_enabled():
                    self._last_delivery_fail_reason = f"自动确认发货已关闭，且卡券发送成功再确认发货开关已开启，无法发送卡券"
                    logger.warning(f"【{self.cookie_id}】自动确认发货已关闭，卡券发送成功再确认发货开关已开启，不发送卡券: {order_id}")
                    return None
                logger.info(
                    f"【{self.cookie_id}】send_before_confirm=True，跳过此处确认发货，"
                    f"将在卡券发送成功后再确认发货: order_id={order_id}"
                )

            # 如果有订单ID，执行确认发货（除非显式 skip_confirm 或 send_before_confirm 模式）
            if order_id and not skip_confirm and not send_before_confirm_mode:
                # 检查是否启用自动确认发货
                if not self.is_auto_confirm_enabled():
                    logger.info(f"自动确认发货已关闭，跳过订单 {order_id}")
                    # 如果开启了"发货成功再发卡券"开关，自动确认关闭意味着无法确认发货，不发送卡券
                    if self.is_confirm_before_send_enabled():
                        self._last_delivery_fail_reason = f"自动确认发货已关闭，且发货成功再发卡券开关已开启，无法发送卡券"
                        logger.warning(f"【{self.cookie_id}】自动确认发货已关闭，发货成功再发卡券开关已开启，不发送卡券: {order_id}")
                        return None
                else:
                    # 检查确认发货冷却时间
                    current_time = time.time()
                    should_confirm = True

                    if order_id in self.confirmed_orders:
                        last_confirm_time = self.confirmed_orders[order_id]
                        if current_time - last_confirm_time < self.order_confirm_cooldown:
                            logger.info(f"订单 {order_id} 已在 {self.order_confirm_cooldown} 秒内确认过，跳过重复确认")
                            should_confirm = False

                    if should_confirm:
                        logger.info(f"开始自动确认发货: 订单ID={order_id}, 商品ID={item_id}")
                        confirm_result = await self.auto_confirm(
                            order_id,
                            item_id,
                            trade_text=form_trade_text if use_no_logistics_form else None,
                            delivery_binding=binding,
                        )
                        if confirm_result.get('dock_binding_blocked'):
                            self._last_delivery_fail_reason = confirm_result['error']
                            return {"content": None, "delivery_configuration_changed": True,
                                    "early_break_reason": self._last_delivery_fail_reason,
                                    "platform_shipping_confirmed": platform_shipping_confirmed}
                        if confirm_result.get('skipped_only_send_card'):
                            if use_no_logistics_form:
                                self._last_delivery_fail_reason = "只发卡券模式已开启，无法提交无需邮寄表单"
                                return None
                            skipped_only_send_card = True
                            skip_confirm = True
                            logger.info(
                                f"【{self.cookie_id}】确认发货过程中切换为只发卡券，"
                                f"跳过平台发货并继续发送卡券: order_id={order_id}"
                            )
                        elif confirm_result.get('success'):
                            platform_shipping_confirmed = True
                            self.confirmed_orders[order_id] = current_time
                            
                            # 检查是否是"已发货成功"的响应
                            success_msg = confirm_result.get('message', '')
                            if 'ORDER_ALREADY_DELIVERY' in success_msg or '已发货成功' in success_msg:
                                logger.info(f"【{self.cookie_id}】订单 {order_id} 已发货过，只更新数据库状态，不再发送卡券")
                                
                                # 更新订单状态为已发货
                                try:
                                    async with async_session_maker() as db_session:
                                        order_service = OrderService(db_session)
                                        # 确认发货成功但不发送卡券，记录发货方式为"自动发货"，内容为空
                                        await order_service.update_order_delivery_info(
                                            order_no=order_id,
                                            status="shipped",
                                            delivery_method="auto",
                                            delivery_content="订单已确认发货（闲鱼平台已发货）",
                                            buyer_fish_nick=self._current_buyer_fish_nick,
                                        )
                                    logger.info(f"【{self.cookie_id}】订单 {order_id} 状态已更新为已发货")
                                except Exception as e:
                                    logger.error(f"【{self.cookie_id}】更新订单状态失败: {self._safe_str(e)}")
                                
                                # 标记已发货，防止重复处理
                                self.mark_delivery_sent(order_id)
                                
                                # 直接返回None，不再发送卡券内容
                                self._last_delivery_fail_reason = f"订单 {order_id} 已发货过，不再发送卡券"
                                return None
                            
                            logger.info(f"🎉 自动确认发货成功！订单ID: {order_id}")
                        else:
                            confirm_error = confirm_result.get('error', '未知错误')
                            logger.warning(f"⚠️ 自动确认发货失败: {confirm_error}")
                            if use_no_logistics_form:
                                self._last_delivery_fail_reason = f"无需邮寄表单发货失败: {confirm_error}"
                                return None
                            # 检查“发货成功再发卡券”开关，如果开启则不发送卡券
                            if self.is_confirm_before_send_enabled():
                                self._last_delivery_fail_reason = f"自动确认发货失败，发货成功再发卡券开关已开启，不发送卡券: {confirm_error}"
                                logger.warning(f"【{self.cookie_id}】发货成功再发卡券开关已开启，确认发货失败，不发送卡券: {order_id}")
                                return None

            # 检查是否存在订单ID，只有存在订单ID才处理发货内容
            if order_id:
                # 保存订单基本信息到数据库（如果还没有详细信息）
                try:
                    # 检查cookie_id是否在cookies表中存在
                    cookie_info = db_manager.get_cookie_by_id(self.cookie_id)
                    if not cookie_info:
                        logger.warning(f"Cookie ID {self.cookie_id} 不存在于cookies表中，丢弃订单 {order_id}")
                    else:
                        existing_order = db_manager.get_order_by_id(order_id)
                        if not existing_order:
                            # 插入基本订单信息
                            success = db_manager.insert_or_update_order(
                                order_id=order_id,
                                item_id=item_id,
                                buyer_id=send_user_id,
                                cookie_id=self.cookie_id,
                                chat_id=chat_id
                            )
                            
                            # 使用订单状态处理器设置状态
                            if success and self.order_status_handler:
                                try:
                                    self.order_status_handler.handle_order_basic_info_status(
                                        order_id=order_id,
                                        cookie_id=self.cookie_id,
                                        context="自动发货-基本信息",
                                        item_id=item_id,
                                        buyer_id=send_user_id,
                                    )
                                except Exception as e:
                                    logger.error(f"【{self.cookie_id}】订单状态处理器调用失败: {self._safe_str(e)}")
                            
                            if success:
                                logger.info(f"保存基本订单信息到数据库: {order_id}")
                except Exception as db_e:
                    logger.error(f"保存基本订单信息失败: {self._safe_str(db_e)}")

                # 开始处理发货内容
                logger.info(f"开始处理发货内容，规则: {rule['keyword']} -> {rule['card_name']} ({rule['card_type']})")

                delivery_content = None
                text_content = None  # 文字内容

                if card_source in ('dock_l1', 'dock_l2') and rule['card_type'] != 'data':
                    try:
                        async with async_session_maker() as session:
                            await load_authorized_delivery_card(
                                session, item_id, spec_name, spec_value, user_id=self.parent.user_id,
                                card_id=binding.card_id, expected_binding=(card_source, dock_record_id),
                                expected_mode=(rule['card_type'], use_no_logistics_form),
                            )
                    except CardAccessError as error:
                        self._last_delivery_fail_reason = str(error)
                        return {"content": None, "delivery_configuration_changed": True,
                                "early_break_reason": self._last_delivery_fail_reason,
                                "platform_shipping_confirmed": platform_shipping_confirmed}

                # 根据卡券类型处理发货内容
                if rule['card_type'] == 'api':
                    # API类型：调用API获取内容，传入订单和商品信息用于动态参数替换
                    try:
                        text_content = await self._get_api_card_content(
                            rule, order_id, item_id, send_user_id, spec_name, spec_value,
                            chat_id=chat_id, send_user_name=send_user_name,
                            before_request=partial(
                                require_order_dock_delivery, order_id, self.cookie_id, self.parent.user_id, item_id,
                                binding=binding,
                            ) if card_source in ('dock_l1', 'dock_l2') else None,
                        )
                    except DockDeliveryBlocked as error:
                        return {"content": None, "delivery_configuration_changed": True,
                                "early_break_reason": str(error), "platform_shipping_confirmed": platform_shipping_confirmed}
                    except CardApiError as error:
                        self._last_delivery_fail_reason = str(error)
                        logger.opt(exception=error).error("API取卡中断：order_id={} card_id={}", order_id, rule['card_id'])
                        configuration_changed = isinstance(error, CardApiConfigurationError)
                        return {
                            "content": None, "delivery_configuration_changed": configuration_changed,
                            "api_fetch_failed": not configuration_changed, "early_break_reason": str(error),
                            "platform_shipping_confirmed": platform_shipping_confirmed,
                        }

                elif rule['card_type'] == 'yifan_api':
                    # 亦凡卡劵API类型：调用亦凡API获取内容
                    text_content = await self._get_yifan_api_card_content(rule, order_id, item_id, send_user_id, chat_id)
                    if text_content is None:
                        self._last_delivery_fail_reason = f"获取亦凡API卡券内容失败: 卡券ID={rule['card_id']}, 名称={rule['card_name']}"
                        logger.warning(self._last_delivery_fail_reason)
                        return None

                elif rule['card_type'] == 'text':
                    # 固定文字类型：直接使用文字内容
                    text_content = rule.get('card_text_content')

                elif rule['card_type'] == 'data':
                    # 批量数据类型：获取并消费第一条数据
                    try:
                        if card_source in ('dock_l1', 'dock_l2'):
                            async with async_session_maker() as session:
                                text_content = await consume_authorized_dock_data(
                                    session, item_id, spec_name, spec_value, user_id=self.parent.user_id,
                                    card_id=binding.card_id, expected_binding=(card_source, dock_record_id),
                                    expected_mode=("data", use_no_logistics_form),
                                )
                        else:
                            text_content = db_manager.consume_batch_data(rule['card_id'])
                    except Exception as error:
                        self._last_delivery_fail_reason = str(error) if isinstance(error, (CardAccessError, CardConsumptionConfigurationError)) else f"消费卡券失败，已停止后续发货：{error}"
                        logger.opt(exception=error).error("消费卡券中断: order_id={}, card_id={}", order_id, rule['card_id'])
                        return {"content": None, "delivery_configuration_changed": True,
                                "early_break_reason": self._last_delivery_fail_reason,
                                "platform_shipping_confirmed": platform_shipping_confirmed}
                    if text_content is None:
                        self._last_delivery_fail_reason = f"批量卡券数据已用完或获取失败: 卡券ID={rule['card_id']}, 名称={rule['card_name']}"
                        logger.warning(self._last_delivery_fail_reason)
                        return None

                elif rule['card_type'] == 'image':
                    # 图片类型：文字内容为空，只发送图片
                    text_content = None

                # 检查是否有图片需要发送（所有卡券类型都可以配置图片）
                image_urls = rule.get('card_image_urls') or []
                single_image_url = rule.get('card_image_url')
                card_description = rule.get('card_description', '')

                # 构建订单上下文变量（用于备注中的变量替换）
                # 尝试从数据库获取真实商品标题
                real_item_title = item_title or ''
                if not real_item_title or real_item_title == '待获取商品信息':
                    try:
                        item_info = db_manager.get_item_info(self.cookie_id, item_id)
                        if item_info:
                            real_item_title = item_info.get('title') or item_info.get('item_title') or ''
                    except Exception:
                        pass
                # 尝试获取卖家昵称（优先使用账号备注）
                seller_name = ''
                try:
                    seller_info = db_manager.get_cookie_by_id(self.cookie_id)
                    if seller_info:
                        seller_name = seller_info.get('remark') or self.cookie_id or ''
                except Exception:
                    seller_name = self.cookie_id or ''
                # 买家昵称：备注中含 {buyer_name} 变量时，优先取闲鱼明文昵称
                # （与订单 buyer_fish_nick 同一套 mtop user.query 逻辑），
                # 取不到再回退到推送消息携带的昵称 send_user_name
                buyer_name = await self._resolve_buyer_name_for_variable(
                    card_description, chat_id, send_user_name
                )
                order_context = {
                    'order_id': order_id or '',
                    'item_id': item_id or '',
                    'item_title': real_item_title,
                    'buyer_name': buyer_name,
                    'buyer_id': send_user_id or '',
                    'seller_name': seller_name,
                }
                
                # 构建发货内容
                # 格式: __DELIVERY_WITH_IMAGES__卡券ID|图片数量|图片URL1|图片URL2|...|文字内容
                # 如果没有图片，则直接返回文字内容
                if image_urls:
                    # 多图片模式
                    urls_str = "|".join(image_urls)
                    # 处理文字内容和备注信息
                    if text_content:
                        text_part = process_delivery_content_with_description(text_content, card_description, order_context)
                    elif card_description:
                        # 图片类型卡券没有text_content，但有备注，直接使用备注作为文字内容
                        text_part = _replace_order_context_variables(card_description, order_context)
                    else:
                        text_part = ""
                    delivery_content = f"__DELIVERY_WITH_IMAGES__{rule['card_id']}|{len(image_urls)}|{urls_str}|{text_part}"
                    logger.info(f"准备发送多张图片({len(image_urls)}张)和文字内容 (卡券ID: {rule['card_id']})")
                elif single_image_url:
                    # 单图片模式
                    if text_content:
                        text_part = process_delivery_content_with_description(text_content, card_description, order_context)
                    elif card_description:
                        # 图片类型卡券没有text_content，但有备注，直接使用备注作为文字内容
                        text_part = _replace_order_context_variables(card_description, order_context)
                    else:
                        text_part = ""
                    delivery_content = f"__DELIVERY_WITH_IMAGES__{rule['card_id']}|1|{single_image_url}|{text_part}"
                    logger.info(f"准备发送图片和文字内容 (卡券ID: {rule['card_id']})")
                elif text_content:
                    # 没有图片，只有文字
                    delivery_content = process_delivery_content_with_description(text_content, card_description, order_context)
                elif card_description:
                    # 没有图片也没有text_content，但有备注（图片类型卡券只填了备注）
                    delivery_content = _replace_order_context_variables(card_description, order_context)
                else:
                    # 既没有图片也没有文字也没有备注
                    logger.warning(f"卡券没有配置图片和文字内容: 卡券ID={rule['card_id']}")
                    delivery_content = None

                if use_no_logistics_form:
                    delivery_content = form_trade_text

                if delivery_content:
                    # 增加发货次数统计
                    if card_source == 'own':
                        db_manager.increment_delivery_count(rule['card_id'])
                    logger.info(f"自动发货内容已生成: 卡券ID={rule['card_id']}, 内容长度={len(delivery_content)}")
                    
                    # 如果是对接卡券，创建代理订单记录
                    card_source = card.get('card_source', 'own')
                    return {
                        'content': delivery_content,
                        'delivery_selection': selection,
                        'platform_shipping_confirmed': platform_shipping_confirmed,
                        'skipped_only_send_card': skipped_only_send_card,
                        'form_only_delivered': use_no_logistics_form,
                        'agent_settlement_card': card if card_source in ('dock_l1', 'dock_l2') else None,
                    }
                else:
                    self._last_delivery_fail_reason = f"获取发货内容失败: 卡券ID={rule['card_id']}, 卡券名称={rule.get('card_name')}, 类型={rule.get('card_type')}"
                    logger.warning(f"获取发货内容失败: 卡券ID={rule['card_id']}")
                    return None
            else:
                # 没有订单ID，记录日志但不处理发货内容
                logger.info(f"⚠️ 未检测到订单ID，跳过发货内容处理。规则: {rule['keyword']} -> {rule['card_name']} ({rule['card_type']})")
                return None

        except Exception as e:
            self._last_delivery_fail_reason = f"自动发货异常: {str(e)}"
            logger.error(f"自动发货失败: {self._safe_str(e)}")
            return None


    # ==================== 对接卡券发货校验 ====================

    async def _validate_dock_delivery(self, order_id: str, card: dict, *, item_id: str | None = None) -> bool:
        """
        校验对接卡券是否允许发货
        
        校验规则：
        0. 实际对接记录与每一级对接码绑定均仍有效
        1. 订单售价 >= 卡券最低售价（min_price）
        2. 订单售价 >= 手续费 + 各级代理成本
        3. 代理余额是否足够支付卡券成本（+手续费，若由分销商承担）
        
        Args:
            order_id: 订单号
            card: 卡券字典（含 card_source, dock_record_id, id 等）
            item_id: 实际发货商品，可用于补充验证当前卡券关联。
            
        Returns:
            True=允许发货, False=不允许
        """
        card_source = card.get('card_source', 'own')
        dock_record_id = card.get('dock_record_id')

        # 自有卡券不需要校验；代销卡券缺少对接记录不能放行。
        if card_source == 'own' and not dock_record_id:
            return True
        
        try:
            async with async_session_maker() as session:
                await require_delivery_dock_codes(
                    session, self.parent.user_id, delivery_card_binding(card), item_id=item_id,
                )
                # 获取订单售价
                sale_price_str = '0.00'
                try:
                    from common.db.compat import db_manager
                    order_info = db_manager.get_order_by_id(order_id)
                    if order_info and order_info.get('amount'):
                        sale_price_str = str(order_info['amount'])
                except Exception as e:
                    logger.warning(f"校验-获取订单售价失败: {self._safe_str(e)}")
                
                sale_price = Decimal(sale_price_str)
                logger.info(f"📋 校验-订单售价: order_id={order_id}, sale_price_str='{sale_price_str}', sale_price={sale_price}")
                
                # 获取卡券信息
                card_stmt = select(CardModel).where(CardModel.id == card.get('id'), not_deleted(CardModel), CardModel.enabled == True)
                card_result = await session.execute(card_stmt)
                card_obj = card_result.scalars().first()
                
                if not card_obj:
                    self._last_delivery_fail_reason = f"对接卡券校验失败-未找到卡券 {card.get('id')}"
                    logger.warning(f"校验-未找到卡券 {card.get('id')}，跳过发货")
                    return False
                
                card_price = Decimal(card_obj.price or '0')  # 货主对接价（卡券成本）
                min_price = Decimal(card_obj.min_price or '0') if card_obj.min_price else Decimal('0')
                fee_payer = card_obj.fee_payer  # dealer/distributor
                
                # 获取系统手续费类型和数值
                fee_type = 'fixed'
                try:
                    fee_type_stmt = select(SystemSetting.value).where(SystemSetting.key == 'distribution.fee_type')
                    fee_type_result = await session.execute(fee_type_stmt)
                    fee_type = fee_type_result.scalar() or 'fixed'
                except Exception:
                    pass
                
                fee_stmt = select(SystemSetting.value).where(SystemSetting.key == 'distribution.fee_rate')
                fee_result = await session.execute(fee_stmt)
                fee_val = fee_result.scalar()
                fee_rate = Decimal(fee_val or '0')
                
                # 根据类型计算实际手续费金额
                if fee_type == 'percent':
                    # 百分比：fee_rate 是百分比值（如 5 表示 5%）
                    fee_amount = (sale_price * fee_rate / Decimal('100')).quantize(Decimal('0.01'))
                else:
                    # 固定金额
                    fee_amount = fee_rate
                
                # 获取对接记录
                dock_stmt = select(DockRecord).where(DockRecord.id == dock_record_id, DockRecord.user_id == self.parent.user_id)
                dock_result = await session.execute(dock_stmt)
                dock_record = dock_result.scalars().first()
                
                if not dock_record:
                    self._last_delivery_fail_reason = f"对接卡券校验失败-未找到对接记录 {dock_record_id}"
                    logger.warning(f"校验-未找到对接记录 {dock_record_id}，跳过发货")
                    return False
                
                dock_level = dock_record.level
                
                # 获取当前用户ID（分销商/代理）
                from common.db.compat import db_manager
                cookie_info = db_manager.get_cookie_by_id(self.cookie_id)
                dealer_user_id = cookie_info.get('user_id') if cookie_info else 0
                
                logger.info(
                    f"📋 对接发货校验参数: 订单={order_id}, 售价={sale_price}, "
                    f"卡券成本={card_price}, 最低售价={min_price}, "
                    f"手续费类型={fee_type}, 手续费={fee_amount}, "
                    f"手续费承担方={fee_payer}, 层级={dock_level}, "
                    f"代理用户={dealer_user_id}"
                )
                
                # 校验1：最低售价
                if min_price > 0 and sale_price < min_price:
                    self._last_delivery_fail_reason = f"对接卡券校验失败-售价低于最低售价: 售价={sale_price}, 最低售价={min_price}"
                    logger.warning(
                        f"❌ 对接卡券发货校验失败-售价低于最低售价: "
                        f"订单={order_id}, 售价={sale_price}, 最低售价={min_price}"
                    )
                    return False
                
                # 校验2：根据层级检查金额是否覆盖手续费和成本
                if dock_level == 1:
                    # 一级代理：售价 >= 手续费 + 卡券成本
                    required = fee_amount + card_price
                    if sale_price < required:
                        self._last_delivery_fail_reason = f"对接卡券校验失败-一级代理售价不足: 售价={sale_price}, 所需={required}（手续费{fee_amount} + 卡券成本{card_price}）"
                        logger.warning(
                            f"❌ 对接卡券发货校验失败-一级代理售价不足: "
                            f"订单={order_id}, 售价={sale_price}, "
                            f"所需={required}（手续费{fee_amount} + 卡券成本{card_price}）"
                        )
                        return False
                    
                    # 校验3：一级代理余额校验
                    settlement = SettlementService(session)
                    dealer_balance = await settlement.check_balance(dealer_user_id)
                    if fee_payer == 'dealer':
                        # 分销商付手续费：余额需 >= 卡券成本 + 手续费
                        required_balance = card_price + fee_amount
                    else:
                        # 货主付手续费：余额需 >= 卡券成本
                        required_balance = card_price
                    
                    logger.info(
                        f"📋 一级余额校验: 代理用户={dealer_user_id}, "
                        f"余额={dealer_balance}(type={type(dealer_balance).__name__}), "
                        f"所需={required_balance}(type={type(required_balance).__name__}), "
                        f"fee_payer={fee_payer}, 结果={'通过' if dealer_balance >= required_balance else '不通过'}"
                    )
                    
                    if dealer_balance < required_balance:
                        self._last_delivery_fail_reason = f"对接卡券校验失败-一级代理余额不足: 代理用户={dealer_user_id}, 当前余额={dealer_balance}, 所需余额={required_balance}"
                        logger.warning(
                            f"❌ 对接卡券发货校验失败-一级代理余额不足: "
                            f"订单={order_id}, 代理用户={dealer_user_id}, "
                            f"当前余额={dealer_balance}, 所需余额={required_balance}"
                        )
                        return False
                        
                elif dock_level == 2:
                    # 二级代理：获取一级的 sub_dock_price 作为二级拿货价
                    level2_cost = card_price  # 默认回退到卡券成本
                    if dock_record.parent_dock_id:
                        parent_stmt = select(DockRecord.sub_dock_price).where(
                            DockRecord.id == dock_record.parent_dock_id
                        )
                        parent_result = await session.execute(parent_stmt)
                        sub_dock_price = parent_result.scalar()
                        if sub_dock_price:
                            level2_cost = Decimal(sub_dock_price)
                    
                    # 售价 >= 手续费 + 二级拿货价
                    required = fee_amount + level2_cost
                    if sale_price < required:
                        self._last_delivery_fail_reason = f"对接卡券校验失败-二级代理售价不足: 售价={sale_price}, 所需={required}（手续费{fee_amount} + 二级拿货价{level2_cost}）"
                        logger.warning(
                            f"❌ 对接卡券发货校验失败-二级代理售价不足: "
                            f"订单={order_id}, 售价={sale_price}, "
                            f"所需={required}（手续费{fee_amount} + 二级拿货价{level2_cost}）"
                        )
                        return False
                    
                    # 二级拿货价 >= 卡券成本（一级也要有利润空间）
                    if level2_cost < card_price:
                        self._last_delivery_fail_reason = f"对接卡券校验失败-二级拿货价低于卡券成本: 二级拿货价={level2_cost}, 卡券成本={card_price}"
                        logger.warning(
                            f"❌ 对接卡券发货校验失败-二级拿货价低于卡券成本: "
                            f"订单={order_id}, 二级拿货价={level2_cost}, 卡券成本={card_price}"
                        )
                        return False
                    
                    # 校验3：二级代理余额校验
                    settlement = SettlementService(session)
                    dealer_balance = await settlement.check_balance(dealer_user_id)
                    if fee_payer == 'dealer':
                        # 分销商付手续费：余额需 >= 对接成本 + 手续费
                        required_balance = level2_cost + fee_amount
                    else:
                        # 货主付手续费：余额需 >= 对接成本
                        required_balance = level2_cost
                    
                    if dealer_balance < required_balance:
                        self._last_delivery_fail_reason = f"对接卡券校验失败-二级代理余额不足: 代理用户={dealer_user_id}, 当前余额={dealer_balance}, 所需余额={required_balance}"
                        logger.warning(
                            f"❌ 对接卡券发货校验失败-二级代理余额不足: "
                            f"订单={order_id}, 代理用户={dealer_user_id}, "
                            f"当前余额={dealer_balance}, 所需余额={required_balance}"
                        )
                        return False
                
                logger.info(
                    f"✅ 对接卡券发货校验通过: 订单={order_id}, 售价={sale_price}, "
                    f"手续费={fee_amount}, 层级={dock_level}"
                )
                return True
                
        except CardAccessError as e:
            self._last_delivery_fail_reason = str(e)
            logger.warning("代销发货校验未通过：订单={}，原因={}", order_id, e)
            return False
        except (InvalidOperation, ValueError) as e:
            self._last_delivery_fail_reason = f"对接卡券校验失败-金额解析异常: {str(e)}"
            logger.error(f"校验-金额解析异常: {self._safe_str(e)}")
            return False
        except Exception as e:
            self._last_delivery_fail_reason = f"对接卡券校验异常: {str(e)}"
            logger.error(f"校验-异常: {self._safe_str(e)}")
            return False

    # ==================== 代理订单 ====================

    async def _create_agent_order(self, order_id: str, item_id: str, card: dict, delivery_content: str, buyer_id: str = None):
        """
        创建代理订单记录并执行分润结算（对接卡券发货后调用）
        
        结算流程（按新规则）：
        - 一级代理（货主付费）：一级扣卡券成本 → 货主加卡券成本 → 货主扣手续费
        - 一级代理（分销商付费）：一级扣卡券成本 → 一级扣手续费 → 货主加卡券成本
        - 二级代理（货主付费）：二级扣对接成本 → 一级加对接成本 → 一级扣卡券成本 → 货主加卡券成本 → 货主扣手续费
        - 二级代理（分销商付费）：二级扣对接成本 → 二级扣手续费 → 一级加对接成本 → 一级扣卡券成本 → 货主加卡券成本
        
        Args:
            order_id: 闲鱼订单号
            item_id: 商品ID
            card: 卡券字典（含 card_source, dock_record_id 等）
            delivery_content: 发货内容
            buyer_id: 买家ID
        """
        card_source = card.get('card_source', 'own')
        dock_record_id = card.get('dock_record_id')
        
        if not dock_record_id:
            logger.warning(f"对接卡券缺少 dock_record_id，跳过代理订单创建")
            return
        
        async with async_session_maker() as session:
            # 获取对接记录详情
            stmt = select(DockRecord).where(DockRecord.id == dock_record_id, DockRecord.user_id == self.parent.user_id)
            result = await session.execute(stmt)
            dock_record = result.scalars().first()
            
            if not dock_record:
                raise ValueError(f"已取卡券的对接记录 {dock_record_id} 不存在或归属不一致，无法结算")
            
            dock_level = dock_record.level  # 1 or 2
            
            # 获取卡券信息（成本价、手续费支付方）
            # 已授权并取出的卡券仍需结算；软删除只阻止后续取卡，不免除本次实际成本。
            card_stmt = select(CardModel).where(CardModel.id == card.get('id'))
            card_result = await session.execute(card_stmt)
            card_obj = card_result.scalars().first()
            if not card_obj:
                raise ValueError("已取卡券的保留记录不存在，无法结算，请人工核实本次发货")
            
            card_price = card_obj.price or '0.00' if card_obj else '0.00'  # 货主的对接价（卡券成本）
            fee_payer = card_obj.fee_payer if card_obj else None  # dealer/distributor
            owner_user_id = card_obj.user_id if card_obj else None  # 货主用户ID
            
            # 获取订单售价（需要先获取，百分比手续费依赖售价）
            sale_price = '0.00'
            try:
                from common.db.compat import db_manager
                order_info = db_manager.get_order_by_id(order_id)
                if order_info and order_info.get('amount'):
                    sale_price = str(order_info['amount'])
            except Exception as e:
                logger.warning(f"获取订单售价失败: {self._safe_str(e)}")
            
            # 获取系统手续费类型和数值
            fee_amount = '0'
            try:
                fee_type = 'fixed'
                fee_type_stmt = select(SystemSetting.value).where(SystemSetting.key == 'distribution.fee_type')
                fee_type_result = await session.execute(fee_type_stmt)
                fee_type = fee_type_result.scalar() or 'fixed'
                
                fee_stmt = select(SystemSetting.value).where(SystemSetting.key == 'distribution.fee_rate')
                fee_result = await session.execute(fee_stmt)
                fee_val = fee_result.scalar()
                fee_rate = Decimal(fee_val or '0')
                
                if fee_type == 'percent':
                    # 百分比：fee_rate 是百分比值（如 5 表示 5%）
                    fee_amount = str((Decimal(sale_price) * fee_rate / Decimal('100')).quantize(Decimal('0.01')))
                else:
                    # 固定金额
                    fee_amount = str(fee_rate)
            except Exception as e:
                logger.warning(f"获取手续费配置失败: {self._safe_str(e)}")
            
            # 确定上级信息和对接价格
            upstream_user_id = None
            upstream_dock_record_id = None
            level1_user_id = None  # 一级分销商（二级结算用）
            level2_cost = '0.00'   # 二级拿货价（二级结算用）
            dock_price = '0.00'    # 代理的实际拿货价（对接价格）
            
            if dock_level == 1:
                # 一级对接：拿货价=卡券成本，上级是卡券拥有者
                dock_price = card_price
                upstream_user_id = owner_user_id
            elif dock_level == 2:
                # 二级对接：上级是一级分销商
                upstream_user_id = dock_record.source_user_id
                upstream_dock_record_id = dock_record.parent_dock_id
                level1_user_id = dock_record.source_user_id
                
                # 获取一级的 sub_dock_price 作为二级拿货价
                if dock_record.parent_dock_id:
                    parent_stmt = select(DockRecord.sub_dock_price).where(
                        DockRecord.id == dock_record.parent_dock_id
                    )
                    parent_result = await session.execute(parent_stmt)
                    sub_dock_price = parent_result.scalar()
                    level2_cost = sub_dock_price or card_price  # 回退到卡券成本
                
                # 二级拿货价即为对接价格
                dock_price = level2_cost
            
            # 计算利润（售价 - 拿货价）
            try:
                profit = str(Decimal(sale_price) - Decimal(dock_price))
            except (InvalidOperation, ValueError):
                profit = '0.00'
            
            # 获取当前用户ID（分销商）
            from common.db.compat import db_manager
            cookie_info = db_manager.get_cookie_by_id(self.cookie_id)
            user_id = cookie_info.get('user_id') if cookie_info else 0
            
            # 截断发货内容（避免过长）
            truncated_content = delivery_content[:2000] if delivery_content else None
            
            # 创建代理订单记录（完整存储所有对接金额）
            agent_order = AgentOrder(
                user_id=user_id,
                order_no=order_id,
                item_id=item_id,
                card_id=card.get('id', 0),
                dock_record_id=dock_record_id,
                dock_level=dock_level,
                sale_price=sale_price,
                dock_price=dock_price,
                card_price=card_price,
                level2_cost=level2_cost if dock_level == 2 else None,
                profit=profit,
                fee_amount=fee_amount,
                fee_payer=fee_payer,
                upstream_user_id=upstream_user_id,
                upstream_dock_record_id=upstream_dock_record_id,
                owner_user_id=owner_user_id,
                delivery_content=truncated_content,
                buyer_id=buyer_id,
                status='delivered',
            )
            session.add(agent_order)
            await session.flush()  # flush 先获取 ID，但不 commit
            
            logger.info(
                f"✅ 代理订单已创建: order_no={order_id}, dock_level={dock_level}, "
                f"sale={sale_price}, dock={dock_price}, card_price={card_price}, "
                f"level2_cost={level2_cost}, fee={fee_amount}({fee_payer}), "
                f"profit={profit}, upstream_user={upstream_user_id}, owner={owner_user_id}"
            )
            
            # 执行分润结算（在同一个 session/事务中）
            settlement = SettlementService(session)
            settlement_error = None
            settlement_savepoint = None
            try:
                # 代理记录保留在外层事务；任何资金操作失败只回滚本次资金操作。
                settlement_savepoint = await session.begin_nested()
                if dock_level == 1 and owner_user_id:
                    # 一级结算
                    settlement_result = await settlement.settle_level1_order(
                        order_no=order_id,
                        dealer_user_id=user_id,
                        owner_user_id=owner_user_id,
                        dock_record_id=dock_record_id,
                        agent_order_id=agent_order.id,
                        sale_price=sale_price,
                        card_price=card_price,
                        fee_payer=fee_payer,
                        fee_amount=fee_amount,
                    )
                    
                elif dock_level == 2 and level1_user_id and owner_user_id:
                    # 二级结算
                    settlement_result = await settlement.settle_level2_order(
                        order_no=order_id,
                        dealer_user_id=user_id,
                        level1_user_id=level1_user_id,
                        owner_user_id=owner_user_id,
                        dock_record_id=dock_record_id,
                        parent_dock_record_id=upstream_dock_record_id or 0,
                        agent_order_id=agent_order.id,
                        sale_price=sale_price,
                        level2_cost=level2_cost,
                        level1_cost=card_price,
                        fee_payer=fee_payer,
                        fee_amount=fee_amount,
                    )
                else:
                    raise ValueError("代理结算缺少有效层级或收款用户信息")
                if not isinstance(settlement_result, dict) or settlement_result.get('success') is not True:
                    raise RuntimeError((settlement_result or {}).get('message') or "分润结算未返回成功结果")
                await settlement_savepoint.commit()
                agent_order.status = 'settled'
            except Exception as settle_err:
                if settlement_savepoint is not None and settlement_savepoint.is_active:
                    try:
                        await settlement_savepoint.rollback()
                    except Exception as rollback_error:
                        raise AgentSettlementCommitUncertainError(
                            f"订单 {order_id} 结算失败：{settle_err}；资金操作回滚失败：{rollback_error}"
                        ) from rollback_error
                if not session.is_active:
                    raise AgentSettlementCommitUncertainError(
                        f"订单 {order_id} 结算失败且数据库事务已失效：{settle_err}，请人工核实资金流水"
                    ) from settle_err
                settlement_error = self._safe_str(settle_err)
                logger.opt(exception=settle_err).error("分润结算失败，已回滚资金操作，保留待核实代理订单: order_id={}", order_id)
                agent_order.status = 'failed'
                agent_order.settle_remark = f'结算失败: {settlement_error}'[:500]
            
            try:
                await session.commit()
            except Exception as error:
                raise AgentSettlementCommitUncertainError(f"订单 {order_id} 的代理结算提交失败：{error}") from error
            return {"success": settlement_error is None, "agent_order_id": agent_order.id,
                    "message": f"分润结算失败：{settlement_error}" if settlement_error else "代理结算成功"}

    # ==================== API卡券获取 ====================

    async def _get_api_card_content(
        self, rule, order_id=None, item_id=None, buyer_id=None, spec_name=None, spec_value=None,
        *, chat_id=None, send_user_name=None, before_request=None,
    ) -> str:
        """用订单、商品和买家上下文请求 API 卡券；失败向发货流程传递 CardApiError。"""
        config = parse_card_api_config(rule.get('api_config') or rule.get('card_api_config'))

        async def render_body(body: CardApiBody) -> CardApiBody:
            """替换外部卡券接口 JSON 请求体中的闲鱼订单变量。"""
            return await self._replace_api_dynamic_params(
                body, order_id, item_id, buyer_id, spec_name, spec_value,
                chat_id=chat_id, send_user_name=send_user_name,
            )

        return await request_api_card_content(config, render_body=render_body, before_request=before_request)


    # ==================== 亦凡API卡券获取（委托给YifanApiHandler） ====================

    async def _get_yifan_api_card_content(self, rule, order_id=None, item_id=None, buyer_id=None, chat_id=None):
        """调用亦凡卡劵API获取内容 - 委托给YifanApiHandler处理"""
        return await self._yifan_api_handler.get_yifan_api_card_content(rule, order_id, item_id, buyer_id, chat_id)

    async def _call_yifan_api_with_account(self, rule, account, order_id=None, item_id=None, buyer_id=None, chat_id=None):
        """使用确认的账号调用亦凡API - 委托给YifanApiHandler处理"""
        return await self._yifan_api_handler.call_yifan_api_with_account(rule, account, order_id, item_id, buyer_id, chat_id)

    async def _ask_for_recharge_account(self, chat_id, buyer_id, rule, order_id=None, item_id=None):
        """询问客户充值账号并设置等待状态 - 委托给YifanApiHandler处理"""
        return await self._yifan_api_handler.ask_for_recharge_account(chat_id, buyer_id, rule, order_id, item_id)

    # ==================== API参数替换 ====================

    async def _replace_api_dynamic_params(self, params, order_id=None, item_id=None, buyer_id=None, spec_name=None, spec_value=None, chat_id=None, send_user_name=None):
        """替换API请求参数中的动态参数"""
        try:
            if not params:
                return params

            # 获取订单和商品信息
            order_info = None
            item_info = None

            # 如果有订单ID，获取订单信息
            if order_id:
                try:
                    from common.db.compat import db_manager
                    # 尝试从数据库获取订单信息
                    order_info = db_manager.get_order_by_id(order_id)
                    if not order_info:
                        # 如果数据库中没有，尝试通过API获取
                        order_detail = await self.fetch_order_detail_info(order_id, item_id, buyer_id)
                        if order_detail:
                            order_info = order_detail
                            logger.warning(f"通过API获取到订单信息: {order_id}")
                        else:
                            logger.warning(f"无法获取订单信息: {order_id}")
                    else:
                        logger.warning(f"从数据库获取到订单信息: {order_id}")
                except Exception as e:
                    logger.warning(f"获取订单信息失败: {self._safe_str(e)}")

            # 如果有商品ID，获取商品信息
            if item_id:
                try:
                    from common.db.compat import db_manager
                    item_info = db_manager.get_item_info(self.cookie_id, item_id)
                    if item_info:
                        logger.warning(f"从数据库获取到商品信息: {item_id}")
                    else:
                        logger.warning(f"无法获取商品信息: {item_id}")
                except Exception as e:
                    logger.warning(f"获取商品信息失败: {self._safe_str(e)}")

            # 构建参数映射
            param_mapping = {
                'order_id': order_id or '',
                'item_id': item_id or '',
                'buyer_id': buyer_id or '',
                'cookie_id': self.cookie_id or '',
                'spec_name': spec_name or '',
                'spec_value': spec_value or '',
                'timestamp': str(int(time.time())),
            }

            # 买家明文昵称：仅当参数中含 {buyer_name} 时才解析（避免无谓的接口请求）
            # 复用备注变量同一套逻辑：优先已获取的明文昵称，再用 chat_id 实时查询，
            # 最后过滤系统提醒占位文案后回退到推送昵称
            params_text = json.dumps(params, ensure_ascii=False)
            if '{buyer_name}' in params_text:
                param_mapping['buyer_name'] = await self._resolve_buyer_name_for_variable(
                    params_text, chat_id, send_user_name
                )

            # 从订单信息中提取参数
            if order_info:
                param_mapping.update({
                    'order_amount': str(order_info.get('amount', '')),
                    'order_quantity': str(order_info.get('quantity', '')),
                })

            # 从商品信息中提取参数
            if item_info:
                # 处理商品详情，如果是JSON字符串则提取detail字段
                item_detail = item_info.get('item_detail', '')
                if item_detail:
                    try:
                        # 尝试解析JSON
                        detail_data = json.loads(item_detail)
                        if isinstance(detail_data, dict) and 'detail' in detail_data:
                            item_detail = detail_data['detail']
                    except (json.JSONDecodeError, TypeError):
                        # 如果不是JSON或解析失败，使用原始字符串
                        pass

                param_mapping.update({
                    'item_detail': item_detail,
                })

            # 递归替换参数
            replaced_params = recursive_replace_params(params, param_mapping)

            if replaced_params != params:
                logger.info(f"API动态参数替换完成，参数映射: {param_mapping}")

            return replaced_params

        except Exception as e:
            logger.exception(f"替换API动态参数失败: {self._safe_str(e)}")
            raise CardApiError("API卡券动态参数替换失败，请检查卡券配置") from e

    # ==================== 买家信用/评价检查 ====================

    async def check_buyer_rate_count(self, buyer_id: str, retry_count: int = 0) -> int:
        """检查买家的信用/评价数（来自卖家维度的评价记录数）

        调用闲鱼接口 mtop.idle.web.trade.rate.list 获取买家被评价的总数。
        参照 `_fetch_order_detail_from_api` 实现：
        - 第一次拿到的 set-cookie 通过 `_handle_response_cookies` 写回，重试时使用更新后的 cookie 重新签名
        - 接口调用失败/网络异常时最多重试 3 次

        Args:
            buyer_id: 买家用户ID（不带 @goofish 后缀）
            retry_count: 当前重试次数（递归内部使用）

        Returns:
            买家评价总数 totalCount。
            - 成功调用且解析到 totalCount，返回该数字（>=0）
            - 调用失败/异常导致无法判断，返回 -1（调用方按"无法确认"处理，不应据此拒绝发货）
        """
        max_retry = 3

        if not buyer_id:
            logger.warning(f"【{self.cookie_id}】买家评价检查：buyer_id 为空，跳过")
            return -1

        if not self.cookies_str:
            logger.warning(f"【{self.cookie_id}】买家评价检查：未提供Cookie，跳过")
            return -1

        try:
            from common.utils.xianyu_utils import trans_cookies, generate_sign

            cookies = trans_cookies(self.cookies_str)
            timestamp = str(int(time.time() * 1000))
            data_payload = {
                "rateType": 0,
                "ratedUid": str(buyer_id),
                "raterType": 0,
                "rowsPerPage": 20,
                "pageNumber": 1,
                "foldFlag": 0,
                "fishAdCode": "330110",
                "extraTag": "",
            }
            data_val = json.dumps(data_payload, separators=(',', ':'), ensure_ascii=False)

            token = cookies.get('_m_h5_tk', '').split('_')[0] if cookies.get('_m_h5_tk') else ''
            if not token:
                logger.warning(f"【{self.cookie_id}】买家评价检查：Cookie中未找到 _m_h5_tk")

            sign = generate_sign(timestamp, token, data_val)

            params = {
                'jsv': '2.7.2',
                'appKey': '34839810',
                't': timestamp,
                'sign': sign,
                'v': '1.0',
                'type': 'originaljson',
                'accountSite': 'xianyu',
                'dataType': 'json',
                'timeout': '20000',
                'api': 'mtop.idle.web.trade.rate.list',
                'sessionOption': 'AutoLoginOnly',
                'spm_cnt': 'a21ybx.personal.0.0',
            }

            headers = {
                'accept': 'application/json',
                'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
                'cache-control': 'no-cache',
                'content-type': 'application/x-www-form-urlencoded',
                'pragma': 'no-cache',
                'origin': 'https://www.goofish.com',
                'referer': 'https://www.goofish.com/',
                'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36',
                'cookie': self.cookies_str.replace('\n', '').replace('\r', '') if self.cookies_str else '',
            }

            api_url = 'https://h5api.m.goofish.com/h5/mtop.idle.web.trade.rate.list/1.0/'

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    api_url,
                    params=params,
                    data={'data': data_val},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as response:
                    res_json = await response.json()

                    # 处理响应中的set-cookie，更新本地cookie（令牌过期时服务端会返回新cookie）
                    self._handle_response_cookies(response)

                    ret_list = res_json.get('ret', []) or []
                    logger.info(
                        f"【{self.cookie_id}】买家评价检查：buyer_id={buyer_id}，第{retry_count + 1}次响应 ret={ret_list}"
                    )

                    if not any('SUCCESS' in ret for ret in ret_list):
                        # 调用失败：使用更新后的 cookie 重试一次
                        if retry_count < max_retry - 1:
                            logger.info(
                                f"【{self.cookie_id}】买家评价检查失败，准备重试({retry_count + 1}/{max_retry - 1})..."
                            )
                            await asyncio.sleep(0.5)
                            return await self.check_buyer_rate_count(buyer_id, retry_count + 1)
                        logger.warning(
                            f"【{self.cookie_id}】买家评价检查多次失败：buyer_id={buyer_id}, ret={ret_list}"
                        )
                        return -1

                    data = res_json.get('data') or {}
                    total_count = data.get('totalCount')
                    if total_count is None:
                        logger.warning(
                            f"【{self.cookie_id}】买家评价响应缺少 totalCount 字段：data keys={list(data.keys())}"
                        )
                        return -1

                    try:
                        total_count_int = int(total_count)
                    except (TypeError, ValueError):
                        logger.warning(
                            f"【{self.cookie_id}】买家评价 totalCount 非数字：{total_count}"
                        )
                        return -1

                    logger.info(
                        f"【{self.cookie_id}】买家评价检查通过：buyer_id={buyer_id}, totalCount={total_count_int}"
                    )
                    return total_count_int

        except asyncio.TimeoutError:
            logger.warning(
                f"【{self.cookie_id}】买家评价检查超时（第{retry_count + 1}次）"
            )
            if retry_count < max_retry - 1:
                await asyncio.sleep(0.5)
                return await self.check_buyer_rate_count(buyer_id, retry_count + 1)
            return -1
        except Exception as e:
            logger.error(
                f"【{self.cookie_id}】买家评价检查异常（第{retry_count + 1}次）: {self._safe_str(e)}"
            )
            if retry_count < max_retry - 1:
                await asyncio.sleep(0.5)
                return await self.check_buyer_rate_count(buyer_id, retry_count + 1)
            return -1

    # ==================== 禁止发货统一拦截入口 ====================

    # ==================== 卖家主动关闭订单 ====================

    # 订单关闭原因（闲鱼后台预设文案，不可随意修改）
    _CLOSE_ORDER_REASON = "其他原因"

    async def close_order_by_seller(self, order_no: str, retry_count: int = 0) -> bool:
        """卖家主动关闭订单

        调用闲鱼接口 mtop.taobao.idle.trade.merchant.close.by.seller 主动关闭指定订单。
        关闭原因固定为 `_CLOSE_ORDER_REASON`（"其他原因"），不接受外部传入。
        参照 `_fetch_order_detail_from_api` 的重试模式：
        - 第一次拿到的 set-cookie 通过 `_handle_response_cookies` 写回，重试时使用更新后的 cookie 重新签名
        - 接口调用失败/网络异常时最多重试 3 次

        Args:
            order_no: 订单号（同时作为 tid 和 bizOrderId）
            retry_count: 当前重试次数（递归内部使用）

        Returns:
            True 表示关闭成功，False 表示失败或异常（不抛异常，由调用方决定后续）
        """
        max_retry = 3
        close_reason = self._CLOSE_ORDER_REASON

        if not order_no:
            logger.warning(f"【{self.cookie_id}】关闭订单：order_no 为空，跳过")
            return False

        if not self.cookies_str:
            logger.warning(f"【{self.cookie_id}】关闭订单：未提供Cookie，跳过")
            return False

        try:
            from common.utils.xianyu_utils import trans_cookies, generate_sign

            cookies = trans_cookies(self.cookies_str)
            timestamp = str(int(time.time() * 1000))
            data_payload = {
                "tid": str(order_no),
                "bizOrderId": str(order_no),
                "closeReason": close_reason,
            }
            data_val = json.dumps(data_payload, separators=(',', ':'), ensure_ascii=False)

            token = cookies.get('_m_h5_tk', '').split('_')[0] if cookies.get('_m_h5_tk') else ''
            if not token:
                logger.warning(f"【{self.cookie_id}】关闭订单：Cookie中未找到 _m_h5_tk")

            sign = generate_sign(timestamp, token, data_val)

            params = {
                'jsv': '2.7.2',
                'appKey': '34839810',
                't': timestamp,
                'sign': sign,
                'v': '2.0',
                'type': 'originaljson',
                'accountSite': 'xianyu',
                'dataType': 'json',
                'timeout': '20000',
                'api': 'mtop.taobao.idle.trade.merchant.close.by.seller',
                'sessionOption': 'AutoLoginOnly',
                'spm_cnt': 'a21107h.44911108.0.0',
                'spm_pre': 'a21107h.44911108.0.0',
            }

            headers = {
                'accept': 'application/json',
                'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
                'cache-control': 'no-cache',
                'content-type': 'application/x-www-form-urlencoded',
                'idle_site_biz_code': 'COMMONPRO',
                'idle_user_group_member_id': '',
                'pragma': 'no-cache',
                'origin': 'https://seller.goofish.com',
                'referer': 'https://seller.goofish.com/?site=COMMONPRO&spm=a21107h.44911108.0.0',
                'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36',
                'cookie': self.cookies_str.replace('\n', '').replace('\r', '') if self.cookies_str else '',
            }

            api_url = 'https://h5api.m.goofish.com/h5/mtop.taobao.idle.trade.merchant.close.by.seller/2.0/'

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    api_url,
                    params=params,
                    data={'data': data_val},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as response:
                    res_json = await response.json()

                    # 处理响应中的set-cookie，更新本地cookie（令牌过期时服务端会返回新cookie）
                    self._handle_response_cookies(response)

                    ret_list = res_json.get('ret', []) or []
                    logger.info(
                        f"【{self.cookie_id}】关闭订单：order_no={order_no}，第{retry_count + 1}次响应 ret={ret_list}"
                    )

                    if any('SUCCESS' in ret for ret in ret_list):
                        logger.warning(
                            f"【{self.cookie_id}】✅ 订单关闭成功：order_no={order_no}, reason={close_reason}"
                        )
                        return True

                    # 调用失败：使用更新后的 cookie 重试
                    if retry_count < max_retry - 1:
                        logger.info(
                            f"【{self.cookie_id}】关闭订单失败，准备重试({retry_count + 1}/{max_retry - 1})..."
                        )
                        await asyncio.sleep(0.5)
                        return await self.close_order_by_seller(order_no, retry_count + 1)

                    logger.warning(
                        f"【{self.cookie_id}】关闭订单多次失败：order_no={order_no}, ret={ret_list}"
                    )
                    return False

        except asyncio.TimeoutError:
            logger.warning(
                f"【{self.cookie_id}】关闭订单超时（第{retry_count + 1}次）：order_no={order_no}"
            )
            if retry_count < max_retry - 1:
                await asyncio.sleep(0.5)
                return await self.close_order_by_seller(order_no, retry_count + 1)
            return False
        except Exception as e:
            logger.error(
                f"【{self.cookie_id}】关闭订单异常（第{retry_count + 1}次）：order_no={order_no}, {self._safe_str(e)}"
            )
            if retry_count < max_retry - 1:
                await asyncio.sleep(0.5)
                return await self.close_order_by_seller(order_no, retry_count + 1)
            return False
