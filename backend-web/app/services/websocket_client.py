"""
WebSocket 服务客户端

功能：
1. 封装对 WebSocket 服务的 HTTP 调用
2. 提供账号任务管理接口（启动、停止、重启、查询状态）
3. 委托商品搜索和数据罗盘采集
"""
from __future__ import annotations

import asyncio
import logging

import aiohttp
from starlette.requests import Request

from app.core.config import get_settings
from app.core.http_client import get_http_client
from common.schemas.browser_search import (
    INTERACTIVE_SEARCH_TIMEOUT,
    MOBILE_COMPASS_TIMEOUT,
    CompassBrowserSearchRequest,
    ItemBrowserSearchRequest,
)
from common.schemas.common import ApiResponse
from common.services.captcha.remote_timeout import get_remote_solve_timeout
from common.utils.internal_auth import (
    build_internal_auth_headers,
    is_internal_api_url,
)
from common.utils.request_disconnect import run_until_disconnected

logger = logging.getLogger(__name__)
settings = get_settings()


class WebSocketServiceClient:
    """WebSocket 服务客户端"""

    def __init__(self):
        self.base_url = settings.websocket_service_url.rstrip('/')
        self.http_client = get_http_client()

    async def search_items(self, payload: ItemBrowserSearchRequest, request: Request | None = None) -> ApiResponse:
        """委托旧版商品搜索并返回业务响应。"""
        return await self._browser_search("items", payload, INTERACTIVE_SEARCH_TIMEOUT, request)

    async def search_compass(self, payload: CompassBrowserSearchRequest, request: Request | None = None) -> ApiResponse:
        """委托数据罗盘实时搜索或采集并返回业务响应。"""
        return await self._browser_search("compass", payload, payload.timeout_seconds, request)

    async def _browser_search(
        self,
        operation: str,
        payload: ItemBrowserSearchRequest | CompassBrowserSearchRequest,
        execution_timeout: int,
        request: Request | None,
    ) -> ApiResponse:
        """使用内部鉴权调用浏览器服务，并为服务端清理预留响应时间。"""
        url = f"{self.base_url}/internal/browser-search/{operation}"
        try:
            if not is_internal_api_url(url, (settings.websocket_service_url,)):
                raise ValueError("WebSocket 服务地址配置无效")
            headers = build_internal_auth_headers(settings.internal_api_token)

            async def send() -> dict:
                response = await self.http_client.post(
                    url,
                    headers=headers,
                    json=payload.model_dump(),
                    timeout=execution_timeout + (5 if execution_timeout == MOBILE_COMPASS_TIMEOUT else 12),
                    max_retries=1,
                    allow_redirects=False,
                )
                if not isinstance(response, dict):
                    raise ValueError("浏览器服务响应格式错误")
                return response

            result = await send() if request is None else await run_until_disconnected(request, send)
            if result is None:
                return ApiResponse(success=False, code=499, message="搜索请求已断开")
            response = ApiResponse.model_validate(result)
            if not response.success and response.code == 401:
                logger.error("WebSocket 浏览器搜索内部鉴权失败，操作=%s，响应=%s", operation, result)
                return ApiResponse(success=False, code=502, message="闲鱼商品搜索服务内部鉴权失败")
            if response.success and (
                not isinstance(response.data, dict)
                or not isinstance(response.data.get("items"), list)
                or any(not isinstance(item, dict) for item in response.data["items"])
                or not isinstance(response.data.get("total"), int)
            ):
                raise ValueError("浏览器服务响应缺少商品列表或总数")
            return response
        except TimeoutError:
            logger.exception("等待 WebSocket 浏览器搜索结果超时")
            return ApiResponse(success=False, code=504, message="闲鱼商品搜索超时，请稍后重试")
        except aiohttp.ClientError:
            logger.exception("调用 WebSocket 浏览器搜索失败")
            return ApiResponse(success=False, code=503, message="闲鱼商品搜索服务暂不可用，请稍后重试")
        except (ValueError, RuntimeError):
            logger.exception("浏览器搜索内部调用配置或响应无效")
            return ApiResponse(success=False, code=502, message="闲鱼商品搜索服务配置或响应异常")

    async def start_account(self, account_id: str, cookie_value: str = None, user_id: int = None) -> dict:
        """启动账号任务
        
        Args:
            account_id: 账号ID
            cookie_value: Cookie值(可选，不传则从数据库获取)
            user_id: 用户ID(可选)
            
        Returns:
            响应数据
        """
        url = f"{self.base_url}/internal/accounts/{account_id}/start"
        try:
            data = {}
            if cookie_value:
                data["cookie_value"] = cookie_value
            if user_id:
                data["user_id"] = user_id
            response = await self.http_client.post(url, json=data if data else {})
            return response
        except Exception as e:
            logger.error(f"启动账号任务失败: {account_id}, 错误: {e}")
            return {"success": False, "message": f"启动账号任务失败: {str(e)}"}

    async def stop_account(self, account_id: str) -> dict:
        """停止账号任务
        
        Args:
            account_id: 账号ID
            
        Returns:
            响应数据
        """
        url = f"{self.base_url}/internal/accounts/{account_id}/stop"
        try:
            response = await self.http_client.post(url)
            return response
        except Exception as e:
            logger.error(f"停止账号任务失败: {account_id}, 错误: {e}")
            return {"success": False, "message": f"停止账号任务失败: {str(e)}"}

    async def restart_account(self, account_id: str) -> dict:
        """重启账号任务
        
        Args:
            account_id: 账号ID
            
        Returns:
            响应数据
        """
        url = f"{self.base_url}/internal/accounts/{account_id}/restart"
        try:
            response = await self.http_client.post(url, json={})
            return response
        except Exception as e:
            logger.error(f"重启账号任务失败: {account_id}, 错误: {e}")
            return {"success": False, "message": f"重启账号任务失败: {str(e)}"}

    async def get_account_status(self, account_id: str) -> dict:
        """查询账号任务状态
        
        Args:
            account_id: 账号ID
            
        Returns:
            响应数据
        """
        url = f"{self.base_url}/internal/accounts/{account_id}/status"
        try:
            response = await self.http_client.get(url)
            return response
        except Exception as e:
            logger.error(f"查询账号任务状态失败: {account_id}, 错误: {e}")
            return {"success": False, "message": f"查询账号任务状态失败: {str(e)}"}

    async def send_message(
        self,
        account_id: str,
        chat_id: str,
        content: str,
        message_type: str = "text",
        to_user_id: str | None = None,
        wait_result: bool = True,
    ) -> dict:
        """发送消息

        Args:
            account_id: 账号ID
            chat_id: 聊天ID
            content: 消息内容
            message_type: 消息类型（text/image）
            to_user_id: 接收方（买家）用户ID
            wait_result: 是否等待闲鱼服务端结果（识别安全拦截）

        Returns:
            响应数据
        """
        url = f"{self.base_url}/internal/accounts/{account_id}/send-message"
        try:
            # 字段名需与 websocket 内部接口 SendMessageRequest 一致（message / to_user_id）
            response = await self.http_client.post(url, json={
                "chat_id": chat_id,
                "message": content,
                "to_user_id": to_user_id,
                "wait_result": wait_result,
            })
            return response
        except Exception as e:
            logger.error(f"发送消息失败: {account_id}, 错误: {e}")
            return {"success": False, "message": f"发送消息失败: {str(e)}"}

    async def create_chat(
        self,
        account_id: str,
        buyer_id: str,
        item_id: str,
    ) -> dict:
        """创建（或获取）单聊会话
        
        调用 WebSocket 服务的内部API，通过账号的 WebSocket 连接向闲鱼发起
        /r/SingleChatConversation/create 请求，拿到 chat_id。
        
        服务端按 (pairFirst, pairSecond, bizType) 幂等生成 cid，
        已存在的会话直接返回现有 cid，不会重复创建。
        
        Args:
            account_id: 账号ID
            buyer_id: 买家用户ID（对方，不带 @goofish 后缀）
            item_id: 关联商品ID
        
        Returns:
            响应数据，成功时 data.chat_id 为会话ID
        """
        url = f"{self.base_url}/internal/accounts/{account_id}/create-chat"
        try:
            # create-chat 遇明确的 Token/Session 失效会触发「刷新 token + 断线重连 + 重试」，
            # 最坏约 73s；故单独放宽超时到 90s。该操作有副作用（会关闭并重建连接），不可安全重试，
            # 显式 max_retries=1 避免超时后重复触发 create-chat 与重连叠加。
            response = await self.http_client.post(url, json={
                "buyer_id": buyer_id,
                "item_id": item_id,
            }, timeout=90, max_retries=1)
            return response
        except Exception as e:
            logger.error(f"创建会话失败: account_id={account_id}, buyer_id={buyer_id}, 错误: {e}")
            return {"success": False, "message": f"创建会话失败: {str(e)}"}

    async def deliver_order(
        self,
        account_id: str,
        order_no: str,
        item_id: str,
        buyer_id: str,
        chat_id: str,
        card_id: int,
        is_bargain: bool = False,
        delivery_method: str = "manual",
        quantity: int = 1,
    ) -> dict:
        """订单发货
        
        调用WebSocket服务的内部API进行订单发货
        
        Args:
            account_id: 账号ID
            order_no: 订单号
            item_id: 商品ID
            buyer_id: 买家ID
            chat_id: 聊天ID
            card_id: 卡券ID
            is_bargain: 是否小刀订单
            delivery_method: 发货方式（manual-手动发货，scheduled-定时补发货，auto-自动发货）
            quantity: 订单数量，>1 时 internal API 会循环获取并发送 N 张卡券
                      （与自动发货 multi_quantity_delivery 行为对齐）
            
        Returns:
            响应数据
        """
        url = f"{self.base_url}/internal/orders/deliver"
        try:
            response = await self.http_client.post(url, json={
                "account_id": account_id,
                "order_no": order_no,
                "item_id": item_id,
                "buyer_id": buyer_id,
                "chat_id": chat_id,
                "card_id": card_id,
                "is_bargain": is_bargain,
                "delivery_method": delivery_method,
                "quantity": int(quantity) if quantity and quantity > 0 else 1,
            })
            return response
        except Exception as e:
            logger.error(f"订单发货失败: {order_no}, 错误: {e}")
            return {"success": False, "message": f"订单发货失败: {str(e)}"}


    async def agree_pickup_deliver(self, order_no: str) -> dict:
        """同意后发货：买家在公开提货页点击「同意」后触发真实发货并返回卡券内容。

        websocket 侧据 order_no 定位在线账号实例，完成 免拼(小刀)→确认发货 并取卡落库，
        返回 {success, message, data:{order_no, content, already_agreed?}}。
        """
        url = f"{self.base_url}/internal/orders/agree-pickup-deliver"
        try:
            return await self.http_client.post(url, json={"order_no": order_no})
        except Exception as e:
            logger.error(f"同意后发货失败: {order_no}, 错误: {e}")
            return {"success": False, "message": f"同意后发货失败: {str(e)}"}


    async def confirm_no_logistics(
        self,
        account_id: str,
        order_no: str,
        item_id: str,
        buyer_id: str,
        is_bargain: bool = False,
    ) -> dict:
        """无物流发货：在闲鱼确认发货但不发送卡券内容"""
        url = f"{self.base_url}/internal/orders/confirm-no-logistics"
        try:
            return await self.http_client.post(url, json={
                "account_id": account_id,
                "order_no": order_no,
                "item_id": item_id,
                "buyer_id": buyer_id,
                "is_bargain": is_bargain,
            })
        except Exception as e:
            logger.error(f"无物流发货失败: {order_no}, 错误: {e}")
            return {"success": False, "message": f"无物流发货失败: {str(e)}"}

    async def cancel_order(self, account_id: str, order_no: str) -> dict:
        """卖家关闭（取消）一笔闲鱼订单"""
        try:
            return await self.http_client.post(
                f"{self.base_url}/internal/orders/cancel",
                json={"account_id": account_id, "order_no": order_no},
            )
        except Exception as e:
            logger.error(f"取消订单失败: {order_no}, 错误: {e}")
            return {"success": False, "message": f"取消订单失败: {str(e)}"}


    async def solve_captcha(self, account_id: str, url: str, browser_timeout: int = 40,
                            call_type: str = "remote", call_user: str | None = None,
                            cookies: str = "", device_id: str = "",
                            extended_queue_timeout: bool = False,
                            precreated_log_id: int | None = None,
                            account_row_id: int | None = None,
                            token_user_id: str = "",
                            persist_token_cache: bool = False,
                            token_cache_write_mode: str = "renewal",
                            require_personal_token_config: bool = False) -> dict:
        """调用 websocket 服务独立过滑块（模式B：仅凭 punish 链接求解）。

        注意：过滑块（含重试/看门狗）耗时可能达数十秒，远超共享 http_client 的 30s 超时，
        故此处使用独立的 aiohttp 会话并放宽超时，避免 backend 端提前超时。

        Args:
            account_id: 原始账号标识，重取 Token 时关联所属用户配置；浏览器目录由服务端清洗
            url: punish 验证链接
            browser_timeout: 单次浏览器超时（秒）
            call_type: 调用类型（local/remote），用于风控日志
            call_user: 调用用户名（远程调用按秘钥查到），用于风控日志
            cookies: 可选账号 Cookie（调用方开启"传递Cookie"开关时传入），链接过期时凭此重取新链接
            device_id: 可选设备 ID，配合 cookies 重新请求 token 接口使用
            extended_queue_timeout: 是否为真人鼠标远程接口预留串行排队时间；默认关闭，
                避免改变 login、聊天等现有调用的失败等待时间
            precreated_log_id: backend-web 在 Redis 准入锁内预先创建的风控日志 ID
            account_row_id: 可选账号数据库行 ID，供 WebSocket 端成功后写回 Cookie
            token_user_id: 可选 Token 缓存用户 ID
            persist_token_cache: 是否由 WebSocket 端在成功后写入 Token 缓存
            token_cache_write_mode: Token 缓存写入模式，renewal 或 upsert
            require_personal_token_config: 是否要求 WebSocket 沿用个人 Token 配置来源

        Returns:
            websocket 返回的响应字典（success / data.engine / data.cookies）
        """
        endpoint = f"{self.base_url}/internal/captcha/solve"
        if not is_internal_api_url(endpoint, (self.base_url,)):
            logger.error(f"过滑块服务地址不合法: {endpoint}")
            return {
                "success": False,
                "message": "过滑块服务地址不合法",
                "_request_not_sent": True,
            }
        request_not_sent_errors = (aiohttp.ClientConnectorError, aiohttp.InvalidURL)
        connection_timeout_error = getattr(aiohttp, "ConnectionTimeoutError", None)
        if connection_timeout_error is not None:
            request_not_sent_errors += (connection_timeout_error,)
        total_timeout = (
            get_remote_solve_timeout(browser_timeout)
            if extended_queue_timeout
            else max(90, int(browser_timeout) + 60)
        )
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=total_timeout, connect=10)
            ) as session:
                payload = {
                    "account_id": account_id,
                    "url": url,
                    "browser_timeout": int(browser_timeout),
                    "call_type": call_type,
                    "call_user": call_user,
                    "cookies": cookies or "",
                    "device_id": device_id or "",
                    "risk_log_id": precreated_log_id,
                }
                if account_row_id is not None:
                    payload["account_row_id"] = int(account_row_id)
                if require_personal_token_config:
                    payload["require_personal_token_config"] = True
                if persist_token_cache:
                    payload["persist_token_cache"] = True
                    payload["token_user_id"] = token_user_id or ""
                    payload["token_cache_write_mode"] = token_cache_write_mode or "renewal"
                async with session.post(
                    endpoint,
                    json=payload,
                    headers=build_internal_auth_headers(settings.internal_api_token),
                ) as resp:
                    return await resp.json(content_type=None)
        except request_not_sent_errors as e:
            logger.error(f"无法连接过滑块服务: account_id={account_id}, 错误: {e}")
            return {
                "success": False,
                "message": f"无法连接过滑块服务: {str(e)}",
                "_request_not_sent": True,
            }
        except asyncio.TimeoutError:
            logger.error(
                f"过滑块服务等待超时: account_id={account_id}, "
                f"总超时={total_timeout:.0f}秒"
            )
            return {
                "success": False,
                "message": f"过滑块服务等待超时（{total_timeout:.0f}秒）",
                "_request_status_unknown": True,
            }
        except Exception as e:
            logger.error(f"过滑块失败: account_id={account_id}, 错误: {e}")
            return {
                "success": False,
                "message": f"过滑块失败: {str(e)}",
                "_request_status_unknown": True,
            }


# 全局客户端实例
websocket_client = WebSocketServiceClient()
