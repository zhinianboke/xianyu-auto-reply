"""
通知管理模块

负责处理各种类型的通知发送，包括：
- 消息通知
- Token刷新异常通知
- 发货失败通知

使用common/utils/notification_utils.py中的通知发送函数
"""
import time
import hashlib
from decimal import Decimal, InvalidOperation
from functools import partial
from loguru import logger
from sqlalchemy import select

from common.db.account_notification_query import query_account_notifications
from common.db.compat import db_manager
from common.db.session import async_session_maker
from common.models.xy_account import XYAccount
from common.utils.notification_cooldown import get_notification_cooldown
from common.utils.notification_utils import parse_notification_config
from common.utils.notification_dispatch import dispatch_notification
from common.services.token_api_mode import TOKEN_API_NAMES
from common.utils.text_utils import safe_str
from common.utils.time_utils import get_beijing_now_naive


class NotificationManager:
    """通知管理器"""

    def __init__(self, cookie_id: str):
        """初始化通知管理器
        
        Args:
            cookie_id: Cookie ID
        """
        self.cookie_id = cookie_id
        
        # 滑块线程和WebSocket事件循环共用占位，避免多个实例同时发送相同通知。
        self._cooldown = get_notification_cooldown(cookie_id)
        self.last_notification_time = self._cooldown.last_sent
        self.notification_cooldown = 300  # 5分钟
        self.token_refresh_notification_cooldown = 10800  # 3小时
    
    def _safe_str(self, e) -> str:
        """安全地将异常转换为字符串（委托公共实现）"""
        return safe_str(e)

    async def send_notification(self, send_user_name: str, send_user_id: str, 
                               send_message: str, item_id: str = None, chat_id: str = None):
        """发送消息通知"""
        notification_hash = None
        reservation = None
        notification_sent = False
        try:
            # 过滤系统默认消息
            system_messages = ['发来一条消息', '发来一条新消息']
            if send_message in system_messages:
                logger.warning(f"📱 系统消息不发送通知: {send_message}")
                return

            # 检查消息过滤规则（跳过消息通知）
            try:
                filter_keywords = db_manager.get_message_filter_keywords(self.cookie_id, 'skip_notify')
                if filter_keywords:
                    for keyword in filter_keywords:
                        if keyword and keyword in send_message:
                            logger.info(f"📱 【消息过滤】消息包含过滤关键词「{keyword}」，跳过消息通知")
                            return
            except Exception as e:
                logger.warning(f"📱 检查消息过滤规则失败: {self._safe_str(e)}")

            # 生成通知唯一标识
            notification_key = f"{chat_id or 'unknown'}_{send_user_id}_{send_message}"
            notification_hash = "chat:" + hashlib.md5(notification_key.encode('utf-8')).hexdigest()
            
            reservation = self._cooldown.reserve(notification_hash, self.notification_cooldown)
            if reservation is None:
                logger.warning("📱 相同聊天通知正在发送或处于冷却期内，跳过重复发送")
                return

            logger.info(f"📱 开始发送消息通知 - 账号: {self.cookie_id}, 买家: {send_user_name}")

            # 获取账号的通知配置
            notifications = db_manager.get_account_notifications(self.cookie_id, notify_type='chat')
            if not notifications:
                logger.warning(f"📱 账号 {self.cookie_id} 未配置消息通知，跳过通知发送")
                return

            # 获取账号备注
            remark = ""
            try:
                account_details = db_manager.get_cookie_details(self.cookie_id)
                if account_details:
                    remark = account_details.get("remark") or ""
            except Exception as e:
                logger.warning(f"获取账号详情失败: {e}")

            # 构建通知内容（与旧框架保持一致）
            account_desc = f"{self.cookie_id}({remark})" if remark else self.cookie_id
            notification_time = get_beijing_now_naive().strftime('%Y-%m-%d %H:%M:%S')
            notification_msg = f"🚨 接收消息通知\n\n" \
                             f"闲鱼账号: {account_desc}\n" \
                             f"买家: {send_user_name} (ID: {send_user_id})\n" \
                             f"商品ID: {item_id or '未知'}\n" \
                             f"聊天ID: {chat_id or '未知'}\n" \
                             f"消息内容: {send_message}\n" \
                             f"时间: {notification_time}\n\n"

            # 发送通知到各渠道
            notification_sent = await self._send_to_channels(
                notifications,
                notification_msg,
                template_type="chat",
                template_context={
                    "account": account_desc,
                    "account_id": self.cookie_id,
                    "account_remark": remark or "未知",
                    "_account_remark_raw": remark,
                    "buyer_nick": send_user_name or "未知",
                    "buyer_id": send_user_id or "未知",
                    "message": send_message or "",
                    "item_id": item_id or "未知",
                    "chat_id": chat_id or "未知",
                    "time": notification_time,
                },
            )

        except Exception as e:
            logger.exception(f"📱 处理消息通知失败: {self._safe_str(e)}")
        finally:
            self._cooldown.finish(notification_hash, reservation, notification_sent)

    async def send_delivery_failure_notification(self, send_user_name: str, send_user_id: str,
                                                  item_id: str, error_message: str, chat_id: str = None,
                                                  order_id: str = None):
        """发送自动发货结果通知。"""
        try:
            # 检查消息过滤规则（跳过消息通知）
            # 自动发货通知此前不走过滤，导致"发货成功"等结果无法被消息过滤屏蔽，此处补齐。
            # 匹配对象为发货结果文本 error_message（即通知中的"结果"字段），
            # 这样配置"发货成功"只屏蔽成功通知，失败通知的错误信息不含该关键词，仍正常发送。
            try:
                filter_keywords = db_manager.get_message_filter_keywords(self.cookie_id, 'skip_notify')
                if filter_keywords:
                    for keyword in filter_keywords:
                        if keyword and keyword in (error_message or ''):
                            logger.info(f"📱 【消息过滤】自动发货通知包含过滤关键词「{keyword}」，跳过通知")
                            return
            except Exception as e:
                logger.warning(f"📱 检查自动发货通知过滤规则失败: {self._safe_str(e)}")

            # 获取账号的通知配置
            notifications = db_manager.get_account_notifications(self.cookie_id, notify_type='delivery')
            if not notifications:
                logger.warning("未配置消息通知，跳过自动发货通知")
                return

            # 获取账号备注
            remark = ""
            try:
                account_details = db_manager.get_cookie_details(self.cookie_id)
                if account_details:
                    remark = account_details.get("remark") or ""
            except Exception as e:
                logger.warning(f"获取账号详情失败: {e}")

            buyer_nick = send_user_name or "未知"
            amount = "未知"
            quantity = "未知"
            if order_id:
                try:
                    order = db_manager.get_order_by_id(order_id, account_id=self.cookie_id)
                    if order:
                        buyer_nick = (
                            order.get("buyer_fish_nick")
                            or order.get("buyer_nick")
                            or buyer_nick
                        )
                        raw_amount = order.get("amount")
                        if raw_amount is not None:
                            amount = f"¥{Decimal(str(raw_amount)):.2f}"
                        if order.get("quantity") is not None:
                            quantity = str(order["quantity"])
                except (InvalidOperation, ValueError, TypeError) as e:
                    logger.warning(f"读取订单 {order_id} 的通知金额或数量失败: {self._safe_str(e)}")
                except Exception as e:
                    logger.warning(f"读取订单 {order_id} 的通知信息失败: {self._safe_str(e)}")

            # 构建通知内容
            account_desc = f"{self.cookie_id}({remark})" if remark else self.cookie_id
            notification_message = f"🚨 自动发货通知\n\n" \
                                 f"闲鱼账号: {account_desc}\n" \
                                 f"买家: {buyer_nick} (ID: {send_user_id or '未知'})\n" \
                                 f"订单金额: {amount}\n" \
                                 f"购买数量: {quantity}\n" \
                                 f"商品ID: {item_id or '未知'}\n" \
                                 f"聊天ID: {chat_id or '未知'}\n" \
                                 f"结果: {error_message}\n" \
                                 f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n" \
                                 f"请及时处理！"

            # 发送通知到各渠道
            await self._send_to_channels(
                notifications,
                notification_message,
                template_type="delivery",
                template_context={
                    "account": account_desc,
                    "account_id": self.cookie_id,
                    "account_remark": remark or "未知",
                    "buyer_nick": buyer_nick,
                    "buyer_id": send_user_id or "未知",
                    "message": "",
                    "item_id": item_id or "未知",
                    "chat_id": chat_id or "未知",
                    "time": time.strftime('%Y-%m-%d %H:%M:%S'),
                    "order_id": order_id or "未知",
                    "amount": amount,
                    "quantity": quantity,
                    "result": error_message or "未知",
                },
            )

        except Exception as e:
            logger.error(f"发送自动发货通知异常: {self._safe_str(e)}")

    async def send_token_refresh_notification(self, error_message: str, notification_type: str = "token_refresh",
                                             chat_id: str = None, attachment_path: str = None, 
                                             verification_url: str = None, *, expected_owner_id: int | None = None):
        """发送Token刷新异常通知
        
        Args:
            error_message: 错误消息
            notification_type: 通知类型
            chat_id: 聊天ID（可选）
            attachment_path: 附件路径（可选）
            verification_url: 验证链接（可选）
            expected_owner_id: 通知入队前确定的账号归属；后台人脸通知必须传入。
        """
        reservation = None
        notification_sent = False
        cooldown_key = notification_type if expected_owner_id is None else f"owner:{expected_owner_id}:{notification_type}"
        try:
            # 检查是否是正常的令牌过期，跳过通知
            if self._is_normal_token_expiry(error_message):
                logger.warning(f"检测到正常的令牌过期，跳过通知: {error_message}")
                return

            # 根据错误类型决定冷却时间
            if self._is_token_related_error(error_message):
                cooldown_time = self.token_refresh_notification_cooldown
            else:
                cooldown_time = self.notification_cooldown

            reservation = self._cooldown.reserve(cooldown_key, cooldown_time)
            if reservation is None:
                logger.warning("相同账号状态通知正在发送或处于冷却期内，跳过重复发送")
                return

            remark = ""
            if expected_owner_id is not None:
                # 重新核对入队时归属，不将旧人脸验证链接或截图发到账号的新归属方。
                # 人脸验证及账号异常通知也需覆盖停用账号。
                async with async_session_maker() as session:
                    notifications = await query_account_notifications(
                        session, self.cookie_id, "account", expected_owner_id=expected_owner_id, require_active=False,
                    )
                    if notifications:
                        try:
                            remark = (await session.scalar(select(XYAccount.remark).where(
                                XYAccount.account_id == self.cookie_id, XYAccount.owner_id == expected_owner_id,
                            ))) or ""
                        except Exception:
                            logger.exception("读取账号通知备注失败：账号={}", self.cookie_id)
            else:
                notifications = db_manager.get_account_notifications(self.cookie_id, notify_type='account')
                if notifications:
                    try:
                        account_details = db_manager.get_cookie_details(self.cookie_id)
                        if account_details:
                            remark = account_details.get("remark") or ""
                    except Exception:
                        logger.exception("读取账号通知备注失败：账号={}", self.cookie_id)

            if not notifications:
                logger.warning("未找到符合账号归属与订阅条件的渠道，跳过Token刷新通知：账号={}", self.cookie_id)
                return

            # 构造通知消息 - 根据通知类型使用不同标题
            notification_title_map = {
                "password_login_success": "🎉 账号密码登录成功",
                "password_error": "❌ 账号密码登录失败",
                "password_login_verification": "⚠️ 需要人脸验证",
                "captcha_success_auto_update": "✅ 滑块验证成功",
                "captcha_max_retries_exceeded": "⚠️ 滑块验证失败",
                "captcha_dependency_missing": "⚠️ 滑块验证模块缺失",
                "no_credentials": "⚠️ 未配置登录凭据",
                "token_refresh_failed": "❌ Token刷新失败",
                "token_refresh_exception": "❌ Token刷新异常",
                "cookie_update_failed": "❌ Cookie更新失败",
                "db_update_failed": "❌ 数据库更新失败",
                "cookie_id_missing": "⚠️ Cookie ID缺失",
                "face_verification_required": "⚠️ 需要人脸验证",
                "face_verification_timeout": "⚠️ 人脸验证超时",
                "account_disabled": "⚠️ 账号已自动禁用",
                "baxia_punish_captcha": "⚠️ 触发风控图形验证",
            }
            
            # 获取通知标题
            notification_title = notification_title_map.get(notification_type, "🔔 系统通知")
            
            account_desc = f"{self.cookie_id}({remark})" if remark else self.cookie_id

            # 根据不同情况构建通知消息
            if "滑块验证成功" in error_message:
                notification_msg = f"{notification_title}\n\n{error_message}\n\n闲鱼账号: {account_desc}\n时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            elif "登录成功" in error_message or notification_type == "password_login_success":
                notification_msg = f"{notification_title}\n\n{error_message}\n\n闲鱼账号: {account_desc}\n时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            elif verification_url:
                notification_msg = f"{notification_title}\n\n{error_message}\n\n闲鱼账号: {account_desc}\n时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n验证链接: {verification_url}\n"
            else:
                notification_msg = f"{notification_title}\n\n闲鱼账号: {account_desc}\n时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n详情: {error_message}\n\n请检查账号状态。\n"

            notification_sent = await self._send_to_channels(
                notifications,
                notification_msg,
                attachment_path,
                template_type="account",
                template_context={
                    "account": account_desc,
                    "account_id": self.cookie_id,
                    "account_remark": remark or "未知",
                    "title": notification_title,
                    "notification_type": notification_type,
                    "detail": error_message or "未知",
                    "chat_id": chat_id or "未知",
                    "verification_url": verification_url or "",
                    "verification_info": f"验证链接: {verification_url}" if verification_url else "",
                    "time": time.strftime('%Y-%m-%d %H:%M:%S'),
                },
                expected_owner_id=expected_owner_id,
            )

            if notification_sent:
                next_send_time = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() + cooldown_time))
                logger.info(f"Token刷新通知已发送，下次可发送时间: {next_send_time}")

        except Exception as e:
            logger.exception(f"处理Token刷新通知失败: {self._safe_str(e)}")
        finally:
            self._cooldown.finish(cooldown_key, reservation, notification_sent)

    def _is_normal_token_expiry(self, error_message: str) -> bool:
        """检查是否是正常的令牌过期"""
        no_notification_keywords = [
            'FAIL_SYS_TOKEN_EXOIRED::令牌过期',
            'FAIL_SYS_TOKEN_EXPIRED::令牌过期',
            'FAIL_SYS_TOKEN_EXOIRED',
            'FAIL_SYS_TOKEN_EXPIRED',
            'FAIL_SYS_TOKEN_EMPTY::令牌为空',
            'FAIL_SYS_TOKEN_EMPTY',
            '令牌过期',
            '令牌为空',
            'FAIL_SYS_SESSION_EXPIRED::Session过期',
            'FAIL_SYS_SESSION_EXPIRED',
            'Session过期',
            'Token定时刷新失败，将自动重试',
            'Token定时刷新失败'
        ]

        for keyword in no_notification_keywords:
            if keyword in error_message:
                return True
        return False

    def _is_token_related_error(self, error_message: str) -> bool:
        """检查是否是Token相关的错误"""
        token_error_keywords = [
            'Token刷新失败', 'Token刷新异常', 'token刷新失败', 'token刷新异常',
            'TOKEN刷新失败', 'TOKEN刷新异常',
            'FAIL_SYS_USER_VALIDATE', 'RGV587_ERROR',
            '哎哟喂,被挤爆啦', '请稍后重试',
            'punish?x5secdata', 'captcha',
            '无法获取有效token', '无法获取有效Token',
            'Token获取失败', 'token获取失败', 'TOKEN获取失败',
            'Token定时刷新失败', 'token定时刷新失败', 'TOKEN定时刷新失败',
            '初始化时无法获取有效Token', '初始化时无法获取有效token',
            'accessToken', 'access_token', '_m_h5_tk',
            # 识别内置网页 Token 接口名，避免接口报错漏判
            *TOKEN_API_NAMES.values(),
        ]

        error_message_lower = error_message.lower()
        for keyword in token_error_keywords:
            if keyword.lower() in error_message_lower:
                return True
        return False

    async def _get_current_account_channel(self, owner_id: int, channel_id: int) -> dict | None:
        """按账号原归属查询指定通知渠道，退出会话后再发送。"""
        async with async_session_maker() as session:
            current = await query_account_notifications(
                session, self.cookie_id, "account", expected_owner_id=owner_id, require_active=False,
            )
        return next((item for item in current if item['channel_id'] == channel_id), None)

    async def _can_retry_account_channel(self, owner_id: int, channel: dict) -> bool:
        """退避结束后重新校验原渠道，配置变化时不再重发旧验证通知。"""
        channel_id = channel['channel_id']
        try:
            current = await self._get_current_account_channel(owner_id, channel_id)
        except Exception:
            logger.exception("账号通知重试校验失败：账号={} 渠道ID={}", self.cookie_id, channel_id)
            return False
        return current is not None and all(
            current[key] == channel[key] for key in ('id', 'channel_type', 'channel_config')
        )

    async def _send_to_channels(self, notifications: list, message: str, attachment_path: str = None,
                                template_type: str = None, template_context: dict = None,
                                *, expected_owner_id: int | None = None) -> bool:
        """发送通知到各个渠道
        
        Args:
            notifications: 通知配置列表
            message: 通知消息
            attachment_path: 附件路径（可选）
            expected_owner_id: 后台账号通知的原归属；指定时每次分发前重新核对当前绑定和渠道。
            
        Returns:
            是否成功发送
        """
        notification_sent = False
        
        for notification in notifications:
            if not notification.get('enabled', True):
                continue
            channel_id = notification.get('channel_id')
            try:
                retry_options = {}
                if expected_owner_id is not None:
                    # 前一渠道重试期间可能已停用本渠道或转移账号；不使用最初读取的配置发送。
                    notification = await self._get_current_account_channel(expected_owner_id, channel_id)
                    if notification is None:
                        logger.info("已跳过失效的账号通知渠道：账号={} 渠道ID={}", self.cookie_id, channel_id)
                        continue
                    retry_options['before_retry'] = partial(self._can_retry_account_channel, expected_owner_id, notification)

                channel_type = notification.get('channel_type')
                channel_config = notification.get('channel_config')
                logger.info("通知渠道开始发送：账号={} 渠道ID={} 类型={}", self.cookie_id, channel_id, channel_type)
                config_data = parse_notification_config(channel_config)
                success = await dispatch_notification(
                    channel_type, config_data, message, attachment_path,
                    notification_type=template_type, template_context=template_context,
                    **retry_options,
                )
                notification_sent = notification_sent or success

            except Exception:
                logger.exception("通知渠道执行失败：账号={} 渠道ID={}", self.cookie_id, channel_id)

        return notification_sent
