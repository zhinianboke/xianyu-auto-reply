from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from common.services.ai_pre_reply_settings import (
    DEFAULT_AI_PRE_REPLY_COOLDOWN_MINUTES,
    DEFAULT_AI_PRE_REPLY_TEXT,
)


class AIReplySettings(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    
    ai_enabled: bool = False
    provider_type: str = "openai_compatible"
    model_name: str = "qwen-plus"
    api_key: str = ""
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    max_discount_percent: int = 10
    max_discount_amount: int = 100
    max_bargain_rounds: int = 3
    custom_prompts: str = ""
    ai_time_range_start: str = ""
    ai_time_range_end: str = ""
    manual_reply_ai_pause_enabled: bool = False
    manual_reply_ai_pause_minutes: int = Field(default=10, ge=1, le=1440)
    ai_pre_reply_enabled: bool = False
    ai_pre_reply_text: str = DEFAULT_AI_PRE_REPLY_TEXT
    ai_pre_reply_cooldown_minutes: int = DEFAULT_AI_PRE_REPLY_COOLDOWN_MINUTES


class AIReplySettingsUpdate(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    ai_enabled: bool | None = None
    provider_type: str | None = None
    model_name: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    max_discount_percent: int | None = None
    max_discount_amount: int | None = None
    max_bargain_rounds: int | None = None
    custom_prompts: str | None = None
    enabled: bool | None = None
    ai_time_range_start: str | None = None
    ai_time_range_end: str | None = None
    manual_reply_ai_pause_enabled: bool | None = None
    # 不在更新入参上限制取值范围：前端清空输入会传 0，若在此用 ge/le 校验会触发
    # FastAPI 422（非统一 200 格式）。取值范围统一由 service 层 clamp 到 1-1440。
    manual_reply_ai_pause_minutes: int | None = None
    ai_pre_reply_enabled: bool | None = None
    ai_pre_reply_text: str | None = None
    ai_pre_reply_cooldown_minutes: int | None = Field(default=None, strict=True)


class AIModelListRequest(BaseModel):
    provider_type: str = "openai_compatible"
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    api_key: str = ""
