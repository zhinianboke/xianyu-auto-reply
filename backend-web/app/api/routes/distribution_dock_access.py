"""货源广场对接前的只读授权校验接口。"""

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.api.distribution_access import require_distribution_access
from app.schemas.distribution_ids import DistributionId
from app.services.dock_creation_access import require_dock_preflight_access
from common.models.user import User
from common.schemas.common import ApiResponse

router = APIRouter(dependencies=[Depends(require_distribution_access)])


@router.get("/dock-access", response_model=ApiResponse)
async def get_dock_access(
    response: Response,
    card_id: DistributionId | None = Query(default=None, description="一级对接的卡券编号"),
    parent_dock_id: DistributionId | None = Query(default=None, description="二级对接的上级记录编号"),
    current_user: User = Depends(deps.get_current_active_user),
    session: AsyncSession = Depends(deps.get_db_session),
) -> ApiResponse:
    """核对登录用户及指定货源的逐级绑定，只返回校验结果，不创建对接。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        await require_dock_preflight_access(session, current_user.id, card_id=card_id, parent_dock_id=parent_dock_id)
    except ValueError as exc:
        return ApiResponse(success=False, code=40001, message=str(exc))
    return ApiResponse(success=True, message="可以对接")
