"""
共享多人扫码登录路由

功能：
1. 已登录用户创建自己的共享会话，生成可分享的链接
2. 兼职人员通过链接加入会话，各自获取独立的闲鱼二维码
3. 兼职轮询自己的扫码状态，成功后自动保存Cookie并启动账号任务
4. 普通用户管理本人的会话，管理员可跨用户管理
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.api.deps import get_db_session as get_db
from app.core.config import get_settings
from app.services.qr_login import qr_login_manager
from app.services.shared_scan_runtime import (
    JOIN_REQUEST_LOCKS,
    JOINED_VISITORS,
    PART_TIME_SESSIONS,
    PROCESSED_WORKERS,
    WORKER_PROCESS_LOCKS,
    _build_join_cache_key,
    _build_worker_processed_response,
    _clear_joined_visitor_cache,
    _create_shared_scan_worker,
    _get_active_session,
    _get_async_lock,
    _get_frontend_public_url,
    _get_session_with_permission,
    _handle_scan_success,
    _map_qr_status,
)
from common.models.shared_scan_session import SharedScanSession
from common.models.shared_scan_worker import SharedScanWorker
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.auth_scope import resolve_owner_scope

router = APIRouter(prefix="/shared-scan", tags=["共享多人扫码登录"])

# ==================== 已登录用户的会话管理接口 ====================

@router.post("/create")
async def create_shared_session(
    request: Request,
    current_user: User = Depends(deps.get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse:
    """
    创建当前登录用户的共享扫码会话，创建者身份仅来自服务端认证。

    生成一个唯一的共享会话，返回可发送给多个兼职的链接。
    链接有效期72小时，兼职通过链接加入后各自独立扫码。
    """
    try:
        settings = get_settings()
        session_id = str(uuid.uuid4())
        expires_at = datetime.now(UTC) + timedelta(hours=72)

        session = SharedScanSession(
            session_id=session_id,
            owner_id=current_user.id,
            owner_username=current_user.username,
            status="active",
            expires_at=expires_at,
        )
        db.add(session)
        await db.commit()

        # 生成分享链接（兼职端公开页面）
        frontend_url = _get_frontend_public_url(request, settings)
        share_url = f"{frontend_url}/shared-scan-page?session_id={session_id}"

        logger.info(f"共享扫码会话已创建: session_id={session_id}, owner={current_user.username}")
        return ApiResponse(
            success=True,
            message="共享会话创建成功",
            data={
                "session_id": session_id,
                "share_url": share_url,
                "expires_at": expires_at.isoformat(),
            },
        )
    except Exception as e:
        logger.exception("创建共享扫码会话失败")
        return ApiResponse(success=False, message=f"创建失败: {str(e)}")


@router.get("/list")
async def list_shared_sessions(
    request: Request,
    current_user: User = Depends(deps.get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse:
    """
    获取权限范围内的共享会话列表；普通用户仅本人，管理员保留全量访问。

    返回所有会话及每个会话下的兼职状态统计。
    """
    try:
        settings = get_settings()
        frontend_url = _get_frontend_public_url(request, settings)
        owner_id, _ = resolve_owner_scope(current_user)
        query = select(SharedScanSession).where(SharedScanSession.status != "closed")
        if owner_id is not None:
            query = query.where(SharedScanSession.owner_id == owner_id)
        result = await db.execute(query.order_by(SharedScanSession.created_at.desc()))
        sessions = result.scalars().all()

        data = []
        for s in sessions:
            # 查询该会话下的兼职数量
            workers_result = await db.execute(
                select(SharedScanWorker).where(SharedScanWorker.shared_session_id == s.session_id)
            )
            workers = workers_result.scalars().all()

            data.append({
                "session_id": s.session_id,
                "status": s.status,
                "share_url": f"{frontend_url}/shared-scan-page?session_id={s.session_id}",
                "expires_at": s.expires_at.isoformat(),
                "created_at": s.created_at.isoformat(),
                "worker_count": len(workers),
                "success_count": sum(1 for w in workers if w.status == "success"),
            })

        return ApiResponse(success=True, message="获取成功", data={"sessions": data})
    except Exception as e:
        logger.exception("获取共享会话列表失败")
        return ApiResponse(success=False, message=f"查询失败: {str(e)}")


@router.get("/status")
async def get_session_status(
    session_id: str,
    current_user: User = Depends(deps.get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse:
    """
    查询权限范围内共享会话的兼职状态；普通用户仅本人。

    返回该会话下每个兼职的扫码状态、账号ID等信息。
    """
    try:
        session = await _get_session_with_permission(session_id, current_user, db)
        if not session:
            return ApiResponse(success=False, message="会话不存在或无权访问")

        result = await db.execute(
            select(SharedScanWorker)
            .where(SharedScanWorker.shared_session_id == session_id)
            .order_by(SharedScanWorker.created_at.asc())
        )
        workers = result.scalars().all()

        worker_list = [
            {
                "sub_session_id": w.sub_session_id,
                "status": w.status,
                "account_id": w.account_id,
                "cookie_saved": w.cookie_saved,
                "joined_at": w.created_at.timestamp(),
            }
            for w in workers
        ]

        return ApiResponse(
            success=True,
            message="获取成功",
            data={
                "session_id": session_id,
                "session_status": session.status,
                "part_time_workers": worker_list,
            },
        )
    except Exception as e:
        logger.exception(f"查询共享会话状态失败: {session_id}")
        return ApiResponse(success=False, message=f"查询失败: {str(e)}")


@router.delete("/{session_id}")
async def delete_shared_session(
    session_id: str,
    current_user: User = Depends(deps.get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse:
    """
    关闭权限范围内的共享会话（保留历史记录）

    保留会话和全部兼职记录，只关闭会话并清理对应运行时缓存。
    """
    try:
        session = await _get_session_with_permission(session_id, current_user, db, lock=True)
        if not session:
            return ApiResponse(success=False, message="会话不存在或无权访问")

        # 关闭会话代替物理删除，历史兼职记录及已保存账号保持原样。
        result = await db.execute(
            select(SharedScanWorker).where(SharedScanWorker.shared_session_id == session_id)
        )
        workers = result.scalars().all()
        session.status = "closed"
        await db.commit()

        for w in workers:
            PART_TIME_SESSIONS.pop(w.sub_session_id, None)
            PROCESSED_WORKERS.pop(w.sub_session_id, None)
        _clear_joined_visitor_cache(session_id)

        logger.info(f"共享扫码会话已关闭并保留历史记录: session_id={session_id}, owner={current_user.username}")
        return ApiResponse(success=True, message="删除成功")
    except Exception as e:
        logger.exception(f"删除共享会话失败: {session_id}")
        return ApiResponse(success=False, message=f"删除失败: {str(e)}")


# ==================== 兼职端接口（无需登录） ====================

@router.post("/join")
async def join_shared_session(
    data: dict[str, Any],
    db: AsyncSession = Depends(get_db),
) -> ApiResponse:
    """
    兼职加入共享会话（无需登录）

    兼职通过共享链接访问，自动生成独立的闲鱼登录二维码。
    每次调用都会生成一个全新的兼职子会话和QR码。
    """
    try:
        session_id = data.get("session_id", "").strip()
        visitor_token = data.get("visitor_token", "").strip()
        force_refresh = bool(data.get("force_refresh", False))
        if not session_id:
            return ApiResponse(success=False, message="缺少 session_id 参数")

        if await _get_active_session(session_id, db) is None:
            return ApiResponse(success=False, message="共享会话不存在、已关闭或已过期")

        join_cache_key = _build_join_cache_key(session_id, visitor_token)
        if join_cache_key:
            async with _get_async_lock(JOIN_REQUEST_LOCKS, join_cache_key):
                if force_refresh:
                    JOINED_VISITORS.pop(join_cache_key, None)
                else:
                    cached_sub_session_id = JOINED_VISITORS.get(join_cache_key)
                    if cached_sub_session_id:
                        cached_result = await db.execute(
                            select(SharedScanWorker).where(SharedScanWorker.sub_session_id == cached_sub_session_id)
                        )
                        cached_worker = cached_result.scalar_one_or_none()
                        if cached_worker:
                            if await _get_active_session(session_id, db, lock=True) is None:
                                return ApiResponse(success=False, message="共享会话不存在、已关闭或已过期")
                            return ApiResponse(
                                success=True,
                                message="加入成功，请扫描二维码",
                                data={
                                    "sub_session_id": cached_worker.sub_session_id,
                                    "qrcode_data_url": cached_worker.qr_code_url or "",
                                },
                            )
                        JOINED_VISITORS.pop(join_cache_key, None)

                return await _create_shared_scan_worker(
                    session_id=session_id,
                    join_cache_key=join_cache_key,
                    db=db,
                )

        return await _create_shared_scan_worker(
            session_id=session_id,
            join_cache_key="",
            db=db,
        )
    except Exception as e:
        logger.exception("兼职加入共享会话失败")
        return ApiResponse(success=False, message=f"加入失败: {str(e)}")


@router.get("/worker-status")
async def get_worker_status(
    sub_session_id: str,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse:
    """
    查询兼职自己的扫码状态（无需登录，兼职端轮询）

    检测二维码扫描状态，扫码成功后自动保存Cookie到账号表并启动WebSocket任务。
    """
    try:
        result = await db.execute(
            select(SharedScanWorker).where(SharedScanWorker.sub_session_id == sub_session_id)
        )
        worker = result.scalar_one_or_none()
        if not worker:
            return ApiResponse(success=False, message="兼职会话不存在或已过期")

        # 此处只读校验；不能在等待 worker/account 进程锁前持有数据库行锁。
        # 真正保存账号及修改扫码状态之前，再由对应写入分支执行当前锁读。
        if await _get_active_session(worker.shared_session_id, db) is None:
            return ApiResponse(success=False, message="共享会话不存在、已关闭或已过期")

        # 如果已经成功处理过，直接返回
        processed_info = PROCESSED_WORKERS.get(sub_session_id)
        if processed_info:
            return _build_worker_processed_response(processed_info, worker)

        # 从内存映射获取闲鱼 session_id
        xianyu_session_id = PART_TIME_SESSIONS.get(sub_session_id)
        if not xianyu_session_id:
            # 内存丢失（服务重启），尝试从DB恢复
            xianyu_session_id = worker.xianyu_session_id

        if not xianyu_session_id:
            return ApiResponse(
                success=True, message="获取成功",
                data={"status": worker.status}
            )

        # 查询闲鱼扫码状态
        status_info = qr_login_manager.get_session_status(xianyu_session_id)
        current_status = status_info.get("status")

        if current_status == "success" and not worker.cookie_saved:
            async with _get_async_lock(WORKER_PROCESS_LOCKS, sub_session_id):
                await db.refresh(worker)
                processed_info = PROCESSED_WORKERS.get(sub_session_id)
                if processed_info or worker.cookie_saved:
                    return _build_worker_processed_response(processed_info, worker)

                result_data = await _handle_scan_success(
                    worker=worker,
                    session_id=xianyu_session_id,
                    sub_session_id=sub_session_id,
                    db=db,
                )
            return ApiResponse(
                success=True,
                message=result_data.get("message") or ("扫码登录成功" if result_data.get("status") == "success" else "扫码登录失败"),
                data=result_data,
            )

        new_status = _map_qr_status(current_status)
        resp_data: dict[str, Any] = {"status": new_status}

        if new_status == "verification_required":
            # 人脸验证是瞬时中间态，不落库(status 字段仅 20 字符，且 DB 状态仅用于展示/恢复，
            # 真实状态由 qr_login_manager 维护)，仅透传人脸二维码给兼职端展示
            resp_data["face_qr_url"] = status_info.get("face_qr_url")
        elif new_status != worker.status:
            if await _get_active_session(worker.shared_session_id, db, lock=True) is None:
                return ApiResponse(success=False, message="共享会话不存在、已关闭或已过期")
            # 等待会话行锁期间可能已完成扫码保存，必须锁读最新worker再写中间状态。
            await db.refresh(worker, with_for_update=True)
            processed_info = PROCESSED_WORKERS.get(sub_session_id)
            if processed_info or worker.cookie_saved:
                return _build_worker_processed_response(processed_info, worker)
            # 同步其它中间状态到DB
            worker.status = new_status
            await db.commit()

        return ApiResponse(
            success=True, message="获取成功",
            data=resp_data
        )
    except Exception as e:
        logger.exception(f"查询兼职扫码状态失败: {sub_session_id}")
        return ApiResponse(success=False, message=f"查询失败: {str(e)}")
