"""营养盐浓度核验与赤潮预警初筛路由。

固定路径必须注册在通用资源路由 `/api/{module}` 之前，否则会被动态路径抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.schemas import (
    ConcentrationReviewPayload,
    ConfirmPayload,
    CorrectionPayload,
    ScreeningPayload,
)
from app.services import concentration_review as review

router = APIRouter(prefix="/api", tags=["营养盐-赤潮数据流"])


def _require_sample(sample_id: int) -> None:
    if review.sample_history(sample_id) is None:
        raise HTTPException(status_code=404, detail=f"营养盐样本 {sample_id} 不存在")


@router.post("/nutrient_monitor/review")
def review_concentration(payload: ConcentrationReviewPayload) -> dict[str, Any]:
    """核验营养盐浓度单位并生成回执；校验失败时返回已保留的批号。"""
    values = dict(payload.values or {})
    if payload.station and not values.get("监测站点"):
        values["监测站点"] = payload.station
    result = review.register(
        values,
        sample_id=payload.sample_id,
        readings=payload.readings,
        batch_no=payload.batch_no,
        operator=payload.operator,
    )
    result.pop("entry", None)
    return result


@router.get("/nutrient_monitor/receipts/{receipt_no}")
def receive_receipt(receipt_no: str) -> dict[str, Any]:
    receipt = review.get_receipt(receipt_no)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"核验回执 {receipt_no} 不存在")
    return receipt


@router.get("/nutrient_monitor/batches/{batch_no}")
def read_batch(batch_no: str) -> dict[str, Any]:
    batch = review.get_batch(batch_no)
    if batch is None:
        raise HTTPException(status_code=404, detail=f"批号 {batch_no} 不存在")
    return batch


@router.get("/nutrient_monitor/{sample_id}/versions")
def list_versions(sample_id: int) -> dict[str, Any]:
    _require_sample(sample_id)
    versions = review.list_versions(sample_id)
    return {"sample_id": sample_id, "items": versions, "total": len(versions)}


@router.post("/nutrient_monitor/versions/{version_id}/correct")
def correct_reading(version_id: str, payload: CorrectionPayload) -> dict[str, Any]:
    """把浓度版本更正为新的单位/数值版本；旧版本保留为有效待处理。"""
    return review.correct_version(
        version_id,
        unit=payload.unit,
        concentration=payload.concentration,
        batch_no=payload.batch_no,
        operator=payload.operator,
    )


@router.get("/nutrient_monitor/history/{sample_id}")
def sample_history(sample_id: int) -> dict[str, Any]:
    """返回历史原文、原判定以及当前已核验的浓度版本。"""
    history = review.sample_history(sample_id)
    if history is None:
        raise HTTPException(status_code=404, detail=f"营养盐样本 {sample_id} 不存在")
    return history


@router.get("/nutrient_monitor/thresholds")
def thresholds() -> dict[str, Any]:
    """阈值口径说明：统一换算到 mg/L，严格大于阈值才算触发。"""
    return review.thresholds_document()


@router.post("/red_tide_alert/screenings")
def start_screening(payload: ScreeningPayload) -> dict[str, Any]:
    """赤潮预警初筛：每个浓度版本至多一条预警受理，重复提交返回原受理。

    传 `sample_id` 且不传 `analyte` 时，对该样本所有已核验指标依次初筛，
    硝酸盐作为主指标返回。
    """
    if payload.version_id:
        return review.screen(
            version_id=payload.version_id,
            sample_id=payload.sample_id,
            analyte=payload.analyte,
            unit=payload.unit,
            batch_no=payload.batch_no,
            operator=payload.operator,
        )
    if payload.sample_id is None:
        raise HTTPException(status_code=422, detail="请提供 version_id 或 sample_id")
    if payload.analyte and payload.analyte != "硝酸盐":
        return review.screen(
            version_id=None,
            sample_id=payload.sample_id,
            analyte=payload.analyte,
            unit=payload.unit,
            batch_no=payload.batch_no,
            operator=payload.operator,
        )
    if payload.unit:
        return review.screen(
            version_id=None,
            sample_id=payload.sample_id,
            analyte=payload.analyte,
            unit=payload.unit,
            batch_no=payload.batch_no,
            operator=payload.operator,
        )
    return review.screen_sample(
        payload.sample_id,
        batch_no=payload.batch_no,
        operator=payload.operator,
    )


@router.get("/red_tide_alert/screenings")
def list_screenings(sample_id: int | None = Query(default=None)) -> dict[str, Any]:
    items = review.list_acceptances(sample_id)
    return {"items": items, "total": len(items)}


@router.get("/red_tide_alert/screenings/{acceptance_no}")
def read_screening(acceptance_no: str) -> dict[str, Any]:
    acceptance = review.get_acceptance(acceptance_no)
    if acceptance is None:
        raise HTTPException(status_code=404, detail=f"预警受理 {acceptance_no} 不存在")
    return {
        "acceptance": acceptance,
        "processing_result": acceptance.get("processing_result"),
        "duty_desk": review.duty_desk(acceptance["sample_id"]),
    }


@router.post("/red_tide_alert/screenings/{acceptance_no}/confirm")
def confirm_screening(acceptance_no: str, payload: ConfirmPayload) -> dict[str, Any]:
    """值班确认；存在两个有效待处理版本时拒绝继续，要求重核。"""
    return review.confirm_acceptance(
        acceptance_no,
        batch_no=payload.batch_no,
        operator=payload.operator,
    )


@router.get("/red_tide_alert/duty-desk/{sample_id}")
def read_duty_desk(sample_id: int) -> dict[str, Any]:
    """监测工作台同步过来的值班台：样本版本、可否继续确认、上一轮未返回受理。"""
    return review.duty_desk(sample_id)
