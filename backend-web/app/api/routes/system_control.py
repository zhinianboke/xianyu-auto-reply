"""
系统管理 - 服务重启路由

功能：
1. 提供三个后端服务（后端服务 / 消息服务 / 定时任务服务）的重启接口
2. 提供三个服务的在线状态查询接口
3. 自动适配运行环境（docker / 打包 / 开发）：
   - 重启 backend-web（自身）：本机 restart_service（先返回响应再触发）
   - 重启 websocket / scheduler：
       docker  → HTTP 调用目标服务 /internal/system/self-restart 让其自杀，容器拉起
       dev/frozen → 本机 restart_service 直接杀端口并重新拉起

权限：仅管理员可操作。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import get_current_admin_user
from app.services.service_restart_service import request_service_restart
from app.services.service_status_service import get_backend_services_status
from common.models.user import User
from common.schemas.common import ApiResponse
from common.utils.service_restart import detect_runtime

router = APIRouter(prefix="/system-control", tags=["系统管理"])


@router.get("/status")
async def get_services_status(
    _admin: User = Depends(get_current_admin_user),
) -> ApiResponse:
    """
    查询三个服务的在线状态

    统一通过调用各服务的健康检查接口判断（而非仅检测端口占用），
    能真实反映 HTTP 服务是否可响应：
    - backend-web：/api/v1/health/ping
    - websocket：/health/ping，同时返回账号后台启动说明
    - scheduler：/health
    三个探测并行执行，单个超时 5 秒且不重试。
    """
    runtime = detect_runtime()
    services = await get_backend_services_status()
    return ApiResponse(
        success=True,
        message="查询成功",
        data={"runtime": runtime, "services": services},
    )


@router.post("/restart/{service_key}")
async def restart(
    service_key: str,
    _admin: User = Depends(get_current_admin_user),
) -> ApiResponse:
    """
    重启指定服务

    Args:
        service_key: backend-web / websocket / scheduler

    Returns:
        统一响应；成功表示「已触发重启」，服务会在数秒内恢复。
    """
    return await request_service_restart(service_key)
