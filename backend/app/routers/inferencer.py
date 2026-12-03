"""推理器接口：查看待推理队列、驱动推理器取件执行。

推理器与工作台分离：它只负责从队列取走签收原文并执行模型，
结果存回回执等待领取，不代替工作台确认，因此必须在资源路由之前注册。
"""
from __future__ import annotations

from fastapi import APIRouter

from app.services import service_for
from app.services.attribution import AttributionService
from app.services import inferencer

router = APIRouter(prefix="/api/inferencer", tags=["推理器"])


def _attribution() -> AttributionService:
    service = service_for("attribution")
    assert isinstance(service, AttributionService)
    return service


@router.get("/queue")
def queue() -> dict[str, object]:
    """待推理队列：仍在等待推理器取走的回执（含签收原文）。"""
    items = _attribution().queue_entries()
    return {"items": items, "total": len(items)}


@router.post("/run")
def run() -> dict[str, object]:
    """推理器取走队列中的待推理回执并执行，结果存回回执待领取。"""
    return inferencer.drain_queue()
