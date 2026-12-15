"""持久化全量补单：事务登记、原子领取、可重试的进度及最终结果写入。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import DateTime, func, literal_column, select, text, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnElement

from common.db.session import async_session_maker
from common.db.shared_row_lock import lock_exclusive_read
from common.models.order_full_sync import OrderFullSyncRecord
from common.models.xy_account import XYAccount
from common.services.order_sync_result import (
    INACTIVE_ORDER_SYNC_STATUSES,
    OrderSyncResult,
    order_sync_outcome,
)

_QUEUE_LEASE = timedelta(minutes=2)
_WORK_LEASE = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class OrderFullSyncJob:
    """执行器和数据库查询共用的账号、归属及任务标识。"""

    account_pk: int
    owner_id: int
    task_id: str


class OrderFullSyncUnavailable(Exception):
    """账号不存在、归属已改变、或未启用。"""


class OrderFullSyncReceiptMissing(Exception):
    """只恢复的旧请求没有持久回执，不允许作为新任务执行。"""


def _scope(job: OrderFullSyncJob) -> tuple:
    """按账号和归属筛选任务；不信任客户端提交的账号或记录主键组合。"""
    return (OrderFullSyncRecord.account_pk == job.account_pk, OrderFullSyncRecord.owner_id == job.owner_id)


def _task_scope(job: OrderFullSyncJob) -> tuple:
    """按账号、归属、执行任务 ID 定位实际任务，不包括幂等别名。"""
    return (*_scope(job), OrderFullSyncRecord.id == job.task_id, OrderFullSyncRecord.target_id.is_(None))


def _database_clock(session: AsyncSession) -> ColumnElement[datetime]:
    """使用数据库 UTC 时钟转北京时间，不依赖应用机器或连接会话的时区。"""
    if session.get_bind().dialect.name == "sqlite":
        timestamp = func.datetime("now", "+8 hours")
    else:
        timestamp = func.timestampadd(literal_column("HOUR"), 8, func.utc_timestamp())
    return type_coerce(timestamp, DateTime())


async def _database_now(session: AsyncSession) -> datetime:
    """写入前在已持锁的同一连接上获取数据库时刻。"""
    return (await session.execute(select(_database_clock(session)))).scalar_one()


def _public_state(record: OrderFullSyncRecord, now: datetime) -> dict:
    """根据真实结果和有效租约返回可轮询状态，不暴露执行器标识。"""
    if record.finished_at is not None and record.outcome is not None:
        return {"task_id": record.id, **record.outcome}
    counts = record.progress if record.progress is not None else OrderSyncResult().as_dict()
    if record.lease_until is None or record.lease_until <= now:
        state = "interrupted"
        message = ("同步任务已中断，部分订单可能已保存，请核对后再发起新的补单"
                   if record.claim_token else "补单任务未在有效期内启动，请发起新的补单")
    elif record.claim_token:
        state, message = "running", "正在全量同步闲鱼订单"
    else:
        state, message = "queued", "等待全量订单同步启动"
    return {"task_id": record.id, "state": state, "message": message, **counts}


async def _begin_sqlite_write(session: AsyncSession) -> None:
    """SQLite 无行级锁，在读取要更新的记录前取得单写者事务。"""
    if session.get_bind().dialect.name == "sqlite":
        await session.execute(text("BEGIN IMMEDIATE"))


async def _lock_account(session: AsyncSession, job: OrderFullSyncJob) -> str:
    """在账号行锁内核对当前归属与启用状态。"""
    statement = select(XYAccount.id, XYAccount.status).where(
        XYAccount.id == job.account_pk, XYAccount.owner_id == job.owner_id,
    )
    row = (await session.execute(lock_exclusive_read(statement, session, nowait=False))).one_or_none()
    if row is None:
        raise OrderFullSyncUnavailable("账号不存在或不属于当前用户")
    return row.status


async def _lock_task(session: AsyncSession, job: OrderFullSyncJob) -> OrderFullSyncRecord | None:
    """按主键锁定执行任务，刷新同一事务中可能已读过的 ORM 状态。"""
    statement = select(OrderFullSyncRecord).where(*_task_scope(job)).execution_options(populate_existing=True)
    return await session.scalar(lock_exclusive_read(statement, session, nowait=False))


async def register_order_full_sync(
    account_pk: int, owner_id: int, request_id: str, *, recover_only: bool = False,
) -> dict:
    """在账号事务锁内登记请求或绑定在途任务；重复请求只读原回执。"""
    scope = OrderFullSyncJob(account_pk, owner_id, "")
    async with async_session_maker() as session, session.begin():
        await _begin_sqlite_write(session)
        account_status = await _lock_account(session, scope)
        previous = (await session.execute(select(OrderFullSyncRecord, _database_clock(session)).where(
            *_scope(scope), OrderFullSyncRecord.request_id == request_id,
        ))).one_or_none()
        if previous is not None:
            receipt, now = previous
            if receipt.target_id is None:
                return _public_state(receipt, now)
            job = OrderFullSyncJob(account_pk, owner_id, receipt.target_id)
            target = (await session.execute(select(OrderFullSyncRecord, _database_clock(session))
                                            .where(*_task_scope(job)))).one_or_none()
            if target is None:
                raise RuntimeError("补单请求所关联的原任务记录缺失")
            return _public_state(*target)
        if recover_only:
            raise OrderFullSyncReceiptMissing("没有找到旧版同步请求的持久回执，未重复执行。请核对订单后再发起新的补单。")
        if account_status in INACTIVE_ORDER_SYNC_STATUSES:
            raise OrderFullSyncUnavailable("账号未启用，无法全量同步")

        candidate_id = await session.scalar(select(OrderFullSyncRecord.id).where(
            *_scope(scope), OrderFullSyncRecord.target_id.is_(None),
            OrderFullSyncRecord.finished_at.is_(None), OrderFullSyncRecord.lease_until.is_not(None),
        ).order_by(OrderFullSyncRecord.lease_until.desc(), OrderFullSyncRecord.id.desc()).limit(1))
        # 先选主键再锁行；同秒完成的旧任务不会遮挡尚有租约的任务。
        candidate = await _lock_task(session, OrderFullSyncJob(account_pk, owner_id, candidate_id)) if candidate_id else None
        now = await _database_now(session)
        active = candidate if (candidate is not None and candidate.finished_at is None
                               and candidate.lease_until is not None and candidate.lease_until > now) else None
        record = OrderFullSyncRecord(
            id=uuid4().hex, account_pk=account_pk, owner_id=owner_id, request_id=request_id,
            target_id=active.id if active is not None else None,
            lease_until=now + _QUEUE_LEASE if active is None else None, created_at=now,
        )
        session.add(record)
        return _public_state(active if active is not None else record, now)


async def read_order_full_sync(job: OrderFullSyncJob) -> dict | None:
    """返回指定账号的已登记任务状态；结果在 Redis 数据丢失后仍然可读。"""
    async with async_session_maker() as session:
        statement = (select(OrderFullSyncRecord, _database_clock(session))
                     .join(XYAccount, XYAccount.id == OrderFullSyncRecord.account_pk)
                     .where(*_task_scope(job), XYAccount.owner_id == job.owner_id))
        row = (await session.execute(statement)).one_or_none()
        return _public_state(*row) if row is not None else None


async def claim_order_full_sync(job: OrderFullSyncJob, claim: str) -> bool:
    """原子领取未启动且仍有效的任务；使用同一编号确认结果未知的数据库提交。"""
    async with async_session_maker() as session, session.begin():
        await _begin_sqlite_write(session)
        record = await _lock_task(session, job)
        if record is None or record.finished_at is not None or record.lease_until is None:
            return False
        now = await _database_now(session)
        if record.lease_until <= now:
            return False
        if record.claim_token is not None:
            return record.claim_token == claim
        record.claim_token = claim
        record.lease_until = now + _WORK_LEASE
        return True


async def save_order_full_sync(
    job: OrderFullSyncJob, claim: str, progress: OrderSyncResult, *, finished: bool,
) -> bool:
    """持有者可续租或写最终结果；最终结果写入可重放且不可覆盖。"""
    counts = progress.as_dict()
    async with async_session_maker() as session, session.begin():
        await _begin_sqlite_write(session)
        record = await _lock_task(session, job)
        if record is None or record.claim_token != claim:
            return False
        if record.finished_at is not None:
            return finished and record.outcome is not None
        now = await _database_now(session)
        # 对外已经视作中断的任务不能再覆盖终态或复活租约。
        if record.lease_until is None or record.lease_until <= now:
            return False
        if finished:
            state, message = order_sync_outcome(counts)
            record.outcome = {"state": state, "message": message, **counts}
            record.finished_at = now
            record.lease_until = None
        else:
            record.progress = counts
            record.lease_until = now + _WORK_LEASE
        return True
