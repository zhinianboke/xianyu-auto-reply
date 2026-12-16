"""
WebSocket服务内部API路由

功能：
1. 提供账号任务管理接口(启动/停止/重启)
2. 提供任务状态查询接口
3. 提供消息发送接口
"""
from __future__ import annotations

import asyncio
from functools import partial

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from common.db.session import async_session_maker
from common.services.card_access import CardAccessError
from common.services.card_api import CardApiConfigurationError, CardApiError, parse_card_api_config
from common.services.agent_delivery_settlement import settle_consumed_delivery
from common.services.card_consumption_errors import CardConsumptionConfigurationError
from common.services.order_service import OrderService
from app.services.xianyu.internal_card_delivery import (
    consume_authorized_dock_data,
    delivery_failure_response,
    delivery_card_mode,
    load_authorized_delivery_card,
    record_no_logistics_confirmation,
    recorded_delivery_response,
)
from app.services.xianyu.order_dock_delivery import (
    DeliveryCardBinding,
    DockDeliveryBlocked,
    get_order_dock_delivery_error,
    require_order_dock_delivery,
)

from common.services.account_cookie_service import merge_account_cookie_fields
from common.services.captcha.concurrency import run_browser_task
from common.services.captcha.token_account_context import resolve_external_captcha_token_account_id
from common.services.captcha.slider_mode import (
    SLIDER_MODE_REAL_MOUSE,
    refresh_slider_mode_from_database,
)
from common.services.captcha.weighted_runner import real_mouse_weighted_runner
from common.services.im_token_api import (
    extract_im_access_token,
    request_configured_im_token,
)
from common.services.risk_control_log_query_service import (
    check_account_processing_risk_control_log,
    get_account_risk_control_lock,
)
from common.services.token_renewal_cache_service import (
    delete_token_cache,
    mark_token_cache_expired,
    upsert_token_cache,
    write_renewed_token_cache,
)
from common.services.token_api_mode import TokenApiConfig, load_token_api_config
from common.utils.xianyu_utils import trans_cookies
from app.api.deps import require_internal_auth
from app.utils.captcha_engine import normalize_captcha_engine

router = APIRouter(
    prefix="/internal",
    tags=["internal"],
    dependencies=[Depends(require_internal_auth)],
)

class StartAccountRequest(BaseModel):
    """启动账号请求"""
    cookie_value: str | None = None  # 可选，不传则从数据库获取
    user_id: int | None = None


class ReloginReconnectRequest(BaseModel):
    user_id: int = Field(gt=0)
    session_id: str = Field(min_length=1, max_length=64)


class SendMessageRequest(BaseModel):
    """发送消息请求"""
    chat_id: str
    message: str
    # 接收方（买家）用户ID；缺省时发送协议里的接收人会变成 None@goofish，买家收不到
    to_user_id: str | None = None
    # 是否等待服务端发送结果（识别 CSI_FORBID 等安全拦截）。默认 False 保持既有调用方零影响。
    wait_result: bool = False
    wait_timeout: float = 10.0


class DeliverOrderRequest(BaseModel):
    """订单发货请求"""
    order_no: str
    item_id: str
    buyer_id: str
    chat_id: str
    card_id: int
    is_bargain: bool = False
    delivery_method: str = "auto"  # 发货方式：auto-自动发货，manual-手动发货，scheduled-定时补发货
    # 订单数量：>1 时接口会按数量循环获取并发送 N 张卡券（与自动发货 multi_quantity_delivery 语义对齐）。
    # 默认为 1 保持旧调用方零成本兼容；调用方应该按订单实际 quantity 字段（XYOrder.quantity）传入。
    quantity: int = 1


class AgreePickupDeliverRequest(BaseModel):
    """同意后发货-提货页发货请求（内部接口，由 backend-web 公开层校验订单后调用）"""
    order_no: str


class ConfirmNoLogisticsRequest(BaseModel):
    account_id: str
    order_no: str
    item_id: str
    buyer_id: str = ""
    is_bargain: bool = False


class CancelOrderRequest(BaseModel):
    account_id: str
    order_no: str


class CreateChatRequest(BaseModel):
    """创建单聊会话请求
    
    通过 LWP 协议 /r/SingleChatConversation/create 创建或获取会话。
    服务端按 (pairFirst, pairSecond, bizType) 幂等生成 cid，已存在则直接返回现有 cid。
    """
    buyer_id: str  # 对方用户ID（买家ID），不带 @goofish 后缀
    item_id: str   # 关联商品ID


class LogRetentionRequest(BaseModel):
    """日志保留天数刷新请求"""
    retention_days: int


class SolveCaptchaRequest(BaseModel):
    """过滑块请求；可选携带续期上下文用于成功后持久化。"""
    account_id: str = ""          # 原始账号标识，关联所属用户Token配置；浏览器目录另行清洗
    account_row_id: int | None = None # xy_accounts.id，传入后成功时精准写回 Cookie
    url: str                      # punish 验证链接（punish?x5secdata=...）
    browser_timeout: int = 40     # 单次浏览器超时（秒）
    call_type: str = "remote"     # 调用类型：local-本机 / remote-远程
    call_user: str | None = None  # 调用用户（远程调用按秘钥查到的用户名）
    cookies: str = ""             # 可选：账号 Cookie（调用方开启"传递Cookie"开关时传入）。
                                  # 传入后链接过期时可凭此 Cookie 重取新链接继续处理。
    device_id: str = ""           # 可选：设备 ID，配合 cookies 重新请求 token 接口使用
    risk_log_id: int | None = None # backend-web 准入锁内预先创建的风控日志 ID
    token_cache_id: int | None = None # xy_token_cache.id，传入后可写入续期 Token
    token_user_id: str = ""       # Token 缓存用户 ID
    persist_token_cache: bool = False # 是否由 WebSocket 端完成 Token 缓存写入
    token_cache_write_mode: str = "renewal" # renewal-条件续期 / upsert-基础缓存新增或更新
    require_personal_token_config: bool = False # 上游已选定个人配置，不允许改用系统配置


@router.post("/logs/retention")
async def refresh_log_retention(request: LogRetentionRequest):
    """实时刷新日志保留天数"""
    try:
        from common.utils.logging_utils import update_log_retention

        updated = update_log_retention(request.retention_days)
        return {
            "success": True,
            "code": 200,
            "message": "日志保留天数已刷新" if updated else "日志保留天数无需变更",
            "data": {
                "retention_days": request.retention_days,
                "updated": updated,
            },
        }
    except Exception as e:
        return {
            "success": False,
            "code": 500,
            "message": f"日志保留天数刷新失败: {str(e)}",
            "data": None,
        }


@router.post("/accounts/{account_id}/start")
async def start_account(account_id: str, request: StartAccountRequest = None):
    """
    启动账号任务
    
    Args:
        account_id: 账号ID
        request: 启动请求参数(可选)
        
    Returns:
        操作结果
    """
    try:
        from app.services.xianyu.cookie_manager import get_manager
        from loguru import logger
        
        manager = get_manager()
        
        # 如果没有传递 cookie_value，从数据库获取
        cookie_value = None
        user_id = None
        if request:
            cookie_value = request.cookie_value
            user_id = request.user_id
        
        if not cookie_value:
            # 从数据库获取 cookie
            from common.db.session import async_session_maker
            from common.models import XYAccount
            from sqlalchemy import select
            
            async with async_session_maker() as session:
                result = await session.execute(
                    select(XYAccount).where(XYAccount.account_id == account_id)
                )
                account = result.scalars().first()
                if account:
                    cookie_value = account.cookie
                    user_id = account.owner_id
        
        if not cookie_value:
            return {
                "success": False,
                "code": 400,
                "message": f"账号 {account_id} 未找到有效的Cookie",
                "data": None,
            }
        
        # 更新内存中的数据
        manager.cookies[account_id] = cookie_value
        manager.cookie_status[account_id] = True
        manager.keywords.setdefault(account_id, [])
        manager.auto_confirm_settings.setdefault(account_id, True)
        
        # 直接调用异步方法启动任务
        await manager._add_cookie_async(account_id, cookie_value, user_id)
        
        logger.info(f"账号任务启动成功: {account_id}")
        
        return {
            "success": True,
            "code": 200,
            "message": "账号任务启动成功",
            "data": {
                "account_id": account_id,
                "status": "starting",
            },
        }
    except Exception as e:
        from loguru import logger
        import traceback
        logger.error(f"启动账号任务失败: {account_id}, 错误: {e}")
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "code": 500,
            "message": f"启动账号任务失败: {str(e)}",
            "data": None,
        }


@router.post("/accounts/{account_id}/stop")
async def stop_account(account_id: str):
    """
    停止账号任务
    
    Args:
        account_id: 账号ID
        
    Returns:
        操作结果
    """
    try:
        from app.services.xianyu.cookie_manager import get_manager
        from loguru import logger
        
        manager = get_manager()
        manager.remove_cookie(account_id)
        logger.info(f"账号任务停止成功: {account_id}")
        
        return {
            "success": True,
            "code": 200,
            "message": "账号任务停止成功",
            "data": {
                "account_id": account_id,
                "status": "stopped",
            },
        }
    except Exception as e:
        return {
            "success": False,
            "code": 500,
            "message": f"停止账号任务失败: {str(e)}",
            "data": None,
        }


@router.post("/accounts/{account_id}/restart")
async def restart_account(account_id: str, request: StartAccountRequest = None):
    """
    重启账号任务
    
    Args:
        account_id: 账号ID
        request: 启动请求参数(可选，不传则从数据库获取Cookie)
        
    Returns:
        操作结果
    """
    try:
        from app.services.xianyu.cookie_manager import get_manager
        from loguru import logger

        # 请求体可选：未携带时使用空请求，统一从数据库获取Cookie
        if request is None:
            request = StartAccountRequest()

        # 实际用于启动任务的 Cookie 与所属用户：
        # 优先用请求携带的值，未携带时回退数据库（避免重启时把空 Cookie 传给任务导致"未提供cookies"）
        cookie_str = request.cookie_value
        resolved_user_id = request.user_id

        # 重启前清除Token缓存，确保重新获取Token和完整Cookie
        # 注意：xy_token_cache.user_id 存的是闲鱼的 unb（myid），不是 cookie_id(account_id)
        # 因此必须先从 Cookie 中解析出 unb 再作为 user_id 参数删除
        try:
            from common.db.session import async_session_maker
            from common.utils.cookie_refresh import get_account_by_identity
            from common.utils.xianyu_utils import trans_cookies
            from sqlalchemy import text

            # 1) 请求未携带 Cookie 时，回退数据库查询（同时取账号归属用户）
            if not cookie_str:
                try:
                    account = await get_account_by_identity(
                        account_id,
                        owner_id=request.user_id,
                    )
                    if account:
                        cookie_str = account.cookie
                        if resolved_user_id is None:
                            resolved_user_id = account.owner_id
                except Exception as query_e:
                    logger.warning(f"查询账号Cookie失败: {query_e}")

            # 2) 解析 unb
            unb = ""
            if cookie_str:
                try:
                    cookies_dict = trans_cookies(cookie_str) or {}
                    unb = cookies_dict.get("unb", "") or ""
                except Exception as parse_e:
                    logger.warning(f"解析Cookie获取unb失败: {parse_e}")
                    unb = ""

            # 3) 用正确的 unb 作为唯一 user_id 删除 Token 缓存
            if unb:
                invalidation = await delete_token_cache(
                    token_user_id=unb,
                )
                logger.info(
                    f"账号重启前{invalidation.message}: "
                    f"account_id={account_id}, user_id={unb}"
                )
            else:
                logger.warning(f"未能解析出unb，跳过Token缓存清除: account_id={account_id}")
        except Exception as cache_e:
            logger.warning(f"清除Token缓存失败(不影响重启): {cache_e}")
        
        manager = get_manager()
        # 先停止
        manager.remove_cookie(account_id)
        # 再启动（使用解析后的 Cookie 与归属用户，避免空 Cookie 启动失败）
        manager.add_cookie(
            cookie_id=account_id,
            cookie_value=cookie_str,
            user_id=resolved_user_id
        )
        logger.info(f"账号任务重启成功: {account_id}")
        
        return {
            "success": True,
            "code": 200,
            "message": "账号任务重启成功",
            "data": {
                "account_id": account_id,
                "status": "restarting",
            },
        }
    except Exception as e:
        return {
            "success": False,
            "code": 500,
            "message": f"重启账号任务失败: {str(e)}",
            "data": None,
        }


@router.post("/accounts/{account_id}/relogin-reconnect")
async def reconnect_account_after_relogin(account_id: str, request: ReloginReconnectRequest):
    """用已保存的新 Cookie 启动此重登会话的连接任务。"""
    from app.services.xianyu.cookie_manager import get_manager
    from loguru import logger

    try:
        if not await get_manager().reconnect_after_relogin(account_id, request.user_id, request.session_id):
            return {"success": False, "code": 409, "message": "账号或重登任务已失效", "data": None}
        return {
            "success": True,
            "code": 200,
            "message": "已启动重登连接任务",
            "data": {"account_id": account_id, "status": "restarting", "relogin_session_id": request.session_id},
        }
    except Exception as exc:
        logger.error("【{}】启动重登连接任务失败: {}", account_id, type(exc).__name__)
        return {"success": False, "code": 500, "message": "启动重登连接任务失败", "data": None}


@router.post("/captcha/solve")
async def solve_captcha(request: SolveCaptchaRequest):
    """凭 punish 链接求解滑块，并按可选上下文持久化结果。

    默认模式不依赖账号是否运行，也不写账号或 Token 缓存；携带账号行 ID
    与 Token 缓存上下文时，成功后会写回 Cookie 并更新对应缓存。
    成功返回解出的 Cookie，失败直接返回 success=false（供外部系统使用）。
    远程调用会记录风控日志（call_type=remote，call_user=调用用户）。
    """
    import re
    import time as _time
    from loguru import logger

    url = (request.url or "").strip()
    if not url:
        return {"success": False, "code": 400, "message": "punish 链接不能为空", "data": None}

    # 原始标识用于数据库和Token配置；仅浏览器目录使用清洗后的标识，防止路径注入。
    raw_id = (request.account_id or "external").strip()
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", raw_id)[:64] or "external"
    timeout = max(20, min(int(request.browser_timeout or 40), 120))
    call_type = (request.call_type or "remote").strip() or "remote"
    call_user = (request.call_user or "").strip() or None
    existing_cookies_str = (request.cookies or "").strip()
    device_id = (request.device_id or "").strip()
    refetched_token_result: dict[str, object] = {}

    # 记录风控日志（处理中）
    log_id = request.risk_log_id if request.risk_log_id and request.risk_log_id > 0 else None
    start_ts = _time.time()

    def _create_processing_log() -> int | None:
        try:
            from common.db.compat import db_manager
            return db_manager.add_risk_control_log(
                # safe_id 仅用于日志展示和浏览器目录隔离；数据库查询必须使用
                # 原始账号标识，否则特殊字符账号会出现“写入与查询不一致”。
                cookie_id=raw_id,
                event_type="slider_captcha",
                event_description=f"触发场景: 远程过滑块接口, URL: {url}",
                processing_status="processing",
                call_type=call_type,
                call_user=call_user,
            )
        except Exception as log_e:
            logger.error(f"【过滑块接口】记录风控日志失败: {log_e}")
            return None

    if request.persist_token_cache and not log_id:
        async with get_account_risk_control_lock(raw_id):
            processing_check = await check_account_processing_risk_control_log(raw_id)
            if processing_check.has_processing:
                logger.warning(
                    f"【过滑块接口】account_id={safe_id} {processing_check.message}，"
                    "本次不重复处理"
                )
                return {
                    "success": False,
                    "code": 200,
                    "message": f"{processing_check.message}，本次不重复处理",
                    "data": {
                        "processing_conflict": True,
                        "processing_check_success": processing_check.success,
                    },
                }
            log_id = _create_processing_log()
        if not log_id:
            return {
                "success": False,
                "code": 200,
                "message": "创建风控处理日志失败，本次未启动滑块任务",
                "data": None,
            }
    if not log_id:
        log_id = _create_processing_log()

    def _update_log(
        status: str,
        result: str,
        engine: str | None = None,
        error: str | None = None,
    ) -> None:
        if not log_id:
            return
        try:
            from common.db.compat import db_manager as _dm
            kwargs = {"processing_status": status, "processing_result": result}
            if engine is not None:
                normalized_engine, error = normalize_captcha_engine(engine, error)
                kwargs["captcha_engine"] = normalized_engine
            if error is not None:
                kwargs["error_message"] = error
            _dm.update_risk_control_log(log_id=log_id, **kwargs)
        except Exception as ue:
            logger.error(f"【过滑块接口】更新风控日志失败: {ue}")

    def _merged_cookie_string(cookie_updates: dict[str, object] | None) -> str:
        try:
            merged = trans_cookies(existing_cookies_str)
        except Exception:
            merged = {}
        for name, value in (cookie_updates or {}).items():
            clean_name = str(name).strip()
            if clean_name:
                merged[clean_name] = "" if value is None else str(value)
        return "; ".join(f"{name}={value}" for name, value in merged.items())

    async def _persist_cookie_updates(
        cookie_updates: dict[str, object] | None,
        source: str,
    ) -> tuple[str, bool, str]:
        if not cookie_updates:
            return existing_cookies_str, True, "未返回新Cookie，无需写回"
        merged_cookies_str = _merged_cookie_string(cookie_updates)
        if not request.account_row_id or request.account_row_id <= 0:
            return merged_cookies_str, False, "未携带账号行ID，未写回Cookie"
        try:
            saved_cookies_str = await merge_account_cookie_fields(
                int(request.account_row_id),
                raw_id,
                cookie_updates,
            )
        except Exception as persist_error:
            message = (
                f"{source}返回Cookie合并写回异常："
                f"{type(persist_error).__name__}: {persist_error}"
            )
            logger.error(f"【过滑块接口】account_id={safe_id} {message}")
            return merged_cookies_str, False, message
        if saved_cookies_str:
            msg = f"{source}返回Cookie已写回数据库"
            logger.info(f"【过滑块接口】account_id={safe_id} {msg}")
            return saved_cookies_str, True, msg
        msg = f"{source}返回Cookie合并写回失败"
        logger.error(f"【过滑块接口】account_id={safe_id} {msg}")
        return merged_cookies_str, False, msg

    async def _persist_token_cache(
        token: object,
        merged_cookies_str: str,
        cookie_saved: bool,
    ) -> dict:
        nonlocal device_id
        if not request.persist_token_cache:
            return {}
        if not cookie_saved:
            return {"token_cache_saved": False, "token_cache_message": "Cookie未写回，跳过Token缓存写入"}
        token_user_id = (request.token_user_id or "").strip()
        write_mode = (request.token_cache_write_mode or "renewal").strip().lower()
        if not (token_user_id and device_id):
            return {"token_cache_saved": False, "token_cache_message": "缺少Token缓存写入上下文"}
        if write_mode == "renewal" and not request.token_cache_id:
            return {"token_cache_saved": False, "token_cache_message": "缺少续期Token缓存行ID"}
        if write_mode not in {"renewal", "upsert"}:
            return {
                "token_cache_saved": False,
                "token_cache_message": f"不支持的Token缓存写入模式：{write_mode}",
            }

        new_token = str(token or "").strip()
        token_response_cookies: dict[str, object] = {}
        token_response_cookie_saved = True

        def _token_cache_failure(message: str) -> dict:
            data = {
                "token_cache_saved": False,
                "token_cache_message": message,
                "token_response_cookie_saved": token_response_cookie_saved,
            }
            if token_response_cookies:
                data["token_response_cookies"] = dict(token_response_cookies)
            return data

        if not new_token:
            try:
                token_request_cookies = merged_cookies_str
                last_token_response: object = None
                config = token_config if token_config is not None else await load_token_api_config(
                    raw_id, require_personal=request.require_personal_token_config
                )
                for token_attempt in range(2):
                    token_result = await request_configured_im_token(
                        token_request_cookies,
                        device_id,
                        config=config,
                        log_tag=raw_id,
                    )
                    if token_result.device_id:
                        device_id = token_result.device_id
                    last_token_response = token_result.response_json
                    if token_result.response_cookies:
                        response_cookies = dict(token_result.response_cookies)
                        token_response_cookies.update(response_cookies)
                        (
                            token_request_cookies,
                            response_cookie_saved,
                            response_cookie_message,
                        ) = await _persist_cookie_updates(
                            response_cookies,
                            "滑块后Token接口",
                        )
                        if not response_cookie_saved:
                            token_response_cookie_saved = False
                            return _token_cache_failure(response_cookie_message)

                    new_token = extract_im_access_token(token_result.response_json) or ""
                    if new_token:
                        break
                    if token_attempt == 0 and token_result.response_cookies:
                        logger.info(
                            f"【过滑块接口】account_id={safe_id} Token接口下发新Cookie，"
                            "合并后重试一次"
                        )
                        continue

                    response_detail = str(
                        token_result.response_json.get("ret")
                        if isinstance(token_result.response_json, dict)
                        else last_token_response
                    )[:300]
                    return _token_cache_failure(
                        token_result.remote_failure_message or (
                            "滑块后重试Token接口仍未返回accessToken"
                            f"：{response_detail or '未返回错误说明'}"
                        )
                    )
                if not new_token:
                    return _token_cache_failure(
                        "滑块后重试Token接口仍未返回accessToken"
                    )
            except Exception as exc:
                return _token_cache_failure(
                    f"滑块后重试Token接口异常：{type(exc).__name__}: {exc}"
                )

        if write_mode == "upsert":
            cache_write = await upsert_token_cache(
                token_user_id=token_user_id,
                device_id=device_id,
                token=new_token,
            )
            data = {
                "token_cache_saved": cache_write.success,
                "token_cache_message": cache_write.message,
                "token_response_cookie_saved": token_response_cookie_saved,
            }
            if cache_write.expire_at:
                data["expire_at"] = cache_write.expire_at.isoformat()
            if token_response_cookies:
                data["token_response_cookies"] = token_response_cookies
            return data

        cache_write = await write_renewed_token_cache(
            cache_id=int(request.token_cache_id),
            token_user_id=token_user_id,
            device_id=device_id,
            token=new_token,
        )
        data = {
            "token_cache_saved": cache_write.success,
            "token_cache_message": cache_write.message,
            "token_response_cookie_saved": token_response_cookie_saved,
        }
        if cache_write.renew_expire_at:
            data["renew_expire_at"] = cache_write.renew_expire_at.isoformat()
        if token_response_cookies:
            data["token_response_cookies"] = token_response_cookies
        return data

    def _log_token_cache_result(result_data: dict) -> None:
        """记录异步持久化结果，调用方超时后仍可定位具体原因。"""
        if not request.persist_token_cache:
            return
        message = str(result_data.get("token_cache_message") or "Token缓存写入结果未知")
        if result_data.get("token_cache_saved"):
            logger.info(f"【过滑块接口】account_id={safe_id} {message}")
        else:
            logger.error(f"【过滑块接口】account_id={safe_id} {message}")

    token_config: TokenApiConfig | None = None
    try:
        from app.services.captcha.slider_stealth import run_slider_verification_with_fallback

        # 若调用方传入了账号 Cookie（开启了"传递Cookie"开关）：
        #   - 把 Cookie 作为 existing_cookies_str 提供给兜底引擎注入；
        #   - 构造 url_provider，遇到"抱歉，页面访问出现了问题"（链接过期）时凭 Cookie 重取新链接，
        #     与本机处理滑块的逻辑保持一致。
        # 未传 Cookie 时保持原模式B：链接过期或失败直接判失败（cookies="" / url_provider=None）。
        url_provider = None
        if existing_cookies_str:
            from common.services.captcha.token_refetch import request_fresh_captcha_url
            from app.services.captcha.slider_stealth import CAPTCHA_NOT_REQUIRED
            from common.utils.xianyu_utils import trans_cookies

            # 外部标识不要求预先登记；实际账号仍交给公共客户端按所属用户选配置。
            token_account_id = raw_id
            if not request.persist_token_cache and not request.account_row_id:
                token_account_id = await resolve_external_captcha_token_account_id(raw_id, call_user)
            token_config = await load_token_api_config(
                token_account_id, require_personal=request.require_personal_token_config
            )
            try:
                _cookies_dict = trans_cookies(existing_cookies_str)
            except Exception:
                _cookies_dict = {}
            refetch_cookies_state = [existing_cookies_str]

            def _remote_url_provider():
                """凭传入的 Cookie 重新请求 token 接口，拿到新鲜验证链接（远程端链接过期兜底）。"""
                res = request_fresh_captcha_url(
                    token_account_id,
                    _cookies_dict,
                    refetch_cookies_state[0],
                    device_id,
                    config=token_config,
                )
                accumulated_cookies = dict(
                    refetched_token_result.get("new_cookies") or {}
                )
                refetched_token_result.clear()
                refetched_token_result.update(res)
                response_cookies = res.get("new_cookies")
                if isinstance(response_cookies, dict) and response_cookies:
                    accumulated_cookies.update(response_cookies)
                    _cookies_dict.update(response_cookies)
                    refetch_cookies_state[0] = "; ".join(
                        f"{name}={value}" for name, value in _cookies_dict.items()
                    )
                refetched_token_result["new_cookies"] = accumulated_cookies
                if res.get("token_ok"):
                    # 风控已解除、无需滑块：返回哨兵，让上层提前结束滑块流程
                    return CAPTCHA_NOT_REQUIRED
                return res.get("fresh_url")

            url_provider = _remote_url_provider
            logger.info(f"【过滑块接口】account_id={safe_id} 已携带 Cookie，启用链接过期自动重取")

        # 被调用接口不信任请求体中的 call_type，所有请求固定进入远程桶，避免伪装成本地权重。
        # 远程内部默认无 Cookie 优先；任一队首等待满70秒后按最早入队优先。
        weight_class = "remote_cookie" if existing_cookies_str else "remote"
        slider_args = (
            safe_id, url, True, False, timeout, existing_cookies_str, url_provider,
        )
        selected_slider_mode = await refresh_slider_mode_from_database()
        if selected_slider_mode == SLIDER_MODE_REAL_MOUSE:
            # 被调用方请求在线程池之前参与本地/远程实时加权排队。
            success, cookies, engine = await real_mouse_weighted_runner.submit(
                weight_class,
                run_slider_verification_with_fallback,
                *slider_args,
                weight_class=weight_class,
                slider_mode=selected_slider_mode,
            )
        else:
            success, cookies, engine = await run_browser_task(
                run_slider_verification_with_fallback,
                *slider_args,
                weight_class=weight_class,
                slider_mode=selected_slider_mode,
            )
    except asyncio.CancelledError:
        cancelled_cookies = refetched_token_result.get("new_cookies")
        if isinstance(cancelled_cookies, dict) and cancelled_cookies:
            await _persist_cookie_updates(cancelled_cookies, "重取Token")
        logger.warning(f"【过滑块接口】account_id={safe_id} 执行任务被取消")
        raise
    except Exception as e:
        logger.error(f"【过滑块接口】account_id={safe_id} 执行异常: {e}")
        exception_cookie_data: dict[str, object] = {}
        exception_cookies = refetched_token_result.get("new_cookies")
        if isinstance(exception_cookies, dict) and exception_cookies:
            _, exception_cookie_saved, exception_cookie_message = (
                await _persist_cookie_updates(exception_cookies, "重取Token")
            )
            exception_cookie_data = {
                "cookies": exception_cookies,
                "cookie_saved": exception_cookie_saved,
                "cookie_message": exception_cookie_message,
            }
        _update_log(
            "error",
            f"过滑块执行异常，耗时: {_time.time() - start_ts:.2f}秒",
            error=str(e),
        )
        return {
            "success": False,
            "code": 500,
            "message": f"过滑块执行异常: {str(e)}",
            "data": exception_cookie_data or None,
            "_risk_log_id": log_id,
        }

    duration = _time.time() - start_ts
    refetched_cookies = refetched_token_result.get("new_cookies")
    if not isinstance(refetched_cookies, dict):
        refetched_cookies = {}

    if success and not cookies and refetched_token_result.get("token_ok"):
        refetched_device_id = str(refetched_token_result.get("device_id") or "").strip()
        if refetched_device_id:
            device_id = refetched_device_id
        merged_cookies_str, cookie_saved, cookie_message = await _persist_cookie_updates(
            refetched_cookies,
            "重取Token",
        )
        token_cache_data = await _persist_token_cache(
            refetched_token_result.get("new_token"),
            merged_cookies_str,
            cookie_saved,
        )
        _log_token_cache_result(token_cache_data)
        token_response_cookies = token_cache_data.pop("token_response_cookies", {})
        token_response_cookie_saved = bool(
            token_cache_data.pop("token_response_cookie_saved", True)
        )
        cookie_saved = cookie_saved and token_response_cookie_saved
        if not token_response_cookie_saved:
            cookie_message = f"{cookie_message}；滑块后Token接口Cookie合并写回失败"
        returned_cookies = {**refetched_cookies, **token_response_cookies}
        _update_log(
            "success",
            f"重取验证链接时Token已可用，无需滑块，耗时: {duration:.2f}秒",
            engine=engine,
        )
        return {
            "success": True,
            "code": 200,
            "message": "Token已可用，无需滑块",
            "data": {
                "engine": engine,
                "cookies": returned_cookies,
                "token_already_available": True,
                "url_expired": False,
                "cookie_saved": cookie_saved,
                "cookie_message": cookie_message,
                **token_cache_data,
            },
            "_risk_log_id": log_id,
        }
    if success and cookies:
        # 浏览器 Cookie 与重取链接时 Token 接口下发的 Cookie 一次性合并写回，
        # 防止 fresh_url 分支丢失新 _m_h5_tk。
        # 浏览器可能返回注入时的全量旧 Cookie，重取 Token 接口
        # 下发的是已知最新增量，同名字段必须以重取结果为准。
        combined_cookies = dict(cookies)
        combined_cookies.update(refetched_cookies)
        merged_cookies_str, cookie_saved, cookie_message = await _persist_cookie_updates(
            combined_cookies,
            "过滑块",
        )
        token_cache_data = await _persist_token_cache(
            None,
            merged_cookies_str,
            cookie_saved,
        )
        _log_token_cache_result(token_cache_data)
        token_response_cookies = token_cache_data.pop("token_response_cookies", {})
        token_response_cookie_saved = bool(
            token_cache_data.pop("token_response_cookie_saved", True)
        )
        cookie_saved = cookie_saved and token_response_cookie_saved
        if not token_response_cookie_saved:
            cookie_message = f"{cookie_message}；滑块后Token接口Cookie合并写回失败"
        returned_cookies = {**combined_cookies, **token_response_cookies}
        _update_log(
            "success",
            f"远程过滑块成功，耗时: {duration:.2f}秒",
            engine=engine,
        )
        return {
            "success": True, "code": 200, "message": "过滑块成功",
            "data": {
                "engine": engine,
                "cookies": returned_cookies,
                "url_expired": False,
                "cookie_saved": cookie_saved,
                "cookie_message": cookie_message,
                **token_cache_data,
            },
            "_risk_log_id": log_id,
        }
    # 即使滑块最终失败，重取验证链接阶段下发的 Cookie 也必须写回，避免下一轮
    # 继续使用已经过期的 _m_h5_tk。
    failure_cookie_data: dict[str, object] = {}
    if refetched_cookies:
        _, refetch_cookie_saved, refetch_cookie_message = await _persist_cookie_updates(
            refetched_cookies,
            "重取Token",
        )
        failure_cookie_data = {
            "cookies": refetched_cookies,
            "cookie_saved": refetch_cookie_saved,
            "cookie_message": refetch_cookie_message,
        }

    # 验证链接已过期：明确告知调用方刷新URL后重试（区别于普通过滑块失败）
    # 注意：url_expired 不是"通过引擎"，不写入 captcha_engine 字段（避免污染引擎枚举/前端展示），
    # 过期信息体现在 processing_result 文案与返回体 data 中即可。
    if engine == "url_expired":
        _update_log(
            "failed",
            f"远程过滑块失败(验证链接已过期)，耗时: {duration:.2f}秒",
        )
        return {
            "success": False, "code": 200, "message": "验证链接已过期，请刷新URL后重试",
            "data": {
                "engine": engine,
                "url_expired": True,
                **failure_cookie_data,
            },
            "_risk_log_id": log_id,
        }
    _update_log(
        "failed",
        f"远程过滑块失败，耗时: {duration:.2f}秒",
        engine=engine,
    )
    return {
        "success": False,
        "code": 200,
        "message": "过滑块失败",
        "data": {
            "engine": engine,
            "url_expired": False,
            **failure_cookie_data,
        },
        "_risk_log_id": log_id,
    }


@router.get("/accounts/connection-stats")
async def get_connection_stats():
    """统计真实 WebSocket 连接状态（已连接账号数量等）"""
    try:
        from app.services.xianyu.cookie_manager import get_manager

        manager = get_manager()
        stats = manager.get_connection_stats()

        return {
            "success": True,
            "code": 200,
            "message": "查询成功",
            "data": stats,
        }
    except Exception as e:
        return {
            "success": False,
            "code": 500,
            "message": f"查询连接统计失败: {str(e)}",
            "data": None,
        }


@router.get("/accounts/{account_id}/status")
async def get_account_status(account_id: str):
    """
    查询账号任务状态

    Args:
        account_id: 账号ID
        
    Returns:
        任务状态信息
    """
    try:
        from app.services.xianyu.cookie_manager import get_manager
        
        manager = get_manager()
        status = manager.get_task_status(account_id)
        
        return {
            "success": True,
            "code": 200,
            "message": "查询成功",
            "data": {
                "account_id": account_id,
                **status
            },
        }
    except Exception as e:
        return {
            "success": False,
            "code": 500,
            "message": f"查询账号状态失败: {str(e)}",
            "data": None,
        }


@router.post("/accounts/{account_id}/send-message")
async def send_message(account_id: str, request: SendMessageRequest):
    """
    发送消息
    
    Args:
        account_id: 账号ID
        request: 消息请求参数
        
    Returns:
        操作结果
    """
    try:
        from app.services.xianyu.cookie_manager import get_manager
        from loguru import logger
        
        manager = get_manager()
        
        # 获取账号实例
        instance = manager.instances.get(account_id)
        if not instance:
            return {
                "success": False,
                "code": 404,
                "message": f"账号 {account_id} 未运行或不存在",
                "data": None,
            }
        
        # 检查是否有 WebSocket 连接
        if not hasattr(instance, 'ws') or not instance.ws:
            return {
                "success": False,
                "code": 400,
                "message": f"账号 {account_id} WebSocket 未连接",
                "data": None,
            }
        
        if not request.to_user_id:
            return {
                "success": False,
                "code": 400,
                "message": "缺少接收方用户ID(to_user_id)",
                "data": None,
            }

        # 发送消息
        send_result = await instance.send_msg(
            websocket=instance.ws,
            chat_id=request.chat_id,
            send_user_id=request.to_user_id,
            content=request.message,
        )

        # WebSocket 发送层失败：直接判失败
        if not isinstance(send_result, dict) or not send_result.get("success"):
            err = send_result.get("error_message") if isinstance(send_result, dict) else None
            return {
                "success": False,
                "code": 500,
                "message": f"消息发送失败: {err or '未知错误'}",
                "data": {"send_status": "failed", "send_fail_reason": err},
            }

        # 可选：等待服务端响应，识别是否被安全拦截（CSI_FORBID 等）
        send_status = "unknown"
        send_fail_reason = None
        if request.wait_result:
            try:
                reason = await instance.wait_send_reject_reason(
                    send_result.get("send_future"),
                    send_result.get("mid"),
                    request.wait_timeout,
                )
                if reason:
                    send_status = "failed"
                    send_fail_reason = reason
                else:
                    send_status = "success"
            except Exception as wait_e:  # noqa: BLE001
                logger.warning(f"【{account_id}】等待发送结果异常: {wait_e}")

        logger.info(f"【{account_id}】消息发送成功: chat_id={request.chat_id}, send_status={send_status}")

        return {
            "success": True,
            "code": 200,
            "message": "消息发送成功",
            "data": {
                "account_id": account_id,
                "chat_id": request.chat_id,
                "message": request.message,
                "send_status": send_status,
                "send_fail_reason": send_fail_reason,
            },
        }
    except Exception as e:
        return {
            "success": False,
            "code": 500,
            "message": f"发送消息失败: {str(e)}",
            "data": None,
        }


@router.post("/orders/confirm-no-logistics")
async def confirm_no_logistics(request: ConfirmNoLogisticsRequest):
    """无物流发货：在闲鱼确认发货但不发送任何卡券内容"""
    from app.services.xianyu.cookie_manager import get_manager
    from common.db.compat import db_manager

    xianyu_live = get_manager().instances.get(request.account_id)
    if not xianyu_live:
        return {"success": False, "code": 404, "message": "账号未连接", "data": None}

    order = db_manager.get_order_by_id(request.order_no, account_id=request.account_id)
    if (not order or order.get('owner_id') != xianyu_live.user_id
            or order.get('item_id') != request.item_id or order.get('buyer_id') != request.buyer_id):
        return {"success": False, "code": 40003, "message": "订单与卖家账号、商品或买家不一致，无法发货", "data": None}

    if xianyu_live.is_only_send_card_enabled():
        return {
            "success": False,
            "code": 409,
            "message": "账号已开启只发卡券不确认发货，不能执行无物流确认发货",
            "data": None,
        }

    # 同意后发货同样不确认发货（只推送提货信息），禁止无物流确认发货
    if xianyu_live.is_agree_deliver_enabled():
        return {
            "success": False,
            "code": 409,
            "message": "账号已开启同意后发货不确认发货，不能执行无物流确认发货",
            "data": None,
        }

    # 无物流发货同样属于实际发货入口，金额为0时先刷新订单详情，避免绕过金额保护。
    amount_ok = await xianyu_live.auto_delivery_handler._ensure_order_amount_before_delivery(
        order_id=request.order_no,
        item_id=request.item_id,
        buyer_id=request.buyer_id,
    )
    if not amount_ok:
        return {
            "success": False,
            "code": 400,
            "message": "订单金额为0，发货前刷新订单详情失败，请稍后重试",
            "data": None,
        }

    if order.get('is_bargain'):
        result = await xianyu_live.auto_delivery_handler.auto_freeshipping(
            request.order_no, request.item_id, request.buyer_id
        )
    else:
        result = await xianyu_live.auto_delivery_handler.auto_confirm(
            request.order_no, request.item_id
        )

    if not result or not result.get("success"):
        message = (result or {}).get("error") or (result or {}).get("message") or "无物流发货失败"
        if (result or {}).get('dock_binding_blocked'):
            await xianyu_live.auto_delivery_handler._update_delivery_fail_reason(request.order_no, message)
        return {"success": False, "code": 400, "message": message, "data": result}

    async with async_session_maker() as session:
        saved = await record_no_logistics_confirmation(session, request.order_no, request.account_id, xianyu_live.user_id)
    if not saved:
        return {"success": False, "code": 500, "message": "平台已确认发货，但订单状态保存失败，请刷新核实", "data": result}

    return {"success": True, "code": 200, "message": "无物流发货成功", "data": result}


@router.post("/orders/cancel")
async def cancel_order(request: CancelOrderRequest):
    """卖家关闭（取消）订单"""
    from app.services.xianyu.cookie_manager import get_manager
    from common.db.session import async_session_maker
    from common.models import XYOrder
    from sqlalchemy import update

    xianyu_live = get_manager().instances.get(request.account_id)
    if not xianyu_live:
        return {"success": False, "code": 404, "message": "账号未连接", "data": None}

    closed = await xianyu_live.auto_delivery_handler.close_order_by_seller(request.order_no)
    if not closed:
        return {"success": False, "code": 400, "message": "取消订单失败，请检查闲鱼订单状态", "data": None}

    async with async_session_maker() as session:
        await session.execute(
            update(XYOrder).where(XYOrder.order_no == request.order_no).values(status="cancelled")
        )
        await session.commit()
    return {"success": True, "code": 200, "message": "订单已取消", "data": {"order_no": request.order_no}}


async def _record_delivery_log(
    cookie_id: str,
    order_no: str,
    chat_id: str,
    item_id: str | None,
    delivery_method: str,
    send_status: str,
    send_fail_reason: str | None = None,
    delivery_content: str = "",
    business_fail_reason: str | None = None,
) -> None:
    """记录定时/手动发货的消息日志（reply_strategy=auto_delivery）

    与实时自动发货日志格式保持一致，让前端"发送状态"列能统一展示。

    Args:
        cookie_id: 账号ID
        order_no: 订单号
        chat_id: 会话ID
        item_id: 商品ID
        delivery_method: 发货方式（manual/scheduled）
        send_status: 发送状态（success/failed）
        business_fail_reason: 配置中断或代理结算失败，与真实消息发送状态分开记录。
        send_fail_reason: 失败原因（成功时传None）
        delivery_content: 发货内容（用于日志展示）
    """
    try:
        from app.services.xianyu.auto_reply_log_service import AutoReplyLogService
        from common.utils.time_utils import get_beijing_now_naive

        # 发货方式中文标签（与前端筛选口径一致）
        method_label = {"manual": "手动", "scheduled": "定时", "auto": "自动"}.get(
            delivery_method, delivery_method
        )
        log_payload = {
            "sender_user_id": "system",
            "sender_user_name": "系统发货",
            "source_message": f"[{method_label}发货] 订单: {order_no}",
            "chat_id": chat_id,
            "item_id": item_id,
            "order_no": order_no,
            "msg_time": get_beijing_now_naive(),
            "process_status": "success" if send_status == "success" and not business_fail_reason else "failed",
            "decision_reason": "auto_delivery",
            "reply_strategy": "auto_delivery",
            "reply_mode": "text",
            "reply_text": delivery_content[:200] if delivery_content else "",
            "error_message": business_fail_reason or send_fail_reason,
            "send_status": send_status,
            "send_fail_reason": send_fail_reason,
            "context_snapshot": {
                "delivery_method": delivery_method,
                "order_id": order_no,
            },
        }

        log_service = AutoReplyLogService(cookie_id)
        await log_service.record_message(log_payload)
    except Exception as e:
        from loguru import logger
        logger.error(f"【内部API】写入{delivery_method}发货消息日志失败: {e}")


@router.post("/orders/deliver")
async def deliver_order(request: DeliverOrderRequest):
    """订单发货入口；先用账号实例的本地订单锁串行，再进入完整发货流程。"""
    from app.services.xianyu.cookie_manager import get_manager
    from common.db.compat import db_manager

    order_info = db_manager.get_order_by_id(request.order_no)
    account_id = order_info.get('account_id') if order_info else None
    xianyu_live = get_manager().instances.get(account_id) if account_id else None
    if not xianyu_live:
        return await _deliver_order_impl(request)

    local_order_lock = xianyu_live._order_locks[request.order_no]
    try:
        await asyncio.wait_for(local_order_lock.acquire(), timeout=5)
    except asyncio.TimeoutError:
        return {
            "success": False,
            "code": 409,
            "message": "订单正在被其他进程处理，请稍后再试",
            "data": None,
        }

    try:
        return await _deliver_order_impl(request)
    finally:
        if local_order_lock.locked():
            local_order_lock.release()


def _agree_pickup_shipping_ok(result: dict | None) -> bool:
    """确认发货/免拼发货结果是否可继续发卡券（成功或平台已发货均视为通过）

    判定逻辑统一收敛到 common.services.delivery_utils.is_shipping_result_ok，
    本函数仅作为同意后发货流程内的语义化别名保留。
    """
    from common.services.delivery_utils import is_shipping_result_ok

    return is_shipping_result_ok(result)


@router.post("/orders/agree-pickup-deliver")
async def agree_pickup_deliver(request: AgreePickupDeliverRequest):
    """同意后发货：买家在公开提货页点击「同意」后触发的真实发货。

    流程：免拼(小刀)→确认发货（均 force=True 绕过「只发卡券/同意后发货」守卫）
    → 取唯一自有卡券内容 → 落库并返回卡券内容供页面展示。
    对接卡券因结算财务风险暂不支持（返回失败提示联系卖家）。
    跨进程并发由 backend-web 的 Redis 锁保证，这里再用账号实例本地订单锁串行。
    """
    from app.services.xianyu.cookie_manager import get_manager
    from common.db.compat import db_manager

    order_info = db_manager.get_order_by_id(request.order_no)
    if not order_info:
        return {"success": False, "code": 404, "message": "订单不存在", "data": None}
    account_id = order_info.get('account_id')
    xianyu_live = get_manager().instances.get(account_id) if account_id else None
    if not xianyu_live:
        return {
            "success": False, "code": 200,
            "message": "卖家账号当前不在线，暂时无法发货，请稍后重试或联系卖家",
            "data": None,
        }

    local_order_lock = xianyu_live._order_locks[request.order_no]
    try:
        await asyncio.wait_for(local_order_lock.acquire(), timeout=5)
    except asyncio.TimeoutError:
        return {"success": False, "code": 409, "message": "订单正在处理中，请稍后再试", "data": None}
    try:
        return await _agree_pickup_deliver_impl(xianyu_live, request.order_no)
    finally:
        if local_order_lock.locked():
            local_order_lock.release()


async def _agree_pickup_deliver_impl(xianyu_live, order_no: str):
    """同意后发货核心流程（调用方已持有本地订单锁）"""
    from loguru import logger
    from common.db.compat import db_manager
    from common.services.agree_pickup_delivery import (
        consume_card_and_record,
        pick_unique_own_card,
        read_order_snapshot,
    )

    handler = xianyu_live.auto_delivery_handler

    snapshot = await read_order_snapshot(order_no)
    if not snapshot:
        return {"success": False, "code": 404, "message": "订单不存在", "data": None}

    # 幂等：已同意且已有发货内容，直接返回，不重复发货/耗卡
    if snapshot['agree_deliver_agreed'] and snapshot['delivery_content']:
        return {
            "success": True, "code": 200, "message": "您已同意发货，以下为发货内容",
            "data": {"order_no": order_no, "content": snapshot['delivery_content'], "already_agreed": True},
        }

    item_id = snapshot['item_id']
    if not item_id:
        return {"success": False, "code": 200, "message": "订单缺少商品信息，无法发货，请联系卖家", "data": None}

    # 先选卡（存在性校验）：无可用/非自有卡券则不触发确认发货，直接提示
    if xianyu_live.user_id != snapshot['owner_id'] or xianyu_live.cookie_id != snapshot['account_id']:
        return {"success": False, "code": 40003, "message": "订单与卖家账号归属不一致，无法发货", "data": None}
    cards = db_manager.get_cards_by_item_id(
        item_id, snapshot['spec_name'], snapshot['spec_value'], user_id=snapshot['owner_id']
    )
    card, card_err = pick_unique_own_card(cards)
    if card_err:
        return {"success": False, "code": 200, "message": card_err, "data": None}

    card_type = card.get('type')
    if card_type not in ('text', 'data', 'image', 'api'):
        return {"success": False, "code": 200, "message": f"不支持的卡券类型：{card_type}，请联系卖家", "data": None}
    if card_type == 'api':
        try:
            parse_card_api_config(card.get('api_config'))
        except CardApiConfigurationError as exc:
            logger.opt(exception=exc).error("同意后发货的API卡券配置无效：order_no={}", order_no)
            return delivery_failure_response(f"{exc}，请联系卖家", platform_shipping_confirmed=False)

    # 多数量：text/image 固定内容退化为 1；其余按商品「多数量发货」开关决定
    quantity = snapshot['quantity']
    if card_type in ('text', 'image'):
        quantity = 1
    elif quantity > 1:
        try:
            if not db_manager.get_item_multi_quantity_delivery_status(snapshot['account_id'], item_id):
                quantity = 1
        except Exception as e:
            logger.warning(f"【同意后发货】查询商品多数量发货开关异常，按 1 份处理: {e}")
            quantity = 1

    # 免拼(小刀) → 确认发货（force=True 绕过 只发卡券/同意后发货 守卫，真实调用平台接口）
    if snapshot['is_bargain']:
        fs = await handler.auto_freeshipping(
            order_id=order_no, item_id=item_id, buyer_id=snapshot['buyer_id'], force=True
        )
        if not _agree_pickup_shipping_ok(fs):
            reason = (fs or {}).get('error') or (fs or {}).get('message') or '未知错误'
            logger.warning(f"【同意后发货】订单 {order_no} 免拼发货失败: {reason}")
            return {"success": False, "code": 200, "message": f"免拼发货失败，请稍后重试或联系卖家：{reason}", "data": None}

    cf = await handler.auto_confirm(order_id=order_no, item_id=item_id, force=True)
    if not _agree_pickup_shipping_ok(cf):
        reason = (cf or {}).get('error') or (cf or {}).get('message') or '未知错误'
        logger.warning(f"【同意后发货】订单 {order_no} 确认发货失败: {reason}")
        return {"success": False, "code": 200, "message": f"确认发货失败，请稍后重试或联系卖家：{reason}", "data": None}

    # 取卡内容 + 落库（同一事务：确认成功后再消费卡券，落库失败则整体回滚）
    context = {
        'order_no': order_no,
        'buyer_id': snapshot['buyer_id'] or '',
        'buyer_name': snapshot['buyer_fish_nick'] or '',
    }
    ok, msg, content = await consume_card_and_record(order_no, card.get('id'), quantity, context)
    if not ok:
        logger.warning(f"【同意后发货】订单 {order_no} 取卡/落库失败: {msg}")
        return {"success": False, "code": 200, "message": msg, "data": None}

    logger.info(f"【同意后发货】订单 {order_no} 买家已同意，发货完成，卡券内容已生成")
    return {"success": True, "code": 200, "message": msg, "data": {"order_no": order_no, "content": content}}


async def _deliver_order_impl(request: DeliverOrderRequest):
    """
    订单发货接口
    
    处理订单发货逻辑：
    1. 获取 XianyuLive 实例
    2. 调用确认发货接口（auto_confirm）
    3. 如果是小刀订单，调用免拼接口（auto_freeshipping）
    4. 根据卡券类型获取发货内容（text/data/image/api）
    5. 发送消息给买家
    6. 更新卡券发货次数
    7. 返回发货结果
    
    Args:
        request: 发货请求参数
        
    Returns:
        操作结果
    """
    try:
        from app.services.xianyu.cookie_manager import get_manager
        from loguru import logger
        from common.db.compat import db_manager
        from app.services.xianyu.auto_delivery_handler import SEND_BEFORE_CONFIRM_WAIT_TIMEOUT

        logger.info(f"【内部API】收到订单发货请求: order_no={request.order_no}, 发货方式={request.delivery_method}")
        
        # 根据订单号获取账号ID
        order_info = db_manager.get_order_by_id(request.order_no)
        
        if not order_info:
            raise HTTPException(
                status_code=404,
                detail=f"订单不存在: {request.order_no}"
            )
        
        account_id = order_info.get('account_id')
        if not account_id:
            raise HTTPException(
                status_code=400,
                detail="订单缺少账号信息"
            )

        # 中断订单保留前次真实结果，不把防重标记误认为只发卡券完成或隐藏少发告警。
        recorded_result = recorded_delivery_response(order_info)
        if recorded_result is not None:
            logger.warning(f"【内部API】订单 {request.order_no} 已记录发货中断，回放告警并跳过重复处理")
            return recorded_result

        # 只发卡券模式下平台状态会一直保持待发货，不能再依赖 status 防重复。
        # 在所有调用方共用的底层入口兜底，避免手动发货或跨服务调用重复耗卡。
        if order_info.get('card_only_delivered'):
            logger.info(f"【内部API】订单 {request.order_no} 已完成只发卡券，跳过重复处理")
            return {
                "success": True,
                "code": 200,
                "message": "该订单已发送过卡券，本次未重复发送",
                "data": {
                    "order_no": request.order_no,
                    "delivery_type": None,
                    "content": order_info.get('delivery_content') or '',
                    "delivery_method": order_info.get('delivery_method') or request.delivery_method,
                    "is_card_only": False,
                    "only_send_card": True,
                    "already_card_only_delivered": True,
                    "quantity_requested": int(request.quantity or 1),
                    "quantity_sent": 0,
                },
            }

        # 只发卡券模式会跳过平台确认接口，因此这里必须保留本地已发货幂等判断；
        # 否则平台已发货但本地未写 card_only_delivered 时，直调内部接口会再次发送卡券。
        if str(order_info.get('status') or '').lower() in {'shipped', 'completed'}:
            logger.info(f"【内部API】订单 {request.order_no} 本地已发货，跳过重复处理")
            return {
                "success": True,
                "code": 200,
                "message": "订单已发货，状态已同步",
                "data": {
                    "order_no": request.order_no,
                    "already_shipped": True,
                    "delivery_content": order_info.get('delivery_content') or '',
                    "delivery_method": order_info.get('delivery_method') or request.delivery_method,
                },
            }
        
        # 获取 CookieManager 实例
        manager = get_manager()
        xianyu_live = manager.instances.get(account_id)
        
        if not xianyu_live:
            raise HTTPException(
                status_code=404,
                detail=f"账号 {account_id} 未启动或不存在"
            )

        # 使用真实订单、账号归属及已授权的绑定选卡；在任何平台发货副作用前完成校验。
        order_owner_id = order_info.get('owner_id')
        if not order_owner_id or xianyu_live.user_id != order_owner_id:
            return {"success": False, "code": 40003, "message": "订单与卖家账号归属不一致，无法发货", "data": None}
        if request.item_id != order_info.get('item_id') or request.buyer_id != order_info.get('buyer_id'):
            return {"success": False, "code": 40003, "message": "商品或买家与订单不一致，无法发货", "data": None}
        async with async_session_maker() as session:
            try:
                card, card_source, dock_record_id = await load_authorized_delivery_card(
                    session, order_info['item_id'], order_info.get('spec_name'), order_info.get('spec_value'),
                    user_id=order_owner_id, card_id=request.card_id,
                )
            except CardAccessError as error:
                return delivery_failure_response(str(error), platform_shipping_confirmed=False)
        expected_binding = (card_source, dock_record_id)
        selected_binding = DeliveryCardBinding(request.card_id, card_source, dock_record_id)
        is_dock_delivery = card_source in ('dock_l1', 'dock_l2')
        send_options = {"before_send": partial(
            require_order_dock_delivery, request.order_no, account_id, order_owner_id, request.item_id,
            binding=selected_binding,
        )} if is_dock_delivery else {}
        is_bargain = bool(order_info.get('is_bargain'))
        expected_mode = delivery_card_mode(card)
        failure = await get_order_dock_delivery_error(
            request.order_no, account_id, order_owner_id, request.item_id, binding=selected_binding,
        )
        if failure:
            return delivery_failure_response(failure, platform_shipping_confirmed=False)

        # 检查订单金额，金额为0时仅在实际发货入口刷新一次订单详情。
        # 正常金额不会请求详情接口，避免普通状态消息带来额外API调用。
        try:
            amount_ok = await xianyu_live.auto_delivery_handler._ensure_order_amount_before_delivery(
                order_id=request.order_no,
                item_id=request.item_id,
                buyer_id=request.buyer_id,
            )
        except Exception as e:
            amount_ok = False
            logger.warning(f"【内部API】订单 {request.order_no} 发货前刷新金额异常: {e}")

        if not amount_ok:
            logger.warning(
                f"【内部API】❌ 订单 {request.order_no} 发货前金额无效，禁止发货"
            )
            return {
                "success": False,
                "code": 400,
                "message": "订单金额为0，发货前刷新订单详情失败，请稍后重试",
                "data": None
            }
        
        # 获取 WebSocket 连接
        ws = xianyu_live.ws
        if not ws:
            logger.error(f"【内部API】账号 {account_id} 的 WebSocket 未连接")
            return {
                "success": False,
                "code": 503,
                "message": "WebSocket 未连接",
                "data": None
            }
        
        # 验证商品是否属于当前账号
        if request.item_id:
            from common.models.xy_catalog_item import XYCatalogItem
            from common.models.xy_account import XYAccount
            
            async with async_session_maker() as session:
                # 先查询账号获取 account_pk
                account_stmt = select(XYAccount).where(XYAccount.account_id == account_id)
                account_result = await session.execute(account_stmt)
                account = account_result.scalars().first()
                
                if not account:
                    logger.error(f"【内部API】账号 {account_id} 不存在")
                    return {
                        "success": False,
                        "code": 404,
                        "message": f"账号 {account_id} 不存在",
                        "data": None
                    }
                
                # 查询商品是否属于该账号
                stmt = select(XYCatalogItem).where(
                    XYCatalogItem.item_id == request.item_id,
                    XYCatalogItem.account_pk == account.id
                )
                result = await session.execute(stmt)
                item = result.scalars().first()
                
                if not item:
                    logger.warning(
                        f"【内部API】商品 {request.item_id} 不属于账号 {account_id}，"
                        f"跳过发货（account_pk={account.id}）"
                    )
                    return {
                        "success": False,
                        "code": 400,
                        "message": f"商品 {request.item_id} 不属于当前账号",
                        "data": None
                    }
        
        # 禁止发货统一拦截：调用 auto_delivery_handler.pre_delivery_check_and_close
        # 完成"取设置→评价检查→命中后发消息+写 fail_reason+按开关关闭订单"全部链路。
        # 返回的 action 决定后续行为：
        #   'allow'     → 正常发货（含 confirm + 免拼 + 卡券）
        #   'block'     → 拦截：以 ApiResponse 返回给调用方
        #   'card_only' → 跳过 confirm 和免拼接口，直接进入卡券发货流程（订单已被关闭）
        pre_check = await xianyu_live.auto_delivery_handler.pre_delivery_check_and_close(
            websocket=ws,
            order_no=request.order_no,
            buyer_id=request.buyer_id,
            chat_id=request.chat_id,
            log_prefix="【内部API】",
            item_id=request.item_id,
        )
        pre_check_action = pre_check.get('action', 'allow')
        if pre_check_action == 'block':
            return {
                "success": False,
                "code": 200,
                "message": pre_check['fail_record'],
                "data": {
                    "order_no": request.order_no,
                    "delivery_blocked": True,
                    "buyer_total_count": 0,
                    "auto_close_enabled": pre_check['auto_close_enabled'],
                    "order_closed": pre_check['order_closed'],
                },
            }
        # 关闭后补卡券与账号级“只发卡券”都跳过 confirm + 免拼，但落库语义不同。
        closed_order_card_only = (pre_check_action == 'card_only')
        try:
            only_send_card_mode = db_manager.get_only_send_card(account_id)
        except Exception as e:
            only_send_card_mode = False
            logger.warning(f"【内部API】获取只发卡券设置异常: {e}")
        skip_shipping_confirm = closed_order_card_only or only_send_card_mode

        # 同意后发货：开启且提货URL非空、且预检查允许发货时，
        # 跳过确认发货/免拼/卡券，改为发送「通知信息+提货URL」提货消息。
        # 成功返回 only_send_card=True，让定时补发货写防重复标记、保留平台待发货状态；
        # 失败返回 success=False，留给下一轮补发货重试。
        if pre_check_action == 'allow':
            try:
                agree_deliver_cfg = db_manager.get_agree_deliver_config(account_id)
            except Exception as e:
                agree_deliver_cfg = {"enabled": False, "notify_message": None, "pickup_url": None}
                logger.warning(f"【内部API】获取同意后发货配置异常: {e}")
            if bool(agree_deliver_cfg.get('enabled')) and (agree_deliver_cfg.get('pickup_url') or '').strip():
                from common.utils.agree_deliver import build_agree_deliver_message, build_pickup_url
                # 提货URL必须带上订单号与订单表主键；主键取不到就不发提货信息，
                # 返回失败并写入失败原因，交给下一轮补发货重试。
                order_pk = None
                try:
                    order_row = db_manager.get_order_by_id(request.order_no)
                    order_pk = (order_row or {}).get('id')
                except Exception as e:
                    logger.warning(f"【内部API】查询订单主键异常: {e}")
                if not order_pk:
                    fail_reason = "同意后发货取不到订单主键，无法拼接提货URL"
                    logger.error(f"【内部API】订单 {request.order_no} {fail_reason}")
                    try:
                        await xianyu_live.auto_delivery_handler._update_delivery_fail_reason(
                            request.order_no, fail_reason
                        )
                    except Exception as e:
                        logger.warning(f"【内部API】写同意后发货失败原因异常: {e}")
                    return {
                        "success": False,
                        "code": 200,
                        "message": "同意后发货：取不到订单主键，提货信息未发送",
                        "data": None,
                    }
                pickup_text = build_agree_deliver_message(
                    agree_deliver_cfg.get('notify_message'),
                    build_pickup_url(agree_deliver_cfg.get('pickup_url'), request.order_no, order_pk),
                )
                logger.info(f"【内部API】订单 {request.order_no} 命中同意后发货，发送提货信息（不确认发货/不免拼/不发卡券）")
                try:
                    send_ok = await xianyu_live.auto_delivery_handler._send_text_with_separator(
                        ws, request.chat_id, request.buyer_id, pickup_text,
                        user_url=f'https://www.goofish.com/personal?userId={request.buyer_id}',
                        **send_options,
                    )
                except DockDeliveryBlocked as error:
                    return delivery_failure_response(str(error), platform_shipping_confirmed=False)
                if send_ok:
                    try:
                        async with async_session_maker() as db_session:
                            await OrderService(db_session).record_card_only_delivery(
                                order_no=request.order_no,
                                delivery_method=request.delivery_method,
                                delivery_content=pickup_text,
                                # 优先取 pre_check 的昵称，规避并发下实例属性 _current_buyer_fish_nick 被覆盖
                                buyer_fish_nick=pre_check.get('buyer_fish_nick') or xianyu_live.auto_delivery_handler._current_buyer_fish_nick,
                            )
                        logger.info(f"【内部API】订单 {request.order_no} 同意后发货完成，已写防重复标记（平台状态保持待发货）")
                    except Exception as e:
                        logger.error(f"【内部API】订单 {request.order_no} 同意后发货落库失败: {e}")
                    return {
                        "success": True,
                        "code": 200,
                        "message": "同意后发货：提货信息已发送",
                        "data": {
                            "order_no": request.order_no,
                            "only_send_card": True,
                            "content": pickup_text,
                        },
                    }
                else:
                    fail_reason = "同意后发货提货信息发送失败（已重试）"
                    logger.error(f"【内部API】订单 {request.order_no} {fail_reason}")
                    try:
                        await xianyu_live.auto_delivery_handler._update_delivery_fail_reason(
                            request.order_no, fail_reason
                        )
                    except Exception as e:
                        logger.warning(f"【内部API】写同意后发货失败原因异常: {e}")
                    return {
                        "success": False,
                        "code": 200,
                        "message": "同意后发货：提货信息发送失败",
                        "data": None,
                    }

        # 检查是否开启"卡券发送成功再确认发货"模式
        send_before_confirm_mode = False
        if not skip_shipping_confirm:
            try:
                send_before_confirm_mode = db_manager.get_send_before_confirm(account_id)
            except Exception as e:
                logger.warning(f"【内部API】获取卡券发送成功再确认发货设置异常: {e}")

        # 调用确认发货接口
        order_already_shipped = False  # 标记订单是否已发货
        platform_shipping_confirmed = False  # 本次流程是否已经实际调用平台接口完成发货

        # 金额刷新、风控检查等异步等待后，平台确认前再次授权并读取最新同模式内容。
        async with async_session_maker() as session:
            try:
                card, _, _ = await load_authorized_delivery_card(
                    session, order_info['item_id'], order_info.get('spec_name'), order_info.get('spec_value'),
                    user_id=order_owner_id, card_id=request.card_id,
                    expected_binding=expected_binding, expected_mode=expected_mode,
                )
            except CardAccessError as error:
                return delivery_failure_response(str(error), platform_shipping_confirmed=False)

        if skip_shipping_confirm:
            logger.info(
                f"【内部API】只发卡券模式：跳过确认发货 + 免拼接口，仅发送卡券: "
                f"order_no={request.order_no}"
            )
        elif send_before_confirm_mode:
            # send_before_confirm 模式前提：自动确认发货必须开启
            if not xianyu_live.is_auto_confirm_enabled():
                logger.warning(f"【内部API】自动确认发货已关闭，且卡券发送成功再确认发货开关已开启，不发送卡券: {request.order_no}")
                return {
                    "success": False,
                    "code": 200,
                    "message": "自动确认发货已关闭，无法执行发货流程",
                    "data": None,
                }
            logger.info(
                f"【内部API】send_before_confirm 模式：先发卡券再确认发货，跳过此处确认: "
                f"order_no={request.order_no}"
            )
        elif xianyu_live.is_auto_confirm_enabled():
            logger.info(f"【内部API】开始确认发货: order_no={request.order_no}")
            confirm_result = await xianyu_live.auto_delivery_handler.auto_confirm(
                order_id=request.order_no,
                item_id=request.item_id,
                delivery_binding=selected_binding,
            )
            if (confirm_result or {}).get('dock_binding_blocked'):
                return delivery_failure_response(confirm_result['error'], platform_shipping_confirmed=False)

            if confirm_result and confirm_result.get('skipped_only_send_card'):
                only_send_card_mode = True
                skip_shipping_confirm = True
                logger.info(
                    f"【内部API】订单 {request.order_no} 处理期间开启了只发卡券，"
                    f"确认发货已被拦截，继续发送卡券"
                )
            elif confirm_result and confirm_result.get('success'):
                platform_shipping_confirmed = True
                # 检查是否是"已发货成功"的响应
                success_msg = confirm_result.get('message', '')
                if 'ORDER_ALREADY_DELIVERY' in success_msg or '已发货成功' in success_msg:
                    logger.info(f"【内部API】订单 {request.order_no} 已发货过，只更新数据库状态，不再发送卡券")
                    order_already_shipped = True
                else:
                    logger.info(f"【内部API】确认发货成功: order_no={request.order_no}")
            else:
                error_msg = confirm_result.get('error', '未知错误') if confirm_result else '未知错误'
                # 如果是已发货，也标记为已发货
                if 'ORDER_ALREADY_DELIVERY' in error_msg or '已发货成功' in error_msg:
                    platform_shipping_confirmed = True
                    logger.info(f"【内部API】订单 {request.order_no} 已发货过，只更新数据库状态，不再发送卡券")
                    order_already_shipped = True
                else:
                    logger.warning(f"【内部API】确认发货失败: {error_msg}")
                    # 检查"发货成功再发卡券"开关，如果开启则不发送卡券
                    try:
                        if db_manager.get_confirm_before_send(account_id):
                            logger.warning(f"【内部API】发货成功再发卡券开关已开启，确认发货失败，不发送卡券: {request.order_no}")
                            return {
                                "success": False,
                                "code": 200,
                                "message": f"确认发货失败，已跳过发送卡券: {error_msg}",
                                "data": None,
                            }
                    except Exception as e:
                        logger.warning(f"【内部API】获取发货成功再发卡券设置异常: {e}")
        else:
            logger.info(f"【内部API】自动确认发货已关闭，跳过确认发货")

        # 如果是小刀订单，调用免拼接口（card_only 模式和 send_before_confirm 模式下跳过）
        if is_bargain and not order_already_shipped and not skip_shipping_confirm and not send_before_confirm_mode:
            logger.info(f"【内部API】检测到小刀订单，调用免拼发货接口: order_no={request.order_no}")
            freeshipping_result = await xianyu_live.auto_delivery_handler.auto_freeshipping(
                order_id=request.order_no,
                item_id=request.item_id,
                buyer_id=request.buyer_id,
                delivery_binding=selected_binding,
            )
            if (freeshipping_result or {}).get('dock_binding_blocked'):
                return delivery_failure_response(
                    freeshipping_result['error'], platform_shipping_confirmed=platform_shipping_confirmed,
                )

            if freeshipping_result and freeshipping_result.get('skipped_only_send_card'):
                only_send_card_mode = True
                skip_shipping_confirm = True
                logger.info(
                    f"【内部API】订单 {request.order_no} 处理期间开启了只发卡券，"
                    f"免拼发货已被拦截，继续发送卡券"
                )
            elif freeshipping_result and freeshipping_result.get('success'):
                platform_shipping_confirmed = True
                # 检查是否是"已发货成功"的响应
                success_msg = freeshipping_result.get('message', '')
                if 'ORDER_ALREADY_DELIVERY' in success_msg or '已发货成功' in success_msg:
                    logger.info(f"【内部API】订单 {request.order_no} 免拼已发货过，只更新数据库状态，不再发送卡券")
                    order_already_shipped = True
                else:
                    logger.info(f"【内部API】免拼发货成功: order_no={request.order_no}")
            else:
                error_msg = freeshipping_result.get('error', '未知错误') if freeshipping_result else '未知错误'
                # 如果是已发货，也标记为已发货
                if 'ORDER_ALREADY_DELIVERY' in error_msg or '已发货成功' in error_msg:
                    platform_shipping_confirmed = True
                    logger.info(f"【内部API】订单 {request.order_no} 免拼已发货过，只更新数据库状态，不再发送卡券")
                    order_already_shipped = True
                else:
                    logger.warning(f"【内部API】免拼发货失败: {error_msg}")
                    # 检查"发货成功再发卡券"开关，如果开启则不发送卡券
                    try:
                        if db_manager.get_confirm_before_send(account_id):
                            logger.warning(f"【内部API】发货成功再发卡券开关已开启，免拼发货失败，不发送卡券: {request.order_no}")
                            return {
                                "success": False,
                                "code": 200,
                                "message": f"免拼发货失败，已跳过发送卡券: {error_msg}",
                                "data": None,
                            }
                    except Exception as e:
                        logger.warning(f"【内部API】获取发货成功再发卡券设置异常: {e}")
        
        # 如果订单已发货，只返回状态同步结果，不发送卡券
        if order_already_shipped:
            return {
                "success": True,
                "code": 200,
                "message": "订单已发货，状态已同步",
                "data": {
                    "order_no": request.order_no,
                    "already_shipped": True,
                    "delivery_content": "订单已确认发货（闲鱼平台已发货）",
                    "delivery_method": request.delivery_method
                }
            }

        # 平台确认/免拼调用期间也可能编辑卡券；先复查再决定数量、类型及内容校验。
        async with async_session_maker() as session:
            try:
                card, _, _ = await load_authorized_delivery_card(
                    session, order_info['item_id'], order_info.get('spec_name'), order_info.get('spec_value'),
                    user_id=order_owner_id, card_id=request.card_id,
                    expected_binding=expected_binding, expected_mode=expected_mode,
                )
            except CardAccessError as error:
                return delivery_failure_response(
                    str(error), platform_shipping_confirmed=platform_shipping_confirmed,
                )
        
        # card_only 模式（禁止发货 + 主动关闭订单 + 仅发卡券）下，对接卡券会让货主双重亏损：
        #   - 闲鱼订单被关闭 → 买家拿到全额退款
        #   - 但 _create_agent_order 仍会扣货主对接账户余额并分润给上下级代理
        # 为避免这种意外财务损失，对接卡券一律不走 card_only 流程，等同于 block：
        # 订单已被关闭，但卡券不发送。
        #
        # 注意：返回 success=True 而非 False，理由：
        #   1) pre_check 已成功执行（关闭订单 + 写 fail_reason + 通知买家），业务流程已合理处理；
        #   2) 若返回 success=False，调用方（backend-web/orders.py、redelivery_task.py）会
        #      调 update_order_delivery_fail_reason 覆盖 pre_check 写入的"禁止发货原因"，
        #      并触发 backend-web 抛 HTTPException 500；
        #   3) is_card_only=True 已让调用方跳过 status='shipped' 强制覆盖；
        #   4) skipped_due_to_dock_card=True 让调用方区分"卡券实际未发送"的特殊场景。
        if closed_order_card_only and card_source in ('dock_l1', 'dock_l2'):
            logger.warning(
                f"【内部API】card_only 模式 + 对接卡券：跳过卡券发送（订单已被关闭，避免货主财务损失），"
                f"order_no={request.order_no}, card_source={card_source}"
            )
            return {
                "success": True,
                "code": 200,
                "message": "card_only 模式不适用于对接卡券，订单已关闭但未发送卡券（避免货主财务损失，请使用自有卡券）",
                "data": {
                    "order_no": request.order_no,
                    "delivery_method": request.delivery_method,
                    "is_card_only": True,
                    # 标识：因对接卡券保护而跳过发送，调用方据此可在 UI 上做区分提示
                    "skipped_due_to_dock_card": True,
                },
            }

        # 如果是对接卡券，执行发货前校验（余额、价格覆盖等）
        if card_source in ('dock_l1', 'dock_l2') and dock_record_id:
            card_dict = {
                'id': request.card_id,
                'card_source': card_source,
                'dock_record_id': dock_record_id,
            }
            validate_ok = await xianyu_live.auto_delivery_handler._validate_dock_delivery(
                request.order_no, card_dict, item_id=request.item_id,
            )
            if not validate_ok:
                # 获取具体的校验失败原因
                fail_reason = getattr(xianyu_live.auto_delivery_handler, '_last_delivery_fail_reason', '')
                logger.warning(f"【内部API】对接卡券发货校验未通过: order_no={request.order_no}, card_source={card_source}, 原因={fail_reason}")
                # 将失败原因写入订单表
                # card_only 模式：pre_check 已写入"禁止发货原因"（更精确），不要被对接校验失败原因覆盖
                if closed_order_card_only:
                    logger.info(
                        f"【内部API】card_only 模式且对接卡券校验失败：保留 pre_check 写入的禁止发货原因，"
                        f"不覆盖。order_no={request.order_no}"
                    )
                else:
                    try:
                        async with async_session_maker() as fail_session:
                            order_svc = OrderService(fail_session)
                            await order_svc.update_order_delivery_fail_reason(
                                request.order_no,
                                fail_reason or "对接卡券发货校验未通过"
                            )
                    except Exception as e:
                        logger.warning(f"记录发货失败原因到订单表失败: {e}")
                return {
                    "success": False,
                    "code": 400,
                    "message": fail_reason or "对接卡券发货校验未通过（余额不足或售价不覆盖成本+手续费）",
                    "data": None
                }
        
        # ============ 多数量发货支持 ============
        # 订单数量：>=1，控制循环次数，N 张卡券逐一获取并发送（与 auto_delivery_handler
        # multi_quantity_delivery 流程语义对齐）。任何卡券类型都先做基本校验再开始循环。
        quantity = max(1, int(request.quantity or 1))

        # card_only 多数量退化保护：订单已被关闭 + 仅补发卡券是商家"礼貌性安抚"语义，
        # 多数量场景下 N 倍补发会让货主多承担 N-1 张卡密成本（特别是 data/api 实际卡密会扣库存/调 API）。
        # card_only 流程下强制 quantity=1（业务上 card_only 就是补 1 张），调用方收到的 is_card_only=True
        # 已经隐含了"就 1 张"语义，不再单独加退化标记字段。
        if quantity > 1 and closed_order_card_only:
            logger.warning(
                f"【内部API】订单 {request.order_no} card_only 模式仅补发 1 张固定卡券，"
                f"已退化为 1 张（quantity={quantity} -> 1）"
            )
            quantity = 1

        # 商品级多数量发货开关：与 auto_delivery_handler 保持一致行为
        # 商家在商品配置里关闭多数量发货时，即使订单 quantity>1 也强制按单数量处理。
        # 这是商家主动配置的意愿（"宁可手动补发也不批量扣库存"），不写 fail_reason 打扰，
        # 仅在响应里带 quantity_degraded_for_disabled_switch 标记让调用方观测。
        quantity_degraded_for_disabled_switch = False
        if quantity > 1:
            try:
                multi_quantity_enabled = db_manager.get_item_multi_quantity_delivery_status(account_id, request.item_id)
            except Exception as switch_err:
                # 开关查询异常时按"未启用"处理（保守策略）
                logger.warning(f"【内部API】查询商品多数量发货开关异常，按未启用处理: {switch_err}")
                multi_quantity_enabled = False
            if not multi_quantity_enabled:
                logger.info(
                    f"【内部API】订单 {request.order_no} 商品 {request.item_id} 未开启多数量发货开关，"
                    f"按单数量处理（quantity={quantity} -> 1）"
                )
                quantity = 1
                quantity_degraded_for_disabled_switch = True

        # 对接卡券（dock_l1/dock_l2）多数量发货安全门：强制退化为 1 张
        # 原因：底层 _create_agent_order + settlement_service 是按"1 笔订单 1 笔代理订单"的语义实现，
        # 循环 N 次调用会触发以下已知金额 bug：
        #   1. 手续费按"卡密"重复扣 N 次（应按订单只扣 1 次）—— 资损货主
        #   2. _validate_dock_delivery 余额校验只算单张，循环到 2~N 张可能扣款失败但卡密已发出
        #   3. agent_order.sale_price 每笔都记订单总价 → 后台聚合销售额虚增 (N-1)/N 倍
        #   4. agent_order.profit 每笔都记 (总价 - 单价) → 利润字段失真
        # 短期防御：对接卡券的多数量订单退化为 1 张，并在响应里带 quantity_degraded_for_dock_card 标记，
        # 由调用方提示商家手动拆单或改用自有卡券；待财务结算逻辑改造后再放开。
        quantity_degraded_for_dock = False
        if quantity > 1 and card_source in ('dock_l1', 'dock_l2'):
            logger.warning(
                f"【内部API】订单 {request.order_no} 对接卡券暂不支持多数量发货，"
                f"已退化为 1 张（quantity={quantity} -> 1，card_source={card_source}）"
            )
            quantity = 1
            quantity_degraded_for_dock = True

        # text/image 固定内容卡券多数量发货安全门：强制退化为 1 张
        # 原因：text 类型每次返回相同 card.text_content，image 类型每次返回相同 card.image_url，
        # 循环 N 次只是把同一段话/同一张图重复发 N 次，业务上无意义且会打扰买家。
        # 商家若需要多数量真正发不同卡密，应改用 data（批量数据）或 api（接口拉取）类型卡券。
        quantity_degraded_for_fixed_content = False
        if quantity > 1 and card.type in ('text', 'image'):
            logger.warning(
                f"【内部API】订单 {request.order_no} 固定内容卡券（{card.type} 类型）不支持多数量发货，"
                f"已退化为 1 张（quantity={quantity} -> 1）"
            )
            quantity = 1
            quantity_degraded_for_fixed_content = True

        if quantity > 1:
            logger.info(f"【内部API】订单 {request.order_no} 多数量发货: quantity={quantity}, card_type={card.type}")

        # 不支持的卡券类型直接拒绝
        if card.type not in ('text', 'data', 'image', 'api'):
            logger.error(f"【内部API】不支持的卡券类型: {card.type}")
            return {
                "success": False,
                "code": 400,
                "message": f"不支持的卡券类型: {card.type}",
                "data": None
            }

        # image 类型预校验：必须有 image_url，否则直接失败
        if card.type == 'image' and not card.image_url:
            logger.error(f"【内部API】图片卡券缺少图片URL: card_id={request.card_id}")
            return {
                "success": False,
                "code": 400,
                "message": "图片卡券缺少图片URL",
                "data": None
            }

        # 构建订单上下文（仅 text/data/api 文字渲染需要）
        from app.services.xianyu.delivery_utils import process_delivery_content_with_description
        _order_context = {
            'order_id': request.order_no or '',
            'item_id': request.item_id or '',
            'item_title': '',
            'buyer_name': '',
            'buyer_id': request.buyer_id or '',
            'seller_name': '',
        }
        buyer_name_resolved = False
        try:
            _item_info = db_manager.get_item_info(account_id, request.item_id)
            if _item_info:
                _order_context['item_title'] = _item_info.get('title') or ''
            _seller_info = db_manager.get_cookie_by_id(account_id)
            if _seller_info:
                _order_context['seller_name'] = _seller_info.get('remark') or account_id or ''
            # 买家明文昵称：复用自动发货同一套逻辑（pre_check 阶段已获取 _current_buyer_fish_nick，
            # 缺失则用 chat_id 实时查 mtop user.query），手动发货无推送昵称，兜底传空
            _order_context['buyer_name'] = await xianyu_live.auto_delivery_handler._resolve_buyer_name_for_variable(
                card.description or '', request.chat_id, ''
            )
            buyer_name_resolved = '{buyer_name}' in (card.description or '')
        except Exception:
            pass

        # ============ 消费+发送一体化循环 ============
        # 关键设计：每一轮把"获取内容"和"发送"绑定为原子动作，无论发送成功/失败都把
        # 原始内容写入 final_contents（失败带[发送失败-请手动转发]标记），保证已扣库存的卡密
        # 都能通过订单 delivery_content 字段追溯（避免 data/api 类型扣了库存但买家没收到、
        # 订单也没记录的资损盲区）。
        # raw_contents     : 每张卡密的"原始内容"（用于对接卡券创建代理订单时的内容字段）
        # final_contents   : 每张卡密的"最终展示内容"（含失败标记），用于订单 delivery_content
        # failed_indices   : 发送失败的下标（1-based），用于响应暴露给调用方
        raw_contents: list[str] = []
        final_contents: list[str] = []
        failed_indices: list[int] = []
        early_break_reason: str | None = None  # 库存不足 / api 失败导致提前结束的原因
        configuration_break = False  # 配置中途变化时保留已取内容，并阻止后置平台确认。
        blocked_send_reason: str | None = None
        blocked_confirm_reason: str | None = None
        api_fetch_failed = False
        # 收集每条文本消息的发送结果（含 send_future / mid），循环结束后统一等待闲鱼服务端回执，
        # 识别异步风控拦截（CSI_FORBID 等）。图片消息无回执 future，不参与拦截判定。
        send_results: list = []

        for i in range(quantity):
            # 已发一张后关闭商品多数量开关，不能继续沿用开始时的数量策略。
            if i > 0:
                try:
                    multi_quantity_enabled = db_manager.get_item_multi_quantity_delivery_status(
                        account_id, request.item_id,
                    )
                    quantity_check_error = None
                except Exception as error:
                    multi_quantity_enabled = False
                    quantity_check_error = f"复查商品多数量发货设置失败：{error}"
                if not multi_quantity_enabled:
                    configuration_break = True
                    early_break_reason = quantity_check_error or "商品多数量发货已关闭，已停止剩余卡券发货"
                    logger.warning("【内部API】{}: order_no={}", early_break_reason, request.order_no)
                    break
            try:
                async with async_session_maker() as session:
                    current_card, _, _ = await load_authorized_delivery_card(
                        session, order_info['item_id'], order_info.get('spec_name'), order_info.get('spec_value'),
                        user_id=order_owner_id, card_id=request.card_id,
                        expected_binding=expected_binding, expected_mode=expected_mode,
                    )
                # 新备注首次加入昵称变量时按当前备注解析；无变量或已解析时不增加外部请求。
                if not buyer_name_resolved and '{buyer_name}' in (current_card.description or ''):
                    _order_context['buyer_name'] = await xianyu_live.auto_delivery_handler._resolve_buyer_name_for_variable(
                        current_card.description or '', request.chat_id, '',
                    )
                    buyer_name_resolved = True
                    # 昵称解析可能等待外部接口，用新短事务重读，不能沿用等待前的模式或内容。
                    async with async_session_maker() as session:
                        current_card, _, _ = await load_authorized_delivery_card(
                            session, order_info['item_id'], order_info.get('spec_name'), order_info.get('spec_value'),
                            user_id=order_owner_id, card_id=request.card_id,
                            expected_binding=expected_binding, expected_mode=expected_mode,
                        )
            except CardAccessError as error:
                early_break_reason = str(error)
                configuration_break = True
                if not raw_contents:
                    return delivery_failure_response(
                        early_break_reason, platform_shipping_confirmed=platform_shipping_confirmed,
                    )
                logger.warning("【内部API】{}: order_no={}, card_id={}", early_break_reason, request.order_no, request.card_id)
                break
            except Exception as error:
                # 已经取出的卡密必须继续走结果落库，不能因后续复查异常丢失追溯。
                early_break_reason = f"复查发货上下文或卡券配置失败，已停止后续发货：{error}"
                configuration_break = True
                logger.opt(exception=error).error(
                    "【内部API】{}: order_no={}, card_id={}", early_break_reason, request.order_no, request.card_id,
                )
                if not raw_contents:
                    return delivery_failure_response(
                        early_break_reason, platform_shipping_confirmed=platform_shipping_confirmed,
                    )
                break
            # 使用本轮当前配置，不能继续读取确认前的 detached Card 快照。
            card = current_card
            # ---- 1. 获取本张卡密的原始内容 ----
            content = None
            if card.type == 'text':
                content = card.text_content
            elif card.type == 'data':
                try:
                    if is_dock_delivery:
                        async with async_session_maker() as session:
                            content = await consume_authorized_dock_data(
                                session, order_info['item_id'], order_info.get('spec_name'), order_info.get('spec_value'),
                                user_id=order_owner_id, card_id=request.card_id, expected_binding=expected_binding,
                                expected_mode=expected_mode,
                            )
                    else:
                        content = db_manager.consume_batch_data(request.card_id)
                except Exception as error:
                    early_break_reason = str(error) if isinstance(error, (CardAccessError, CardConsumptionConfigurationError)) else f"消费卡券失败，已停止后续发货：{error}"
                    configuration_break = True
                    logger.opt(exception=error).error("【内部API】消费卡券中断: order_no={}, card_id={}", request.order_no, request.card_id)
                    if not raw_contents:
                        return delivery_failure_response(early_break_reason, platform_shipping_confirmed=platform_shipping_confirmed)
                    break
                if not content:
                    if not raw_contents:
                        logger.error(f"【内部API】批量数据已用完: card_id={request.card_id}")
                        return {
                            "success": False,
                            "code": 400,
                            "message": "批量数据已用完",
                            "data": None
                        }
                    early_break_reason = (
                        f"批量数据库存不足：第 {i+1}/{quantity} 张消费时已用完"
                    )
                    logger.warning(f"【内部API】{early_break_reason}")
                    break
            elif card.type == 'image':
                content = card.image_url
            elif card.type == 'api':
                rule = {
                    'card_id': card.id,
                    'card_name': card.name,
                    'card_type': card.type,
                    'card_api_config': card.api_config,
                    'card_description': card.description,
                }
                try:
                    content = await xianyu_live.auto_delivery_handler._get_api_card_content(
                        rule=rule,
                        order_id=request.order_no,
                        item_id=request.item_id,
                        buyer_id=request.buyer_id,
                        spec_name=order_info.get('spec_name'),
                        spec_value=order_info.get('spec_value'),
                        chat_id=request.chat_id,
                        before_request=send_options.get("before_send"),
                    )
                except DockDeliveryBlocked as error:
                    return delivery_failure_response(str(error), platform_shipping_confirmed=platform_shipping_confirmed)
                except CardApiError as error:
                    logger.opt(exception=error).error(
                        "【内部API】取卡失败：order_no={} card_id={} 第 {}/{} 张", request.order_no, card.id, i + 1, quantity,
                    )
                    configuration_break = isinstance(error, CardApiConfigurationError)
                    if not raw_contents:
                        return delivery_failure_response(
                            str(error), platform_shipping_confirmed=platform_shipping_confirmed,
                            code=40003 if configuration_break else 502,
                        )
                    early_break_reason = f"第 {i+1}/{quantity} 张取卡失败：{error}"
                    api_fetch_failed = not configuration_break
                    break

            if not content:
                continue

            raw_contents.append(content)
            idx = len(raw_contents)  # 1-based 当前序号
            if quantity > 1:
                logger.info(f"【内部API】第 {idx}/{quantity} 张卡券内容已获取")

            # ---- 2. 立刻发送本张内容（成功/失败都记录到 final_contents） ----
            send_ok = False
            try:
                if card.type == 'image':
                    logger.info(
                        f"【内部API】发送图片消息 第 {idx}/{quantity}: {content}"
                        if quantity > 1 else f"【内部API】发送图片消息: {content}"
                    )
                    image_result = await xianyu_live.send_image_msg(
                        ws,
                        request.chat_id,
                        request.buyer_id,
                        content,
                        request.card_id,
                        **send_options,
                    )
                    if is_dock_delivery and not (image_result or {}).get("success"):
                        raise RuntimeError((image_result or {}).get("error_message") or "图片卡券发送失败")
                    final_contents.append(f"[图片]{content}")
                    send_ok = True
                else:
                    rendered = process_delivery_content_with_description(
                        content,
                        card.description or '',
                        _order_context
                    )
                    logger.info(
                        f"【内部API】发送文本消息 第 {idx}/{quantity}: {rendered[:50]}..."
                        if quantity > 1 else f"【内部API】发送文本消息: {rendered[:50]}..."
                    )
                    send_ok = await xianyu_live.auto_delivery_handler._send_text_with_separator(
                        ws,
                        request.chat_id,
                        request.buyer_id,
                        rendered,
                        send_results=send_results,
                        **send_options,
                    )
                    if not send_ok and is_dock_delivery:
                        raise RuntimeError("卡券消息未全部发送成功")
                    final_contents.append(rendered)
            except DockDeliveryBlocked as error:
                blocked_send_reason = early_break_reason = str(error)
                configuration_break = True
                if card.type not in ('data', 'api') and not any(r.get("success") for r in send_results):
                    return delivery_failure_response(blocked_send_reason, platform_shipping_confirmed=platform_shipping_confirmed)
                final_contents.append(content)
                break
            except Exception as send_err:
                # 发送失败时仍把"原始内容"写入 final_contents 但带失败标记，保证库存被消费的卡密
                # 都能在订单 delivery_content 中追溯，避免数据丢失。商家可从这里手动复制转发。
                failed_indices.append(idx)
                logger.error(f"【内部API】第 {idx}/{quantity} 张卡券发送异常: {send_err}")
                if card.type == 'image':
                    final_contents.append(f"[图片-发送失败-请手动转发]{content}")
                else:
                    # 失败的内容仍按原始 content 记录（不渲染备注，保留原始可复用形态）
                    final_contents.append(f"[发送失败-请手动转发] {content}")

            # ---- 3. 多张之间间隔 1 秒（即使发送失败也间隔，避免风控） ----
            if quantity > 1 and i < quantity - 1:
                await asyncio.sleep(1)

        # 没有获取到任何内容：双重保险（前面已 return，这里防御性兜底）
        if not raw_contents:
            logger.error(f"【内部API】未获取到任何发货内容: order_no={request.order_no}")
            return {
                "success": False,
                "code": 500,
                "message": "未获取到任何发货内容",
                "data": None
            }

        actual_count = len(raw_contents)
        send_failed_count = len(failed_indices)
        send_success_count = actual_count - send_failed_count

        # ============ 等待闲鱼服务端回执，识别异步风控拦截（CSI_FORBID 等） ============
        # send_msg 的 await websocket.send() 只保证消息写出到长连接即返回成功，
        # 闲鱼对违规内容的拦截响应是异步回来的（按 mid 匹配 send_future）。
        # 这里统一等待本次所有文本消息的回执，被拦截则视为"疑似未送达"，
        # 后续标记订单已发货 + 写拦截警告（库存已扣，不自动重发以免资损/再次被拦）。
        card_intercept_reason: str | None = None
        try:
            waiters = [
                (r.get("send_future"), r.get("mid"))
                for r in send_results
                if isinstance(r, dict) and r.get("send_future") is not None
            ]
            wait_fn = getattr(xianyu_live, "wait_send_reject_reason", None)
            if callable(wait_fn) and waiters:
                wait_results = await asyncio.gather(
                    *(wait_fn(send_future, mid, timeout=SEND_BEFORE_CONFIRM_WAIT_TIMEOUT)
                      for send_future, mid in waiters),
                    return_exceptions=True,
                )
                reasons: list[str] = []
                for r in wait_results:
                    if isinstance(r, Exception):
                        logger.warning(f"【内部API】等待卡券服务端回执异常: {r}")
                        continue
                    if r:
                        reasons.append(r)
                if reasons:
                    # 去重保序
                    card_intercept_reason = "；".join(dict.fromkeys(reasons))
                    logger.warning(
                        f"【内部API】订单 {request.order_no} 卡券疑似被平台拦截未送达: {card_intercept_reason}"
                    )
        except Exception as wait_err:
            logger.warning(f"【内部API】等待卡券服务端回执失败（不影响发货主流程）: {wait_err}")

        # 发卡期间若刚开启只发卡券，必须覆盖 send_before_confirm，禁止后置确认发货。
        if not only_send_card_mode and not platform_shipping_confirmed:
            try:
                only_send_card_mode = db_manager.get_only_send_card(account_id)
                if only_send_card_mode:
                    skip_shipping_confirm = True
                    send_before_confirm_mode = False
                    logger.info(
                        f"【内部API】订单 {request.order_no} 发卡期间开启了只发卡券，"
                        f"跳过后置确认发货"
                    )
            except Exception as e:
                logger.warning(f"【内部API】发卡后复查只发卡券设置异常: {e}")
        elif platform_shipping_confirmed:
            logger.info(
                f"【内部API】订单 {request.order_no} 已在本次流程完成平台发货，"
                f"即使账号设置随后变化也按已发货结果落库"
            )

        # ============ "卡券发送成功再确认发货"模式：卡券已发送，现在执行确认发货 ============
        send_before_confirm_fail_msg: str | None = None
        delivery_stopped = configuration_break or api_fetch_failed
        if send_before_confirm_mode and delivery_stopped:
            send_before_confirm_fail_msg = (
                f"⚠️ 仅取出 {actual_count}/{quantity} 张卡券，已跳过确认发货：{early_break_reason}；"
                "已取内容已保存在订单中，请人工核实并补发剩余卡券后确认发货"
            )
            if card_intercept_reason:
                send_before_confirm_fail_msg += f"；其中消息疑似被平台风控拦截：{card_intercept_reason}"
            logger.warning("【内部API】{}: order_no={}", send_before_confirm_fail_msg, request.order_no)
        elif send_before_confirm_mode and send_success_count > 0 and send_failed_count == 0 and not card_intercept_reason:
            logger.info(f"【内部API】卡券全部发送成功，开始执行确认发货: order_no={request.order_no}")
            if xianyu_live.is_auto_confirm_enabled():
                # 先执行免拼（如果是小刀订单）
                if is_bargain:
                    logger.info(f"【内部API】send_before_confirm 模式：卡券发送后调用免拼接口: order_no={request.order_no}")
                    freeshipping_result = await xianyu_live.auto_delivery_handler.auto_freeshipping(
                        order_id=request.order_no,
                        item_id=request.item_id,
                        buyer_id=request.buyer_id,
                        delivery_binding=selected_binding,
                    )
                    if freeshipping_result and freeshipping_result.get('skipped_only_send_card'):
                        only_send_card_mode = True
                        skip_shipping_confirm = True
                        send_before_confirm_mode = False
                        logger.info(
                            f"【内部API】订单 {request.order_no} 后置免拼发货已被只发卡券开关拦截"
                        )
                    elif (freeshipping_result or {}).get('dock_binding_blocked'):
                        configuration_break = delivery_stopped = True
                        blocked_confirm_reason = early_break_reason = freeshipping_result['error']
                        send_before_confirm_fail_msg = f"卡券已发送，后续平台发货已停止：{blocked_confirm_reason}"
                    elif freeshipping_result and freeshipping_result.get('success'):
                        platform_shipping_confirmed = True
                        logger.info(f"【内部API】卡券发送后免拼发货成功: order_no={request.order_no}")
                    else:
                        fs_error = freeshipping_result.get('error', '未知错误') if freeshipping_result else '未知错误'
                        logger.warning(f"【内部API】卡券发送后免拼发货失败: {fs_error}，order_no={request.order_no}")

                if not only_send_card_mode and not delivery_stopped:
                    confirm_result = await xianyu_live.auto_delivery_handler.auto_confirm(
                        order_id=request.order_no,
                        item_id=request.item_id,
                        delivery_binding=selected_binding,
                    )
                    if confirm_result and confirm_result.get('skipped_only_send_card'):
                        only_send_card_mode = True
                        skip_shipping_confirm = True
                        send_before_confirm_mode = False
                        logger.info(
                            f"【内部API】订单 {request.order_no} 后置确认发货已被只发卡券开关拦截，"
                            f"按只发卡券结果落库"
                        )
                    elif (confirm_result or {}).get('dock_binding_blocked'):
                        configuration_break = delivery_stopped = True
                        blocked_confirm_reason = early_break_reason = confirm_result['error']
                        send_before_confirm_fail_msg = f"卡券已发送，后续平台发货已停止：{blocked_confirm_reason}"
                    elif confirm_result and confirm_result.get('success'):
                        platform_shipping_confirmed = True
                        logger.info(f"【内部API】🎉 卡券发送后确认发货成功: order_no={request.order_no}")
                    else:
                        confirm_error = confirm_result.get('error', '未知错误') if confirm_result else '未知错误'
                        send_before_confirm_fail_msg = f"⚠️ 卡券已发送成功，但确认发货失败: {confirm_error}，请手动确认发货"
                        logger.warning(f"【内部API】{send_before_confirm_fail_msg}，order_no={request.order_no}")
            else:
                send_before_confirm_fail_msg = "⚠️ 卡券已发送成功，但自动确认发货已关闭，请手动确认发货"
                logger.info(f"【内部API】自动确认发货已关闭，卡券已发送但跳过确认发货: order_no={request.order_no}")
        elif send_before_confirm_mode and card_intercept_reason:
            send_before_confirm_fail_msg = f"⚠️ 卡券疑似被平台拦截未送达（{card_intercept_reason}），已跳过确认发货，请人工核实买家是否收到后再手动确认发货"
            logger.warning(f"【内部API】{send_before_confirm_fail_msg}，order_no={request.order_no}")
        elif send_before_confirm_mode and send_failed_count > 0:
            send_before_confirm_fail_msg = f"⚠️ 卡券发送存在失败（{send_failed_count}张），已跳过确认发货，请检查买家是否收到完整内容后手动确认发货"
            logger.warning(f"【内部API】卡券发送存在失败（{send_failed_count}张），跳过确认发货: order_no={request.order_no}")

        # ============ 累计发货次数（按实际发出的张数） ============
        quantity_sent = (0 if blocked_send_reason else send_success_count) if is_dock_delivery else actual_count
        for _ in range(quantity_sent):
            try:
                db_manager.increment_delivery_count(request.card_id)
            except Exception as cnt_err:
                logger.warning(f"【内部API】累加卡券发货次数失败: {cnt_err}")

        # ============ 合并 content 写入订单状态（一次性 commit） ============
        combined_content = "\n---\n".join(final_contents) if actual_count > 1 else (final_contents[0] if final_contents else '')

        # 部分异常场景的 fail_reason 提示文案（库存不足 / api 中途失败 / 发送失败）
        # 必须在 update_order_delivery_info 之后写入，否则会被其内部的 delivery_fail_reason=None 清空。
        # card_only 模式走 record_delivery_for_closed_order 不清空 fail_reason，可省略追加。
        requested_quantity = int(request.quantity or 1)
        partial_warn_msg: str | None = None
        # 退化场景的 fail_reason 处理策略：
        # - dock / fixed_content：由调用方（redelivery_task / orders.py）写入退化提示文案
        # - disabled_switch：商家主动配置不发多数量，不写 fail_reason 不打扰商家
        # - card_only：订单已被关闭，pre_check 已写入"禁止发货原因"，本处不应覆盖也不应追加
        # internal API 这里只处理"非退化的部分异常"，避免重复写入或意外打扰。
        if (
            not quantity_degraded_for_dock
            and not quantity_degraded_for_fixed_content
            and not quantity_degraded_for_disabled_switch
            and not closed_order_card_only
        ):
            warn_parts: list[str] = []
            if actual_count < requested_quantity:
                # 库存不足或 api 中途失败导致少发
                missing = requested_quantity - actual_count
                if early_break_reason:
                    warn_parts.append(f"⚠️ 仅发出 {actual_count}/{requested_quantity} 张：{early_break_reason}，剩余 {missing} 张请补充库存或手动补发")
                else:
                    warn_parts.append(f"⚠️ 仅发出 {actual_count}/{requested_quantity} 张，剩余 {missing} 张请手动补发")
            if send_failed_count > 0:
                warn_parts.append(
                    f"⚠️ 共 {send_failed_count} 张消息发送失败（第 {','.join(map(str, failed_indices))} 张），"
                    f"请在订单内容中复制[发送失败-请手动转发]开头的卡密手动补发给买家"
                )
            if warn_parts:
                partial_warn_msg = "；".join(warn_parts)

        # 拦截警告：send_before_confirm 模式已在上面单独出 send_before_confirm_fail_msg，避免重复，
        # 此处仅在非 send_before_confirm 模式下构造。intercept_written_msg 统一记录本次实际写入的
        # 拦截文案（供响应回传给调用方，scheduler 据此把同一文案写回 delivery_fail_reason，保持一致）。
        intercept_warn_msg: str | None = None
        if card_intercept_reason and not send_before_confirm_mode:
            intercept_warn_msg = (
                f"⚠️ 卡券疑似被平台风控拦截未送达（{card_intercept_reason}），"
                f"请人工核实买家是否收到，未收到请手动补发"
            )
        intercept_written_msg: str | None = (
            send_before_confirm_fail_msg if (card_intercept_reason and send_before_confirm_mode)
            else intercept_warn_msg
        )

        # 后置确认结束到落库之间仍可能切换开关，最终再读一次，避免把未确认平台发货的订单写成 shipped。
        if not only_send_card_mode and not platform_shipping_confirmed:
            try:
                only_send_card_mode = db_manager.get_only_send_card(account_id)
            except Exception as e:
                logger.warning(f"【内部API】落库前复查只发卡券设置异常: {e}")
        only_send_card_result = only_send_card_mode and not platform_shipping_confirmed
        # 配置中断且尚未平台确认时保留真实状态，并保留已取内容与防重复标记。
        # 独立标记不能伪称账号开启了只发卡券，调用方据此保留状态并提示人工处理。
        delivery_incomplete = api_fetch_failed or (configuration_break and not platform_shipping_confirmed)
        preserve_platform_status = only_send_card_result or (delivery_incomplete and not platform_shipping_confirmed)

        # 先构造完整发货结果，配置中断时与订单状态、防重标记原子保存。
        if quantity_degraded_for_dock:
            # 对接卡券退化提示：商家需要明确知道本次只发了 1 张
            success_msg = (
                f"对接卡券暂不支持多数量发货，已发送 1 张（订单数量为 {request.quantity} 张）。"
                f"请手动补发剩余卡密，或拆分订单/改用自有卡券"
            )
        elif quantity_degraded_for_fixed_content:
            # text/image 固定内容卡券退化提示：建议商家改用 data/api 类型
            success_msg = (
                f"固定内容卡券（{card.type} 类型）不支持多数量发货，已发送 1 张固定内容"
                f"（订单数量为 {request.quantity} 张）。如需多数量发送不同卡密，请改用 data 或 api 类型卡券"
            )
        elif card.type == 'image':
            if only_send_card_result:
                success_msg = f"只发卡券成功：已发送图片卡券（共 {actual_count} 张），平台订单保持待发货"
            elif closed_order_card_only:
                success_msg = f"card_only 模式：仅补发图片卡券（共 {actual_count} 张），订单已被关闭"
            else:
                success_msg = f"图片发货成功（共 {actual_count} 张）"
        else:
            if only_send_card_result:
                success_msg = f"只发卡券成功：已发送卡券内容（共 {actual_count} 张），平台订单保持待发货"
            elif closed_order_card_only:
                success_msg = f"card_only 模式：仅补发卡券内容（共 {actual_count} 张），订单已被关闭"
            else:
                success_msg = f"发货成功（共 {actual_count} 张）"

        # 在 success_msg 末尾追加部分异常说明（库存不足 / 发送失败），让前端调用方一眼看到
        if partial_warn_msg:
            success_msg = f"{success_msg}（{partial_warn_msg}）"
        if delivery_stopped:
            if closed_order_card_only:
                platform_notice = "订单已关闭"
            elif platform_shipping_confirmed:
                platform_notice = "平台已确认发货"
            else:
                platform_notice = "平台尚未确认发货"
            success_msg = (
                f"已取出并保存 {actual_count}/{quantity} 张卡券，后续发货已停止，"
                f"{platform_notice}，请人工核实后补发：{early_break_reason}"
            )
            if send_failed_count:
                success_msg += f"；其中 {send_failed_count} 张发送失败，请从订单已保存内容中复制补发"
            if blocked_send_reason:
                send_notice = "已停止发送其余内容" if any(r.get("success") for r in send_results) else "本次未发送卡券"
                success_msg = f"{blocked_send_reason}；{send_notice}，已取出的卡券已保存、未自动结算；{platform_notice}"
            elif blocked_confirm_reason:
                success_msg = f"{send_before_confirm_fail_msg}；{platform_notice}，请补齐对接码后核实原单，勿重复发卡"
        # 追加拦截提示，让手动发货弹窗（backend-web 直接复用本 message）也能看到
        if intercept_written_msg:
            success_msg = f"{success_msg}（{intercept_written_msg}）"

        response_data = {
            "order_no": request.order_no,
            "delivery_type": card.type,
            "content": combined_content,
            "delivery_method": request.delivery_method,
            # is_card_only=True 告知调用方：订单已被关闭，调用方不要再把本地状态改为 'shipped'
            "is_card_only": closed_order_card_only,
            "only_send_card": only_send_card_result,
            "delivery_incomplete": delivery_incomplete,
            "delivery_configuration_changed": configuration_break,
            "platform_shipping_confirmed": platform_shipping_confirmed,
            # 多数量发货：本次实际成功发出的张数（可能 < quantity，例如 data/api 中途耗尽）
            "quantity_requested": requested_quantity,
            "quantity_sent": quantity_sent,
            # 对接卡券多数量退化标记：True 表示原本订单 quantity>1 但因对接卡券强制退化为 1 张,
            # 调用方应据此向商家提示：手动补发剩余/拆单/改用自有卡券。
            "quantity_degraded_for_dock_card": quantity_degraded_for_dock,
            # text/image 固定内容卡券多数量退化标记：True 表示原本订单 quantity>1 但因卡券类型固定退化为 1 张,
            # 调用方应据此向商家提示：改用 data/api 类型卡券支持多数量。
            "quantity_degraded_for_fixed_content": quantity_degraded_for_fixed_content,
            # 商品级多数量发货开关关闭导致退化：商家主动配置，调用方不应写 fail_reason 打扰商家
            "quantity_degraded_for_disabled_switch": quantity_degraded_for_disabled_switch,
            # 发送失败信息：失败张数和失败下标（1-based），让调用方/商家明确知道哪些张需要手动补发
            # 失败的卡密原始内容已带"[发送失败-请手动转发]"标记追加在订单 delivery_content 中，
            # 商家可从订单详情复制后手动转发给买家
            "send_failed_count": send_failed_count,
            "send_failed_indices": failed_indices,
            # 提前结束原因（库存不足 / api 中途失败），None 表示循环走完未提前结束
            "early_break_reason": early_break_reason,
            # 卡券是否疑似被平台风控拦截未送达（已等待闲鱼服务端回执判定）。
            # True 时订单仍按平台状态标记，但 send_intercept_reason 已写入 delivery_fail_reason，
            # 调用方（scheduler）应据此把补发货批次日志记为失败，提示人工核实。
            "send_intercepted": bool(card_intercept_reason),
            "send_intercept_reason": intercept_written_msg,
        }
        if card.type == 'image':
            # 兼容旧字段：单张图片场景仍返回 image_url
            response_data["image_url"] = raw_contents[0] if raw_contents else card.image_url

        delivery_record_saved = False
        delivery_record_error = None
        result_values = {}
        if delivery_stopped:
            # 与状态、防重标记及已取内容同一事务保存中断结果，避免续售误判完成。
            result_values["delivery_result"] = {
                key: value for key, value in response_data.items()
                if key not in {"content", "image_url"}
            }
            result_values["delivery_result"]["message"] = success_msg
        dock_binding_blocked = bool(blocked_send_reason or blocked_confirm_reason)
        if dock_binding_blocked:
            response_data["dock_binding_blocked"] = True
            result_values["delivery_result"].update(
                dock_binding_blocked=True, dock_binding=selected_binding.as_result(),
            )
        if is_dock_delivery and not blocked_send_reason:
            # 与内容/状态同事务保存处理中标记，不在结算审计单独提交前暴露为可续售。
            result_values.setdefault("delivery_result", {
                **response_data, "message": "已取卡券，代理结算处理中，请勿重复发卡",
            })["agent_settlement_failed"] = True

        try:
            async with async_session_maker() as db_session:
                order_service = OrderService(db_session)
                if closed_order_card_only:
                    delivery_record_saved = await order_service.record_delivery_for_closed_order(
                        order_no=request.order_no,
                        delivery_method=request.delivery_method,
                        delivery_content=combined_content,
                        buyer_fish_nick=xianyu_live.auto_delivery_handler._current_buyer_fish_nick,
                        **result_values,
                    )
                    delivery_record_notice = (
                        f"【内部API】订单 {request.order_no} card_only 模式：已记录补发卡券内容（订单状态保持已关闭，共 {actual_count} 张）"
                    )
                elif preserve_platform_status:
                    delivery_record_saved = await order_service.record_card_only_delivery(
                        order_no=request.order_no,
                        delivery_method=request.delivery_method,
                        delivery_content=combined_content,
                        buyer_fish_nick=xianyu_live.auto_delivery_handler._current_buyer_fish_nick,
                        **result_values,
                    )
                    delivery_record_notice = (
                        f"【内部API】订单 {request.order_no} 卡券内容已保存，"
                        f"已写入防重复标记，平台订单状态保持不变（共 {actual_count} 张）"
                    )
                else:
                    delivery_record_saved = await order_service.update_order_delivery_info(
                        order_no=request.order_no,
                        status="shipped",
                        delivery_method=request.delivery_method,
                        delivery_content=combined_content,
                        buyer_fish_nick=xianyu_live.auto_delivery_handler._current_buyer_fish_nick,
                        **result_values,
                    )
                    delivery_record_notice = (
                        f"【内部API】订单 {request.order_no} 状态已更新为已发货（共 {actual_count} 张）"
                    )
                if delivery_stopped and not delivery_record_saved:
                    raise RuntimeError("发货状态、已取内容与中断结果未能保存")
                logger.info(delivery_record_notice)
                # 在状态更新之后写 fail_reason 提示（避免被 update_order_delivery_info 内部清空）
                # 合并所有需要写入的 fail_reason（partial_warn_msg + send_before_confirm_fail_msg + intercept_warn_msg）
                combined_fail_reasons = []
                if partial_warn_msg:
                    combined_fail_reasons.append(partial_warn_msg)
                if send_before_confirm_fail_msg:
                    combined_fail_reasons.append(send_before_confirm_fail_msg)
                if intercept_warn_msg:
                    combined_fail_reasons.append(intercept_warn_msg)
                if delivery_stopped and not combined_fail_reasons:
                    combined_fail_reasons.append(success_msg)
                if combined_fail_reasons:
                    final_fail_reason = "；".join(combined_fail_reasons)
                    failure_reason_saved = await order_service.update_order_delivery_fail_reason(
                        request.order_no, final_fail_reason
                    )
                    if delivery_stopped and not failure_reason_saved:
                        raise RuntimeError("发货结果已保存，但失败原因字段未能保存")
                    logger.warning(
                        f"【内部API】订单 {request.order_no} 失败原因已写入: {final_fail_reason}"
                    )
        except Exception as e:
            logger.exception(f"【内部API】更新订单状态失败: order_no={request.order_no}, {e}")
            if delivery_stopped:
                delivery_record_error = str(e)

        # ============ 对接卡券：按实际发出的张数创建 N 笔代理订单 ============
        # 每张卡密都意味着货主侧实际报废 1 张包货成本，必须按张创建独立的代理订单，
        # 由 _create_agent_order 内部按单价逐笔扣货主余额并分润给上下级，
        # 与"按数量倒 N 笔"的财务结算策略一致（避免 N 倍金额单笔订单引起退款核对失真）。
        agent_settlement_errors = []
        if is_dock_delivery and not blocked_send_reason:
            card_dict = {
                'id': request.card_id,
                'card_source': card_source,
                'dock_record_id': dock_record_id,
            }
            for i in range(actual_count):
                if not delivery_record_saved:
                    agent_settlement_errors.append("卡券已取出，但发货内容和防重记录保存失败，本次未执行代理结算；请人工核实，勿重复发卡")
                    break
                async def create_agent_order():
                    return await xianyu_live.auto_delivery_handler._create_agent_order(
                        order_id=request.order_no,
                        item_id=request.item_id,
                        card=card_dict,
                        delivery_content=raw_contents[i] if i < len(raw_contents) else '',
                        buyer_id=request.buyer_id,
                    )
                settlement_result = await settle_consumed_delivery(
                    order_no=request.order_no, owner_id=order_owner_id, item_id=request.item_id,
                    card_id=request.card_id, dock_record_id=dock_record_id,
                    create_agent_order=create_agent_order,
                    clear_delivery_pending=True,
                )
                if not settlement_result["success"]:
                    agent_settlement_errors.append(settlement_result["message"])
        if agent_settlement_errors:
            response_data["agent_settlement_failed"] = True
            response_data["manual_verification_required"] = True
            success_msg = "；".join(agent_settlement_errors)
            # 初次 pending 审计失败时仍保留首次原子防重标记，并尽力更新真实失败提示。
            async with async_session_maker() as failure_session:
                failure_service = OrderService(failure_session)
                failure_result = {**result_values.get("delivery_result", {}), **response_data, "message": success_msg}
                if closed_order_card_only:
                    failure_saved = await failure_service.record_delivery_for_closed_order(
                        request.order_no, request.delivery_method, combined_content, delivery_result=failure_result,
                    )
                elif preserve_platform_status:
                    failure_saved = await failure_service.record_card_only_delivery(
                        request.order_no, request.delivery_method, combined_content, delivery_result=failure_result,
                    )
                else:
                    failure_saved = await failure_service.update_order_delivery_info(
                        request.order_no, "shipped", request.delivery_method, combined_content, delivery_result=failure_result,
                    )
                if not failure_saved or not await failure_service.update_order_delivery_fail_reason(request.order_no, success_msg):
                    success_msg += "；结算失败原因保存失败，请立即人工核实，勿重复发卡"
                    logger.error("结算失败提示保存失败: order_no={}, result={}", request.order_no, failure_result)

        # ============ 写入发货消息日志（与实时自动发货一致，供"发送状态"列展示） ============
        # 拦截判定已在上方同步完成，此处可直接定终态：发送层失败 / 平台拦截 → failed，否则 success。
        if blocked_send_reason:
            log_send_status = "failed"
            log_fail_reason = blocked_send_reason
        elif send_failed_count > 0:
            log_send_status = "failed"
            log_fail_reason = (
                f"共 {send_failed_count} 张消息发送失败（第 {','.join(map(str, failed_indices))} 张），请手动补发"
            )
        elif card_intercept_reason:
            log_send_status = "failed"
            log_fail_reason = intercept_written_msg or card_intercept_reason
        else:
            log_send_status = "success"
            log_fail_reason = None
        await _record_delivery_log(
            cookie_id=account_id,
            order_no=request.order_no,
            chat_id=request.chat_id,
            item_id=request.item_id,
            delivery_method=request.delivery_method,
            send_status=log_send_status,
            send_fail_reason=log_fail_reason,
            delivery_content=combined_content,
            business_fail_reason=success_msg if agent_settlement_errors or delivery_stopped else None,
        )

        if delivery_record_error:
            response_data["delivery_record_saved"] = delivery_record_saved
            response_data["manual_verification_required"] = True
            logger.error(
                f"【内部API】发货中断结果保存异常: order_no={request.order_no}, "
                f"error={delivery_record_error}, result={response_data}"
            )
            saved_notice = "发货结果已保存，但失败原因记录失败" if delivery_record_saved else "发货结果保存失败"
            return {
                "success": False,
                "code": 500,
                "message": (
                    f"{saved_notice}：{delivery_record_error}；本次已取出 {actual_count}/{requested_quantity} 张卡券，"
                    "请立即人工核实本次已取卡券内容、订单和库存，勿直接重试以免重复耗卡；"
                    f"原发货结果：{success_msg.replace('已取出并保存', '已取出')}"
                ),
                "data": response_data,
            }

        return {
            "success": not (agent_settlement_errors or dock_binding_blocked),
            "code": 40003 if agent_settlement_errors or dock_binding_blocked else 200,
            "message": success_msg,
            "data": response_data
        }
        
    except Exception as e:
        logger.error(f"【内部API】订单发货异常: {str(e)}", exc_info=True)
        return {
            "success": False,
            "code": 500,
            "message": f"订单发货异常: {str(e)}",
            "data": None,
        }



@router.post("/accounts/{account_id}/refresh-token")
async def refresh_token(account_id: str):
    """
    刷新账号Token
    
    Args:
        account_id: 账号ID
        
    Returns:
        刷新结果
    """
    from loguru import logger
    from app.services.xianyu.xianyu_async import XianyuAsync
    
    logger.info(f"【内部API】收到Token刷新请求: account_id={account_id}")
    
    # 获取 XianyuAsync 实例
    instance = XianyuAsync.get_instance(account_id)
    
    if not instance:
        raise HTTPException(
            status_code=404,
            detail=f"账号 {account_id} 未启动或不存在"
        )
    
    # 触发 Token 刷新
    try:
        if instance.token_manager:
            # 使用 token_manager 触发刷新
            await instance.token_manager.trigger_refresh()
            logger.info(f"【内部API】Token刷新请求已提交: account_id={account_id}")
            
            return {
                "success": True,
                "code": 200,
                "message": "Token刷新请求已提交",
                "data": {
                    "account_id": account_id
                }
            }
        else:
            raise HTTPException(
                status_code=500,
                detail="Token管理器未初始化"
            )
    except Exception as e:
        logger.error(f"【内部API】Token刷新失败: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Token刷新失败: {str(e)}"
        )


class PasswordLoginRefreshRequest(BaseModel):
    """密码登录刷新请求"""
    trigger_reason: str = "账号已掉线"  # 触发原因


@router.post("/accounts/{account_id}/password-login-refresh")
async def password_login_refresh(account_id: str, request: PasswordLoginRefreshRequest = None):
    """
    触发账号密码登录刷新Cookie（异步，立即返回）
    
    当检测到Session过期时，定时任务可以调用此接口触发密码登录刷新Cookie。
    此接口会在后台启动密码登录任务，立即返回，不等待登录完成。
    
    Args:
        account_id: 账号ID
        request: 请求参数（可选）
        
    Returns:
        操作结果（任务已启动）
    """
    import asyncio
    from loguru import logger
    from app.services.captcha.password_login_state import password_login_state
    
    trigger_reason = request.trigger_reason if request else "账号已掉线"
    logger.info(f"【内部API】收到密码登录刷新请求: account_id={account_id}, 原因={trigger_reason}")
    
    # 检查账号是否正在处理中，防止重复触发
    if not password_login_state.start_processing(account_id):
        # 账号正在处理中，直接返回成功（丢弃请求，不报错）
        logger.info(f"【内部API】账号 {account_id} 正在处理密码登录，丢弃本次请求")
        return {
            "success": True,
            "code": 200,
            "message": "账号正在处理中，本次请求已丢弃",
            "data": {"account_id": account_id, "status": "already_processing"}
        }
    
    # 在后台启动密码登录任务，不等待结果
    asyncio.create_task(_execute_password_login_refresh(account_id, trigger_reason))
    
    logger.info(f"【内部API】密码登录任务已启动: account_id={account_id}")
    return {
        "success": True,
        "code": 200,
        "message": "密码登录任务已启动",
        "data": {"account_id": account_id, "status": "started"}
    }


async def _execute_password_login_refresh(account_id: str, trigger_reason: str):
    """
    后台执行密码登录刷新（异步任务）
    
    Args:
        account_id: 账号ID
        trigger_reason: 触发原因
    """
    from loguru import logger
    from app.services.xianyu.cookie_manager import get_manager
    from app.services.captcha.password_login_state import password_login_state
    
    try:
        # 获取 CookieManager 实例
        manager = get_manager()
        xianyu_live = manager.instances.get(account_id)
        
        if not xianyu_live:
            # 实例不存在，尝试直接执行密码登录（不依赖运行中的实例）
            logger.warning(f"【内部API】账号 {account_id} 实例未运行，尝试独立执行密码登录")
            await _standalone_password_login(account_id, trigger_reason)
            return
        
        # 调用 cookie_token_manager 的密码登录刷新方法
        if hasattr(xianyu_live, 'cookie_token_manager') and xianyu_live.cookie_token_manager:
            refresh_result = await xianyu_live.cookie_token_manager.try_password_login_refresh(trigger_reason)
            
            if refresh_result == "no_credentials":
                logger.warning(f"【内部API】账号 {account_id} 未配置用户名或密码")
            elif refresh_result == True:
                logger.info(f"【内部API】账号 {account_id} 密码登录刷新成功")
            else:
                logger.warning(f"【内部API】账号 {account_id} 密码登录刷新失败")
        else:
            # CookieTokenManager 未初始化，回退到独立执行密码登录
            logger.warning(f"【内部API】账号 {account_id} 的 CookieTokenManager 未初始化，尝试独立执行密码登录")
            await _standalone_password_login(account_id, trigger_reason)
            
    except Exception as e:
        logger.error(f"【内部API】密码登录刷新异常: {e}")
        import traceback
        logger.error(traceback.format_exc())
    finally:
        # 清理密码登录处理状态
        password_login_state.finish_processing(account_id)


async def _standalone_password_login(account_id: str, trigger_reason: str) -> dict:
    """
    独立执行密码登录（不依赖运行中的实例）
    
    当 WebSocket 实例未运行时，直接从数据库获取账号信息并执行密码登录。
    
    Args:
        account_id: 账号ID
        trigger_reason: 触发原因
        
    Returns:
        操作结果字典
    """
    import asyncio
    import time as _time
    from loguru import logger
    from common.db.compat import db_manager
    
    logger.info(f"【内部API】开始独立执行密码登录: account_id={account_id}")
    
    # 记录账号登录日志的辅助函数
    start_ts = _time.time()
    login_username: str | None = None
    # 接口续期失败原因（在接口续期失败后赋值，供后续日志拼接）
    _api_renew_fail_msg: str = ""

    def _record_login_log(
        login_status: str,
        failure_reason: str | None = None,
        error_message: str | None = None,
        updated_cookie_names: str | None = None,
    ) -> None:
        """记录一条账号登录日志（写日志失败不影响主流程）。"""
        try:
            duration_ms = int((_time.time() - start_ts) * 1000)
            # 如果接口续期失败了，在 error_message 前拼接续期失败信息
            final_error_message = error_message
            if _api_renew_fail_msg and error_message:
                final_error_message = f"{_api_renew_fail_msg}，{error_message}"
            db_manager.add_account_login_log(
                cookie_id=account_id,
                login_status=login_status,
                username=login_username,
                trigger_reason=trigger_reason,
                failure_reason=failure_reason,
                error_message=final_error_message,
                updated_cookie_names=updated_cookie_names,
                duration_ms=duration_ms,
            )
        except Exception as log_e:
            logger.warning(f"【内部API】写入账号登录日志失败: {log_e}")

    try:
        # 从数据库获取账号信息
        account_info = await asyncio.to_thread(db_manager.get_cookie_details, account_id)
        
        if not account_info:
            logger.error(f"【内部API】无法获取账号信息: {account_id}")
            _record_login_log("failed", "account_info_missing", "账号不存在")
            return {
                "success": False,
                "code": 404,
                "message": "账号不存在",
                "data": {"account_id": account_id}
            }
        
        login_username = (account_info.get('username') or '') or None

        # ====== 优先尝试接口续期（轻量级，无需浏览器和密码） ======
        cookies_str = account_info.get('cookie_value', '')
        if cookies_str and cookies_str.strip():
            try:
                from common.services.cookie_renew_api_service import cookie_renew_api_service
                logger.info(f"【内部API】账号 {account_id} 先尝试接口续期...")
                # 记录续期前的全量cookies
                logger.info(f"【{account_id}】[续期前全量Cookies] {cookies_str}")
                renew_result = await cookie_renew_api_service.renew(cookies_str, account_id)

                # 不管续期是否成功，有Cookie更新就先写库
                if renew_result.updated_cookie_names:
                    db_manager.update_cookie_account_info(
                        account_id,
                        cookie_value=renew_result.new_cookies_str
                    )
                    logger.info(
                        f"【内部API】账号 {account_id} 接口返回Cookie已更新 "
                        f"{len(renew_result.updated_cookie_names)} 个字段"
                    )

                # 记录续期后的全量cookies（不管成功失败都打印）
                logger.info(f"【{account_id}】[续期后全量Cookies] {renew_result.new_cookies_str or cookies_str}")

                if renew_result.success:
                    renew_method_desc = "接口续期" if renew_result.renew_method == "api" else "浏览器续期"
                    logger.info(f"【内部API】账号 {account_id} {renew_method_desc}成功，跳过密码登录")
                    log_reason = "api_renew_success" if renew_result.renew_method == "api" else "browser_renew_success"
                    _record_login_log(
                        "success",
                        log_reason,
                        f"{renew_method_desc}成功，更新了 {len(renew_result.updated_cookie_names)} 个字段，无需密码登录",
                        updated_cookie_names=",".join(renew_result.updated_cookie_names) if renew_result.updated_cookie_names else None,
                    )
                    return {
                        "success": True,
                        "code": 200,
                        "message": f"{renew_method_desc}成功，更新了 {len(renew_result.updated_cookie_names)} 个字段，无需密码登录",
                        "data": {"account_id": account_id, "method": log_reason}
                    }
                else:
                    logger.info(
                        f"【内部API】账号 {account_id} 续期未成功"
                        f"（{renew_result.api_message}），继续尝试密码登录..."
                    )
            except Exception as renew_exc:
                logger.warning(f"【内部API】账号 {account_id} 续期异常（不影响密码登录）: {renew_exc}")

        # ====== 续期未成功，继续密码登录流程 ======
        _api_renew_fail_msg = "接口续期和浏览器续期均失败"
        username = account_info.get('username', '')
        password = account_info.get('password', '')
        show_browser = account_info.get('show_browser', False)
        
        if not username or not password:
            err_msg = f"{_api_renew_fail_msg}，且未配置用户名或密码，账号已自动禁用"
            logger.warning(f"【内部API】账号 {account_id} 未配置用户名或密码")
            # 自动禁用账号
            try:
                db_manager.disable_account(account_id, reason=f"{trigger_reason}且未配置密码，自动禁用")
                logger.warning(f"【内部API】账号 {account_id} 已自动禁用")
            except Exception as disable_e:
                logger.error(f"【内部API】自动禁用账号失败: {disable_e}")
            
            _record_login_log("no_credentials", "no_credentials", err_msg)
            return {
                "success": False,
                "code": 400,
                "message": "未配置用户名或密码，账号已自动禁用",
                "data": {"account_id": account_id, "reason": "no_credentials"}
            }
        
        # 使用 Playwright 执行密码登录
        from app.services.captcha.xianyu_slider_stealth import XianyuSliderStealth
        
        browser_mode = "有头" if show_browser else "无头"
        logger.info(f"【内部API】使用{browser_mode}浏览器进行密码登录: {username}")
        
        def _do_login():
            slider = XianyuSliderStealth(
                user_id=account_id,
                enable_learning=False,
                headless=not show_browser
            )
            try:
                return slider.login_with_password_playwright(
                    account=username,
                    password=password,
                    show_browser=show_browser
                )
            finally:
                try:
                    slider.close()
                except Exception:
                    pass
        
        # 密码登录驱动浏览器，走浏览器任务专用线程池，避免占用默认线程池拖垮 aiohttp
        from app.services.captcha.concurrency import run_browser_task
        result = await run_browser_task(_do_login)
        
        if result:
            # 登录成功，更新数据库中的Cookie
            new_cookies_str = '; '.join([f"{k}={v}" for k, v in result.items()])
            # 记录密码登录获取到的新cookies
            logger.info(f"【{account_id}】[密码登录获取的新Cookies] {new_cookies_str}")
            
            success = db_manager.update_cookie_account_info(
                account_id,
                cookie_value=new_cookies_str
            )
            
            if success:
                logger.info(f"【内部API】账号 {account_id} 密码登录成功，Cookie已更新到数据库")
                
                # 清除Token缓存
                try:
                    from common.db.session import async_session_maker
                    from sqlalchemy import text
                    unb = result.get('unb', '')
                    if unb:
                        invalidation = await mark_token_cache_expired(
                            token_user_id=unb,
                            invalidate_valid_cache=True,
                        )
                        logger.info(
                            f"【内部API】{invalidation.message}: user_id={unb}"
                        )
                except Exception as cache_e:
                    logger.warning(f"【内部API】清除Token缓存失败: {cache_e}")
                
                _record_login_log("success", None, "密码登录成功，Cookie已更新")
                return {
                    "success": True,
                    "code": 200,
                    "message": "密码登录成功，Cookie已更新",
                    "data": {"account_id": account_id, "cookie_count": len(result)}
                }
            else:
                logger.error(f"【内部API】账号 {account_id} 登录成功但更新数据库失败")
                _record_login_log("failed", "cookie_update_failed", "密码登录成功但更新数据库失败")
                return {
                    "success": False,
                    "code": 500,
                    "message": "登录成功但更新数据库失败",
                    "data": {"account_id": account_id}
                }
        else:
            logger.warning(f"【内部API】账号 {account_id} 密码登录失败")
            _record_login_log("failed", "login_no_cookie_returned", "密码登录失败，未获取到Cookie")
            return {
                "success": False,
                "code": 500,
                "message": "密码登录失败，未获取到Cookie",
                "data": {"account_id": account_id}
            }
            
    except Exception as e:
        error_msg = str(e)
        logger.error(f"【内部API】独立密码登录异常: {error_msg}")
        
        # ============== baxia-punish 风控图形滑块特殊处理 ==============
        try:
            from common.services.captcha.xianyu_slider_stealth import BaxiaPunishCaptchaException
            _is_baxia_punish = isinstance(e, BaxiaPunishCaptchaException)
        except Exception:
            _is_baxia_punish = False
        
        if _is_baxia_punish:
            logger.warning(
                f"【内部API】账号 {account_id} 触发风控图形滑块验证，账号本身正常，"
                f"仅设置 5 小时冷却（不禁用账号）：{error_msg}"
            )
            try:
                from common.utils.cookie_refresh import _password_error_cooldown
                import time as _time2
                _password_error_cooldown[account_id] = _time2.time()
            except Exception as cooldown_e:
                logger.warning(f"【内部API】写入风控冷却失败: {cooldown_e}")
            _record_login_log("failed", "baxia_punish_captcha", error_msg)
            return {
                "success": False,
                "code": 429,
                "message": (
                    f"触发闲鱼风控图形验证（如\"找两个松鼠\"），账号正常但暂时无法自动登录，"
                    f"已暂停 5 小时。请稍后重试或手动登录。"
                ),
                "data": {
                    "account_id": account_id,
                    "reason": "baxia_punish_captcha",
                    "cooldown_hours": 5,
                }
            }
        # ============== baxia-punish 处理结束 ==============
        
        # 检测账密错误，禁用账号
        is_bad_credentials = (
            '账密错误' in error_msg
            or '账号密码错误' in error_msg
            or '用户名或密码错误' in error_msg
        )
        if is_bad_credentials:
            disable_reason = error_msg if error_msg else "账号密码错误"
            try:
                db_manager.disable_account(account_id, reason=disable_reason)
                logger.warning(f"【内部API】检测到账密错误，账号 {account_id} 已自动禁用，原因: {disable_reason}")
            except Exception as disable_e:
                logger.error(f"【内部API】禁用账号失败: {disable_e}")
        
        _record_login_log(
            "failed",
            "bad_credentials" if is_bad_credentials else "exception",
            error_msg,
        )
        return {
            "success": False,
            "code": 500,
            "message": f"密码登录异常: {error_msg}",
            "data": {"account_id": account_id}
        }


@router.post("/accounts/{account_id}/create-chat")
async def create_chat(account_id: str, request: CreateChatRequest):
    """
    创建（或获取）单聊会话接口
    
    通过账号的活跃 WebSocket 连接向闲鱼发送 LWP 消息，
    等待服务端响应并返回会话ID（chat_id）。
    
    服务端按 (pairFirst, pairSecond, bizType) 幂等生成 cid，
    已存在的会话会直接返回现有 cid，不会重复创建。
    
    场景：订单手动发货时，如果订单缺少 chat_id，需要先创建会话再发货。
    
    Args:
        account_id: 账号ID
        request: 请求参数（买家ID、商品ID）
    
    Returns:
        操作结果，data.chat_id 为会话ID
    """
    try:
        from app.services.xianyu.cookie_manager import get_manager
        from loguru import logger
        
        logger.info(
            f"【内部API】收到创建会话请求: account_id={account_id}, "
            f"buyer_id={request.buyer_id}, item_id={request.item_id}"
        )
        
        if not request.buyer_id:
            return {
                "success": False,
                "code": 400,
                "message": "买家ID不能为空",
                "data": None
            }
        if not request.item_id:
            return {
                "success": False,
                "code": 400,
                "message": "商品ID不能为空",
                "data": None
            }
        
        # 获取 XianyuAsync 实例
        manager = get_manager()
        xianyu_live = manager.instances.get(account_id)
        
        if not xianyu_live:
            return {
                "success": False,
                "code": 404,
                "message": f"账号 {account_id} 未启动或不存在，请先启动账号",
                "data": None
            }
        
        # 检查 WebSocket 连接状态
        ws = xianyu_live.connection_manager.ws if xianyu_live.connection_manager else None
        if ws is None:
            return {
                "success": False,
                "code": 503,
                "message": f"账号 {account_id} 的 WebSocket 未连接，请等待连接建立或重启账号",
                "data": None
            }
        
        # 调用创建会话
        try:
            chat_id = await xianyu_live.create_chat_conversation(
                to_user_id=request.buyer_id,
                item_id=request.item_id,
            )
        except ConnectionError as ce:
            return {
                "success": False,
                "code": 503,
                "message": str(ce),
                "data": None
            }
        except TimeoutError as te:
            return {
                "success": False,
                "code": 504,
                "message": str(te),
                "data": None
            }
        except ValueError as ve:
            return {
                "success": False,
                "code": 500,
                "message": f"创建会话响应异常: {ve}",
                "data": None
            }
        
        logger.info(
            f"【内部API】创建会话成功: account_id={account_id}, "
            f"buyer_id={request.buyer_id}, chat_id={chat_id}"
        )
        return {
            "success": True,
            "code": 200,
            "message": "创建会话成功",
            "data": {
                "account_id": account_id,
                "buyer_id": request.buyer_id,
                "item_id": request.item_id,
                "chat_id": chat_id,
            }
        }
    except Exception as e:
        from loguru import logger
        import traceback
        logger.error(f"【内部API】创建会话异常: {e}")
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "code": 500,
            "message": f"创建会话异常: {str(e)}",
            "data": None
        }


@router.post("/system/self-restart")
async def system_self_restart():
    """
    重启本服务（消息服务 / websocket）

    由 backend-web 的系统管理接口调用。自动识别运行环境：
    - docker：本进程延迟自杀退出，容器 restart 策略自动拉起
    - dev/frozen：派生脱离父进程的协调子进程，杀端口后重新拉起

    先返回成功响应，再在后台触发重启。
    """
    from common.utils.service_restart import restart_service

    result = restart_service("websocket")
    return {
        "success": bool(result.get("success")),
        "code": 200 if result.get("success") else 500,
        "message": result.get("message") or "",
        "data": {"mode": result.get("mode")},
    }
