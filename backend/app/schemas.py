"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    batch_no: str | None = None
    batch_status: str | None = None
    errors: list[str] = Field(default_factory=list)
    data: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None
    batch_no: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    batch_no: str | None = None


class ConcentrationReviewPayload(BaseModel):
    """浓度核验请求：可以登记新样本，也可以对已有样本补录/更正读数。"""

    sample_id: int | None = None
    station: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    readings: list[dict[str, Any]] | None = None
    batch_no: str | None = None
    operator: str | None = None


class ScreeningPayload(BaseModel):
    version_id: str | None = None
    sample_id: int | None = None
    analyte: str = "硝酸盐"
    unit: str | None = None
    batch_no: str | None = None
    operator: str | None = None


class CorrectionPayload(BaseModel):
    unit: str | None = None
    concentration: Any | None = None
    batch_no: str | None = None
    operator: str | None = None


class ConfirmPayload(BaseModel):
    batch_no: str | None = None
    operator: str | None = None
