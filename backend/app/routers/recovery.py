"""异常阈值恢复与诊断路由。

- 阈值诊断只读入口在异常残留时仍然可用，不返回 NaN；
- 恢复单的受理、执行（幂等重试）、坐席接手申请与结果核对集中在此。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.threshold import ThresholdService
from app.services.threshold_recovery import ThresholdRecoveryService

router = APIRouter(prefix="/api/threshold", tags=["阈值诊断与恢复"])
recovery_router = APIRouter(prefix="/api/recovery", tags=["异常阈值恢复单"])


class RecoveryOpenPayload(BaseModel):
    operator: str = ""
    review_ids: list[int] | None = None
    reason: str = ""


class ClaimPayload(BaseModel):
    agent: str = ""


@router.get("/diagnostics")
def diagnostics() -> dict[str, Any]:
    """阈值诊断：有效来源、异常残留审计、满分显低置信原因、默认值说明。"""
    return ThresholdService().diagnose()


@router.get("/effective")
def effective_thresholds() -> dict[str, Any]:
    """当前判停实际采用的阈值及来源（异常时已暂代默认值，保证全部为有限数字）。"""
    service = ThresholdService()
    return {
        "thresholds": {
            param: service.resolve_threshold(param)
            for param in ("min_confidence", "confidence_margin")
        },
        "defaults": service.diagnose()["defaults"],
    }


@recovery_router.get("/reviews")
def scan_reviews() -> dict[str, Any]:
    """客服自查：人工复核列表每笔的来源与当前判停。"""
    return {"items": ThresholdRecoveryService().scan_misrouted_reviews()}


@recovery_router.post("/orders")
def open_order(payload: RecoveryOpenPayload) -> dict[str, Any]:
    service = ThresholdRecoveryService()
    order, message = service.open_order(
        operator=payload.operator,
        review_ids=payload.review_ids,
        reason=payload.reason,
    )
    if order is None:
        raise HTTPException(status_code=422, detail=message)
    return {"ok": True, "message": message, "order": order}


@recovery_router.get("/orders")
def list_orders() -> dict[str, Any]:
    return {"items": ThresholdRecoveryService().list_orders()}


@recovery_router.get("/orders/{order_id}")
def get_order(order_id: int) -> dict[str, Any]:
    order = ThresholdRecoveryService().get_order(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail=f"恢复单 {order_id} 不存在")
    return order


@recovery_router.post("/orders/{order_id}/execute")
def execute_order(order_id: int) -> dict[str, Any]:
    service = ThresholdRecoveryService()
    order, message = service.execute_order(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "order": order}


@recovery_router.post("/reviews/{review_id}/claims")
def request_claim(review_id: int, payload: ClaimPayload) -> dict[str, Any]:
    service = ThresholdRecoveryService()
    claim, message = service.request_claim(review_id, payload.agent)
    if claim is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "claim": claim}


@recovery_router.get("/claims/{claim_id}")
def resolve_claim(claim_id: int) -> dict[str, Any]:
    service = ThresholdRecoveryService()
    claim = service.resolve_claim(claim_id)
    if claim is None:
        raise HTTPException(status_code=404, detail=f"申请 {claim_id} 不存在")
    return claim


@recovery_router.get("/claims")
def list_claims(review_id: int | None = None) -> dict[str, Any]:
    return {"items": ThresholdRecoveryService().list_claims(review_id)}
