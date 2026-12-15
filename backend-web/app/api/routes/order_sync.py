"""订单增量同步与网页全量补单状态接口。"""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from loguru import logger
from pydantic import UUID4, BaseModel, Field

from app.api import deps
from app.services.account_service import AccountService
from app.services.order_full_sync_service import (
    get_order_full_sync,
    start_order_full_sync,
)
from app.services.order_full_sync_store import (
    OrderFullSyncReceiptMissing,
    OrderFullSyncUnavailable,
)
from app.services.order_service import OrderService
from common.db.error_messages import get_public_database_error_message
from common.models.user import User
from common.schemas.common import ApiResponse
from common.services.order_sync_result import (
    INACTIVE_ORDER_SYNC_STATUSES,
    OrderSyncAccount,
    OrderSyncResult,
    order_sync_outcome,
)
from common.utils.auth_scope import resolve_owner_scope

router = APIRouter()
_CurrentUser = Annotated[User, Depends(deps.get_current_active_user)]
_AccountService = Annotated[AccountService, Depends(deps.get_account_service)]
_OrderService = Annotated[OrderService, Depends(deps.get_order_service)]


class FetchXianyuOrdersRequest(BaseModel):
    """兼容旧调用方默认全量同步；未指定账号则同步其可访问的启用账号。"""

    cookie_id: str | None = None
    force_full_scan: bool = True


class FullSyncRequest(BaseModel):
    """全量补单必须显式指定一个账号。"""

    cookie_id: str = Field(min_length=1, max_length=80)
    request_id: UUID4
    recover_only: bool = Field(default=True, description="旧客户端缺省只恢复；发起新补单须显式提交 false")


async def _resolve_full_sync_account(
    current_user: User, account_service: AccountService, cookie_id: str,
) -> tuple[int, int] | None:
    """按当前权限解析账号，归还只读请求连接后再执行独立事务。"""
    owner_id, _ = resolve_owner_scope(current_user)
    account = await account_service.get_account_for_user(owner_id, cookie_id)
    scope = (account.id, account.owner_id) if account is not None else None
    await account_service.session.close()
    return scope


@router.post("/fetch-xianyu", response_model=ApiResponse)
async def fetch_xianyu_orders(
    request: FetchXianyuOrdersRequest,
    current_user: _CurrentUser,
    account_service: _AccountService,
    order_service: _OrderService,
) -> ApiResponse:
    """同步授权账号的订单，默认全量；网页聊天可显式选择增量。"""
    owner_id, _ = resolve_owner_scope(current_user)
    if request.cookie_id:
        account = await account_service.get_account_for_user(owner_id, request.cookie_id)
        if account is None:
            return ApiResponse(success=False, code=404, message="账号不存在")
        accounts = [account]
    else:
        accounts = [account for account in await account_service.list_accounts(owner_id)
                    if account.status not in INACTIVE_ORDER_SYNC_STATUSES]

    snapshots = [OrderSyncAccount(account.account_id, account.owner_id, account.cookie) for account in accounts]
    total = OrderSyncResult()
    completed_accounts = 0
    for account in snapshots:
        logger.info("开始同步闲鱼订单：account_id={} full_scan={}", account.account_id, request.force_full_scan)
        result = await order_service.fetch_xianyu_orders(account, force_full_scan=request.force_full_scan)
        total.total_fetched += result["total_fetched"]
        total.new_inserted += result["new_inserted"]
        total.updated += result["updated"]
        total.failed += result["failed"]
        total.errors.extend(f"{account.account_id}: {error}" for error in result["errors"])
        completed_accounts += not result["failed"] and not result["errors"]

    data = total.as_dict()
    del data["pages_completed"], data["total_pages"]
    state, message = order_sync_outcome(data, completed_accounts=completed_accounts)
    data.update(accounts_processed=len(snapshots), state=state)
    logger.info("闲鱼订单同步结束：账号数={} full_scan={}，{}", len(snapshots), request.force_full_scan, message)
    return ApiResponse(
        success=state == "completed", code=200 if state == "completed" else 40001,
        message=message if snapshots else "没有可同步的账号",
        data=data if state != "failed" else None,
    )


@router.post("/fetch-xianyu/full", response_model=ApiResponse)
async def start_full_sync(
    request: FullSyncRequest,
    current_user: _CurrentUser,
    account_service: _AccountService,
) -> ApiResponse:
    """为授权账号启动或恢复查看一轮全量补单。"""
    scope = await _resolve_full_sync_account(current_user, account_service, request.cookie_id)
    if scope is None:
        return ApiResponse(success=False, code=404, message="账号不存在")
    account_pk, owner_id = scope
    try:
        state = await start_order_full_sync(
            account_pk, owner_id, request.request_id.hex, recover_only=request.recover_only,
        )
    except OrderFullSyncReceiptMissing as exc:
        return ApiResponse(success=False, code=410, message=str(exc))
    except OrderFullSyncUnavailable as exc:
        return ApiResponse(success=False, code=40001, message=str(exc))
    except Exception as exc:  # noqa: BLE001 - 后台状态存储故障统一转为业务响应。
        logger.exception("登记全量订单同步失败：account_pk={}", account_pk)
        return ApiResponse(success=False, code=503, message=get_public_database_error_message(exc)
                           or "订单同步服务暂时不可用，请稍后重试")
    return ApiResponse(success=True, message=state["message"], data=state)


@router.get("/fetch-xianyu/full/{task_id}", response_model=ApiResponse)
async def read_full_sync(
    task_id: UUID,
    cookie_id: Annotated[str, Query(min_length=1, max_length=80)],
    current_user: _CurrentUser,
    account_service: _AccountService,
) -> ApiResponse:
    """查询指定账号的任务进度，权限按当前调用方与账号归属重新验证。"""
    scope = await _resolve_full_sync_account(current_user, account_service, cookie_id)
    if scope is None:
        return ApiResponse(success=False, code=404, message="账号不存在")
    account_pk, owner_id = scope
    try:
        state = await get_order_full_sync(account_pk, owner_id, task_id.hex)
    except Exception as exc:  # noqa: BLE001 - 后台状态存储故障统一转为业务响应。
        logger.exception("读取全量订单同步进度失败：task_id={}", task_id)
        return ApiResponse(success=False, code=503, message=get_public_database_error_message(exc)
                           or "订单同步进度暂不可用，请稍后重试")
    if state is None:
        return ApiResponse(success=False, code=404, message="未找到该账号的补单任务")
    return ApiResponse(success=True, message=state["message"], data=state)
