"""
IM Token 续期定时任务。

功能：
1. 查询启用账号中未来 1 小时内到期且无处理中风控日志的 Token 缓存
2. 使用缓存表已有 Device ID 请求最新 Token
3. 接口下发的 Set-Cookie（如新 _m_h5_tk）合并写回账号，令牌过期时重试一次
4. 命中“挤爆了”等风控响应时调用 WebSocket 滑块，合并新 Cookie 后重试获取 Token
5. 仅更新 Token 和续期到期日，不修改原到期日
6. 支持调度循环和管理界面手动执行
"""
from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import aiohttp
from loguru import logger
from sqlalchemy import exists, or_, select

from app.core.config import get_settings
from app.services.scheduler.token_captcha_renewal import (
    solve_token_captcha_and_merge_cookies,
)
from common.db.session import async_session_maker
from common.models.risk_control_log import XYRiskControlLog
from common.models.scheduled_token_renewal_log import ScheduledTokenRenewalLog
from common.models.token_cache import TokenCache
from common.models.xy_account import XYAccount
from common.services.account_cookie_service import merge_account_cookie_fields
from common.services.captcha.token_response import (
    is_token_captcha_required,
    is_token_expired_response,
)
from common.services.im_token_api import (
    extract_im_access_token,
    request_configured_im_token,
)
from common.services.token_api_mode import (
    get_token_api_mode_label,
    load_token_api_config,
)
from common.services.token_renewal_cache_service import (
    get_reusable_token_cache,
    get_token_renewal_cutoff,
    write_renewed_token_cache,
)
from common.services.token_request_lock import (
    TokenRequestLockError,
    token_request_lock,
)
from common.utils.time_utils import get_beijing_now_naive

TOKEN_RENEWAL_MAX_CONCURRENCY = 5

@dataclass(frozen=True, slots=True)
class TokenRenewalCandidate:
    """一次 Token 续期请求所需的数据库快照。"""

    cache_id: int
    account_row_id: int
    user_id: str
    account_id: str
    cookies_str: str
    device_id: str


@dataclass(frozen=True, slots=True)
class TokenRenewalResult:
    """单个账号的 Token 续期结果。"""

    candidate: TokenRenewalCandidate
    success: bool
    message: str
    renew_expire_at: datetime | None = None


class TokenRenewalTask:
    """为未来 1 小时内到期的 Token 缓存预取下一枚 Token。"""

    def __init__(self, max_concurrency: int = TOKEN_RENEWAL_MAX_CONCURRENCY):
        """初始化 Token 续期任务。

        Args:
            max_concurrency: 单轮请求闲鱼 Token API 的最大并发数。
        """
        self.task_name = "Token续期任务"
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._execution_lock = asyncio.Lock()

    async def execute(self) -> int:
        """执行一轮 Token 续期。

        Returns:
            本轮成功写入续期 Token 的缓存条数。
        """
        async with self._execution_lock:
            candidates = await self._load_candidates()
            if not candidates:
                return 0

            batch_id = str(uuid.uuid4())
            raw_results = await asyncio.gather(
                *(self._renew_candidate(candidate) for candidate in candidates),
                return_exceptions=True,
            )
            results: list[TokenRenewalResult] = []
            for candidate, result in zip(candidates, raw_results):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, BaseException):
                    message = f"未预期异常：{type(result).__name__}: {result}"
                    logger.error(
                        f"【{self.task_name}】【{candidate.account_id}】{message}"
                    )
                    results.append(self._failed_result(candidate, message))
                else:
                    results.append(result)

            await self._save_results(batch_id, results)
            renewed_count = sum(1 for result in results if result.success)
            logger.info(
                f"【{self.task_name}】执行完成: 批次={batch_id}, 候选={len(candidates)}, "
                f"成功={renewed_count}, 失败或已被其他流程更新={len(candidates) - renewed_count}"
            )
            return renewed_count

    @staticmethod
    def _failed_result(
        candidate: TokenRenewalCandidate,
        message: str,
    ) -> TokenRenewalResult:
        """构造失败结果，统一限制入库说明长度。"""
        return TokenRenewalResult(
            candidate=candidate,
            success=False,
            message=message[:500],
        )

    async def _save_results(
        self,
        batch_id: str,
        results: list[TokenRenewalResult],
    ) -> None:
        """将一轮 Token 续期结果按批次写入数据库。"""
        async with async_session_maker() as session:
            try:
                session.add_all(
                    [
                        ScheduledTokenRenewalLog(
                            batch_id=batch_id,
                            account_id=result.candidate.account_id,
                            token_user_id=result.candidate.user_id,
                            status="success" if result.success else "failed",
                            renew_expire_at=result.renew_expire_at,
                            error_message=result.message[:500],
                        )
                        for result in results
                    ]
                )
                await session.commit()
            except Exception as exc:  # noqa: BLE001 - 单账号模式读取失败需转为任务失败结果，不能中断批次。
                await session.rollback()
                logger.error(
                    f"【{self.task_name}】批次日志写入失败: batch_id={batch_id}, "
                    f"error={type(exc).__name__}: {exc}"
                )

    async def _load_candidates(self) -> list[TokenRenewalCandidate]:
        """查询未来 1 小时内到期且无处理中风控日志的账号。"""
        now = get_beijing_now_naive()
        renewal_cutoff = get_token_renewal_cutoff(now)
        processing_risk_exists = exists(
            select(XYRiskControlLog.id).where(
                XYRiskControlLog.account_identifier == XYAccount.account_id,
                XYRiskControlLog.processing_status == "processing",
            )
        ).correlate(XYAccount)

        async with async_session_maker() as session:
            rows = (
                await session.execute(
                    select(
                        TokenCache.id.label("cache_id"),
                        TokenCache.user_id,
                        TokenCache.device_id,
                        XYAccount.id.label("account_row_id"),
                        XYAccount.account_id,
                        XYAccount.cookie.label("cookies_str"),
                    )
                    .join(XYAccount, XYAccount.unb == TokenCache.user_id)
                    .where(
                        XYAccount.status == "active",
                        TokenCache.expire_at <= renewal_cutoff,
                        or_(
                            TokenCache.renew_expire_at.is_(None),
                            TokenCache.renew_expire_at <= renewal_cutoff,
                        ),
                        ~processing_risk_exists,
                    )
                    .order_by(XYAccount.id.asc())
                )
            ).all()

        # 历史数据可能存在多个账号行使用同一 unb；每个缓存键一轮只请求一次。
        candidates_by_user: dict[str, TokenRenewalCandidate] = {}
        for row in rows:
            if not row.user_id or not row.device_id or not row.cookies_str:
                logger.warning(
                    f"【{self.task_name}】跳过缺少必要数据的账号: "
                    f"account_id={row.account_id}, user_id={row.user_id or '空'}"
                )
                continue
            candidates_by_user.setdefault(
                row.user_id,
                TokenRenewalCandidate(
                    cache_id=row.cache_id,
                    account_row_id=row.account_row_id,
                    user_id=row.user_id,
                    account_id=row.account_id,
                    cookies_str=row.cookies_str,
                    device_id=row.device_id,
                ),
            )
        return list(candidates_by_user.values())

    @staticmethod
    def _is_token_expired_response(response_json: Any) -> bool:
        """判断接口响应是否为 mtop 令牌过期（_m_h5_tk 失效）。"""
        return is_token_expired_response(response_json)

    @staticmethod
    def _is_captcha_required_response(response_json: Any) -> bool:
        """判断 Token 响应是否触发风控滑块。"""
        return is_token_captcha_required(response_json)

    async def _merge_response_cookies(
        self,
        candidate: TokenRenewalCandidate,
        cookies_str: str,
        response_cookies: dict[str, str],
    ) -> str | None:
        """将接口下发的 Set-Cookie 合并进账号 Cookie 并写回数据库。

        未下发新 Cookie 时原样返回；写入失败返回 ``None``。
        """
        if not response_cookies:
            return cookies_str

        merged_cookies_str = await merge_account_cookie_fields(
            candidate.account_row_id,
            candidate.account_id,
            response_cookies,
        )
        if merged_cookies_str:
            logger.info(
                f"【{self.task_name}】【{candidate.account_id}】已合并接口下发Cookie并写回数据库"
            )
        else:
            logger.error(
                f"【{self.task_name}】【{candidate.account_id}】接口下发Cookie合并写回失败，"
                "停止本次Token续期"
            )
        return merged_cookies_str

    async def _renew_candidate(
        self,
        candidate: TokenRenewalCandidate,
    ) -> TokenRenewalResult:
        """串行续期单个账号，并在持锁后复查数据库缓存。

        Args:
            candidate: 本轮扫描得到的 Token 续期候选。
        Returns:
            已被其他流程续期时直接返回成功，否则返回本次续期结果。
        """
        try:
            async with token_request_lock(candidate.user_id):
                cache_lookup = await get_reusable_token_cache(
                    token_user_id=candidate.user_id,
                    cache_id=candidate.cache_id,
                    valid_after=get_token_renewal_cutoff(),
                )
                if not cache_lookup.success:
                    message = f"{cache_lookup.message}，本次未调用Token接口"
                    logger.error(
                        f"【{self.task_name}】【{candidate.account_id}】{message}"
                    )
                    return self._failed_result(candidate, message)
                if cache_lookup.reusable:
                    message = f"{cache_lookup.message}，本次未调用Token接口"
                    logger.info(
                        f"【{self.task_name}】【{candidate.account_id}】{message}"
                    )
                    return TokenRenewalResult(
                        candidate=candidate,
                        success=True,
                        message=message,
                        renew_expire_at=cache_lookup.effective_expire_at,
                    )
                return await self._renew_candidate_with_lock(candidate)
        except TokenRequestLockError as exc:
            message = str(exc)
            logger.error(
                f"【{self.task_name}】【{candidate.account_id}】{message}"
            )
            return self._failed_result(candidate, message)

    async def _renew_candidate_with_lock(
        self,
        candidate: TokenRenewalCandidate,
    ) -> TokenRenewalResult:
        """请求并条件写入单个账号的续期 Token。

        接口可能先返回令牌过期并下发新 _m_h5_tk（Set-Cookie），此时合并
        Cookie 后重试一次，与 WebSocket 侧 Token 刷新的处理口径一致。
        """
        async with self._semaphore:
            cookies_str = candidate.cookies_str
            result = None
            token_expired_retries = 0
            captcha_retries = 0
            failure_message: str | None = None
            # 每次按账号所属用户优先选择个人远程配置，个人配置异常不得回退系统级。
            try:
                config = await load_token_api_config(candidate.account_id)
            except Exception as exc:
                message = f"Token获取方式读取失败：{type(exc).__name__}: {exc}"
                logger.opt(exception=exc).error(
                    "【{}】【{}】{}",
                    self.task_name,
                    candidate.account_id,
                    message,
                )
                return self._failed_result(candidate, message)
            logger.info(
                f"【{self.task_name}】【{candidate.account_id}】Token续期使用"
                f"{get_token_api_mode_label(config.mode)}，来源={config.remote_settings.source}"
            )
            while True:
                try:
                    result = await request_configured_im_token(
                        cookies_str,
                        candidate.device_id,
                        config=config,
                        log_tag=candidate.account_id,
                    )
                except TimeoutError:
                    logger.error(f"【{self.task_name}】【{candidate.account_id}】请求超时")
                    return self._failed_result(candidate, "Token接口请求超时")
                except aiohttp.ClientError as exc:
                    message = f"Token接口网络错误：{type(exc).__name__}: {exc}"
                    logger.error(
                        f"【{self.task_name}】【{candidate.account_id}】网络错误: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    return self._failed_result(candidate, message)
                except Exception as exc:
                    message = f"Token接口请求异常：{type(exc).__name__}: {exc}"
                    logger.error(
                        f"【{self.task_name}】【{candidate.account_id}】请求异常: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    return self._failed_result(candidate, message)

                # 无论成功失败，接口下发的 Cookie（如新 _m_h5_tk）都要合并写回
                merged_response_cookies = await self._merge_response_cookies(
                    candidate, cookies_str, result.response_cookies
                )
                if merged_response_cookies is None:
                    return self._failed_result(candidate, "接口下发Cookie合并写回失败")
                cookies_str = merged_response_cookies

                # 与 WebSocket refresh_token 保持一致：成功 Token 优先，其次滑块，
                # 最后才处理单纯的 _m_h5_tk 令牌过期。
                if extract_im_access_token(result.response_json):
                    break

                if self._is_captcha_required_response(result.response_json):
                    if captcha_retries >= 1:
                        failure_message = "滑块验证重试已达上限"
                        logger.error(
                            f"【{self.task_name}】【{candidate.account_id}】滑块重试已达上限"
                        )
                        break
                    captcha_retries += 1
                    captcha_result = await solve_token_captcha_and_merge_cookies(
                        task_name=self.task_name,
                        websocket_service_url=get_settings().websocket_service_url,
                        account_id=candidate.account_id,
                        account_row_id=candidate.account_row_id,
                        cache_id=candidate.cache_id,
                        token_user_id=candidate.user_id,
                        device_id=candidate.device_id,
                        cookies_str=cookies_str,
                        response_json=result.response_json,
                        require_personal_token_config=config.remote_settings.is_personal,
                    )
                    if captcha_result.cache_saved:
                        return TokenRenewalResult(
                            candidate=candidate,
                            success=True,
                            message=captcha_result.cache_message or "续期成功",
                            renew_expire_at=captcha_result.renew_expire_at,
                        )
                    if not captcha_result.cookies_str:
                        return self._failed_result(
                            candidate,
                            captcha_result.failure_message or "滑块验证或Cookie合并写回失败",
                        )
                    cookies_str = captcha_result.cookies_str
                    continue

                if self._is_token_expired_response(result.response_json):
                    if token_expired_retries >= 1:
                        failure_message = "令牌过期重试已达上限"
                        logger.error(
                            f"【{self.task_name}】【{candidate.account_id}】令牌过期重试已达上限"
                        )
                        break
                    token_expired_retries += 1
                    logger.warning(
                        f"【{self.task_name}】【{candidate.account_id}】检测到令牌过期，"
                        "使用新Cookie重试一次"
                    )
                    await asyncio.sleep(0.5)
                    continue
                break

            new_token = extract_im_access_token(result.response_json)
            if not new_token:
                response_text = json.dumps(result.response_json, ensure_ascii=False)[:500]
                logger.warning(
                    f"【{self.task_name}】【{candidate.account_id}】续期未成功: "
                    f"status={result.status_code}, response={response_text}"
                )
                failure_message = failure_message or result.remote_failure_message
                if not failure_message:
                    response_ret = result.response_json.get("ret") if isinstance(result.response_json, dict) else None
                    ret_text = json.dumps(response_ret, ensure_ascii=False)[:300]
                    failure_message = (
                        f"Token接口返回失败（HTTP {result.status_code}）"
                        f"：{ret_text or '未返回错误说明'}"
                    )
                return self._failed_result(candidate, failure_message)

            cache_write = await write_renewed_token_cache(
                cache_id=candidate.cache_id,
                token_user_id=candidate.user_id,
                device_id=result.device_id or candidate.device_id,
                token=new_token,
            )
            if not cache_write.success:
                logger.error(
                    f"【{self.task_name}】【{candidate.account_id}】{cache_write.message}"
                )
                return self._failed_result(candidate, cache_write.message)

            logger.info(
                f"【{self.task_name}】【{candidate.account_id}】续期成功: "
                f"续期到期日={cache_write.renew_expire_at:%Y-%m-%d %H:%M:%S}, "
                f"TTL={cache_write.ttl_hours:.1f}小时"
            )
            return TokenRenewalResult(
                candidate=candidate,
                success=True,
                message=cache_write.message,
                renew_expire_at=cache_write.renew_expire_at,
            )

token_renewal_task_service = TokenRenewalTask()
