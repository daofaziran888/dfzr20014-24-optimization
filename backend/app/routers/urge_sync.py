"""到站催办同步接口：货主查回执核对送达情况，失败重投追溯原催办编号。

路由固定在 /api/urge/... 下，与通用资源路由 /api/{module} 不冲突。
"""
from __future__ import annotations

from fastapi import APIRouter

from app.schemas import ActionResult
from app.services.urge import UrgeService

router = APIRouter(prefix="/api/urge", tags=["到站催办同步"])


@router.get("/reconcile/{waybill_id}")
def reconcile(waybill_id: int) -> dict:
    """货主核对某票运单：哪些催办提醒已送达、哪些到站后可以收尾。"""
    return UrgeService().reconcile(waybill_id)


@router.post("/{urge_id}/resend", response_model=ActionResult)
def resend(urge_id: int) -> ActionResult:
    """失败重投：沿用原催办编号重新投递，不新增催办次数，可追溯原投递。"""
    entry, message = UrgeService().resend(urge_id)
    return ActionResult(ok=entry is not None, message=message, entry=entry)
