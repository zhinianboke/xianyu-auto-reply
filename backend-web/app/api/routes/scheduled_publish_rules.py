"""
商品定时发布规则接口。

功能：
1. 新建规则；
2. 修改规则；
3. 按规则名称分页查询；
4. 查询新建规则所需的账号和素材选项；
5. 分页查询规则的发布记录和触发记录；
6. 单条或批量软删除规则及触发记录。
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user, get_db_session
from app.services.scheduled_publish_record_service import (
    ScheduledPublishRecordService,
)
from app.services.scheduled_publish_rule_access import (
    ScheduledPublishRuleValidationError,
)
from app.services.scheduled_publish_rule_delete_service import (
    ScheduledPublishRuleDeleteService,
)
from app.services.scheduled_publish_rule_service import ScheduledPublishRuleService
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.auth_scope import resolve_owner_scope

router = APIRouter(prefix="/product-publish/scheduled-rules", tags=["商品定时发布"])


class ScheduledPublishRuleCreateRequest(BaseModel):
    """新建定时发布规则请求。"""

    rule_name: str = Field(..., min_length=1, max_length=120)
    account_ids: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        ...,
        min_length=1,
        max_length=5000,
    )
    material_ids: list[Annotated[int, Field(gt=0)]] = Field(
        ...,
        min_length=1,
        max_length=2000,
    )
    # 时间格式由 service 统一校验、规范化，并返回具体中文业务错误。
    trigger_start_time: str = Field(
        ..., max_length=32, description="每日触发开始时间，HH:MM，兼容 HH:MM:00"
    )
    trigger_end_time: str = Field(
        ..., max_length=32, description="每日触发结束时间，HH:MM，兼容 HH:MM:00"
    )
    interval_min_minutes: int = Field(..., ge=1, le=43200)
    interval_max_minutes: int = Field(..., ge=1, le=43200)


class ScheduledPublishDeleteRequest(BaseModel):
    """定时发布规则或触发记录的单条、批量软删除请求。"""

    ids: list[Annotated[int, Field(gt=0)]] = Field(..., min_length=1, max_length=500)


@router.get("/options", response_model=ApiResponse)
async def list_scheduled_publish_options(
    rule_id: int | None = Query(None, ge=1, description="修改规则的ID，新建时不传"),
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """新建时查询本人资源，修改时查询可访问规则所属用户的资源。"""
    owner_id, _ = resolve_owner_scope(current_user)
    try:
        data = await ScheduledPublishRuleService(session).list_options(
            current_user.id if rule_id is None else owner_id, rule_id
        )
    except ScheduledPublishRuleValidationError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc), data=None)
    return ApiResponse(success=True, message="选项查询成功", data=data)


@router.get("", response_model=ApiResponse)
async def list_scheduled_publish_rules(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, description="每页条数"),
    keyword: str | None = Query(None, max_length=120, description="规则名称关键词"),
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """分页查询定时发布规则，管理员可查看全部，其他用户仅查看本人规则。"""
    owner_id, _ = resolve_owner_scope(current_user)
    data = await ScheduledPublishRuleService(session).list_rules(
        owner_id=owner_id,
        page=page,
        page_size=page_size,
        keyword=keyword,
    )
    return ApiResponse(success=True, message="定时发布规则查询成功", data=data)


@router.post("", response_model=ApiResponse)
async def create_scheduled_publish_rule(
    request: ScheduledPublishRuleCreateRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """保存当前用户的新定时发布规则。"""
    try:
        rule = await ScheduledPublishRuleService(session).create(
            current_user.id,
            request.model_dump(),
        )
    except ScheduledPublishRuleValidationError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc), data=None)
    return ApiResponse(
        success=True,
        message="定时发布规则创建成功",
        data={"id": rule.id},
    )


@router.post("/batch-delete", response_model=ApiResponse)
async def delete_scheduled_publish_rules(
    request: ScheduledPublishDeleteRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """软删除所选规则；管理员可删除全部用户规则，其他用户仅限本人。"""
    owner_id, _ = resolve_owner_scope(current_user)
    try:
        data = await ScheduledPublishRuleDeleteService(session).delete_rules(owner_id, request.ids)
    except ScheduledPublishRuleValidationError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc), data=None)
    return ApiResponse(success=True, message=f"成功删除 {data['success_count']} 条定时发布规则", data=data)


@router.put("/{rule_id}", response_model=ApiResponse)
async def update_scheduled_publish_rule(
    rule_id: int,
    request: ScheduledPublishRuleCreateRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """修改作用域内的定时发布规则，管理员可修改其他用户规则。"""
    owner_id, _ = resolve_owner_scope(current_user)
    try:
        rule = await ScheduledPublishRuleService(session).update(
            owner_id,
            rule_id,
            request.model_dump(),
        )
    except ScheduledPublishRuleValidationError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc), data=None)
    return ApiResponse(
        success=True,
        message="定时发布规则修改成功",
        data={"id": rule.id},
    )


@router.get("/{rule_id}/publish-records", response_model=ApiResponse)
async def list_scheduled_publish_records(
    rule_id: int,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, description="每页条数"),
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """分页查询指定规则的发布记录。"""
    owner_id, _ = resolve_owner_scope(current_user)
    try:
        data = await ScheduledPublishRecordService(session).list_publish_records(
            owner_id, rule_id, page, page_size
        )
    except ScheduledPublishRuleValidationError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc), data=None)
    return ApiResponse(success=True, message="定时发布记录查询成功", data=data)


@router.get("/{rule_id}/trigger-records", response_model=ApiResponse)
async def list_scheduled_publish_trigger_records(
    rule_id: int,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, description="每页条数"),
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """分页查询指定规则的触发记录。"""
    owner_id, _ = resolve_owner_scope(current_user)
    try:
        data = await ScheduledPublishRecordService(session).list_trigger_records(
            owner_id, rule_id, page, page_size
        )
    except ScheduledPublishRuleValidationError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc), data=None)
    return ApiResponse(success=True, message="定时发布触发记录查询成功", data=data)


@router.post("/{rule_id}/trigger-records/batch-delete", response_model=ApiResponse)
async def delete_scheduled_publish_trigger_records(
    rule_id: int,
    request: ScheduledPublishDeleteRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """单条或批量软删除指定规则的触发记录。"""
    owner_id, _ = resolve_owner_scope(current_user)
    try:
        data = await ScheduledPublishRecordService(session).delete_trigger_records(
            owner_id,
            rule_id,
            request.ids,
        )
    except ScheduledPublishRuleValidationError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc), data=None)
    return ApiResponse(
        success=True,
        message=f"成功删除 {data['success_count']} 条触发记录",
        data=data,
    )
