"""
Token 获取接口方式（网页 / 远程接口）公共模块。

功能：
1. 定义 Token 获取接口方式及其 mtop 接口名
2. 按账号所属用户优先选择个人远程配置，否则读取系统方式
3. 提供异步 / 同步两种实时读取入口

说明：
    设置项每次使用时实时查库，确保运行中的 WebSocket / 定时任务无需重启即可生效，
    与 ``captcha.local_slider_disabled`` 的实时开关口径保持一致。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common.db.compat import db_manager
from common.db.retry import with_db_retry
from common.db.session import async_session_maker
from common.models.system_setting import SystemSetting
from common.services.remote_token_api import RemoteTokenSettings, query_remote_token_settings

# 系统设置键名
TOKEN_API_MODE_SETTING_KEY = "token.api_mode"

# 网页接口
TOKEN_API_MODE_WEB = "web"
# 远程接口
TOKEN_API_MODE_REMOTE = "remote"

# 合法的接口方式集合
TOKEN_API_MODES = (TOKEN_API_MODE_WEB, TOKEN_API_MODE_REMOTE)

# 默认接口方式：网页接口
DEFAULT_TOKEN_API_MODE = TOKEN_API_MODE_WEB

# 接口方式 -> mtop 接口名
TOKEN_API_NAMES = {
    TOKEN_API_MODE_WEB: "mtop.taobao.idlemessage.pc.login.token",
}

# 接口方式 -> 中文名称，用于日志与提示
TOKEN_API_MODE_LABELS = {
    TOKEN_API_MODE_WEB: "网页接口",
    TOKEN_API_MODE_REMOTE: "远程接口（直接调用）",
}


def normalize_token_api_mode(value: object) -> str:
    """把任意输入归一化为合法的接口方式。

    Args:
        value: 待归一化的值（通常来自数据库或接口入参）
    Returns:
        合法的接口方式，非法值一律回落到默认的网页接口
    """
    mode = str(value or "").strip().lower()
    return mode if mode in TOKEN_API_MODES else DEFAULT_TOKEN_API_MODE


def get_token_api_name(mode: object) -> str:
    """取接口方式对应的 mtop 接口名。

    Args:
        mode: 接口方式
    Returns:
        mtop 接口名
    """
    normalized_mode = normalize_token_api_mode(mode)
    if normalized_mode not in TOKEN_API_NAMES:
        raise ValueError("远程接口没有对应的 mtop 接口名")
    return TOKEN_API_NAMES[normalized_mode]


def get_token_api_mode_label(mode: object) -> str:
    """取接口方式的中文名称，用于日志与用户提示。

    Args:
        mode: 接口方式
    Returns:
        中文名称
    """
    return TOKEN_API_MODE_LABELS[normalize_token_api_mode(mode)]


@dataclass(frozen=True, slots=True)
class TokenApiConfig:
    """本轮 Token 请求选定的接口方式和远程配置，重试时一起复用。"""

    mode: str
    remote_settings: RemoteTokenSettings = field(repr=False)


async def _query_token_api_config(
    account_id: str,
    session_maker: async_sessionmaker[AsyncSession],
    *,
    require_personal: bool = False,
) -> TokenApiConfig:
    """按账号查询本轮使用的整组配置。账号个人设置存在时不读取系统模式。

    Args:
        account_id: 闲鱼账号标识，空值表示只读取系统设置。
        session_maker: 当前运行环境的数据库会话工厂。
        require_personal: 上游已选中个人配置，找不到时停止请求。
    Returns:
        选定的请求配置；缺项仍保留原始配置来源，由请求层明确报错。
    """
    remote_settings = await query_remote_token_settings(account_id, session_maker, require_personal=require_personal)
    if remote_settings.is_personal:
        return TokenApiConfig(TOKEN_API_MODE_REMOTE, remote_settings)
    async with session_maker() as session:
        value = (await session.execute(
            select(SystemSetting.value).where(SystemSetting.key == TOKEN_API_MODE_SETTING_KEY).limit(1)
        )).scalar_one_or_none()
    return TokenApiConfig(normalize_token_api_mode(value), remote_settings)


@with_db_retry(max_retries=2, initial_delay=0.5)
async def load_token_api_config(account_id: str, *, require_personal: bool = False) -> TokenApiConfig:
    """按账号读取本轮取 Token 配置；查询失败时抛出异常。

    Args:
        account_id: 闲鱼账号标识。
        require_personal: 是否要求沿用上游已选定的个人配置来源。
    Returns:
        优先采用个人设置的请求配置。
    """
    return await _query_token_api_config(
        str(account_id or "").strip(), async_session_maker, require_personal=require_personal
    )


def load_token_api_config_sync(account_id: str) -> TokenApiConfig:
    """在同步工作线程读取同一规则下的配置。

    Args:
        account_id: 闲鱼账号标识；空值表示没有个人配置上下文。
    Returns:
        选定的请求配置。账号配置查询失败时停止请求。
    """
    account_id = str(account_id or "").strip()
    config = db_manager._run_async(partial(_query_token_api_config, account_id))
    if config is not None:
        return config
    if account_id:
        raise RuntimeError("Token获取方式读取失败，已停止本次请求")
    logger.warning("无账号上下文且系统Token获取方式读取失败，本次使用默认网页接口")
    return TokenApiConfig(DEFAULT_TOKEN_API_MODE, RemoteTokenSettings(url="", secret_key=""))
