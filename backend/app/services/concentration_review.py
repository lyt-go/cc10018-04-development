"""营养盐浓度单位核验、浓度版本与赤潮预警初筛领域服务。

业务约定：

1. 登记营养盐浓度时必须给出可识别的计量单位（μg/L 或 mg/L），核验通过后
   生成「浓度核验回执」。回执里每一项读数都对应一个不可变的浓度版本。
2. 阈值比较先按实际单位换算成 mg/L，再做「严格大于」判断：
   500 μg/L 与 0.50 mg/L 等价，二者都不满足严格大于 0.50 mg/L。
3. 同一 (样本, 指标, 版本) 只保留一条预警受理；重复提交返回原受理。
4. 更正单位会生成新的浓度版本，旧版本仍然有效且保留，便于追溯上一轮
   已经发起、尚未返回的预警受理。
5. 历史记录没有单位时保留原文和原判定；单位确认前不能据此生成新预警。
6. 校验失败时保留调用方本次的批号，便于用同一批次重新提交。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.store import store

# 指标配置：浓度字段、单位字段、富营养化阈值（统一换算到 mg/L 后比较）。
ANALYTES: dict[str, dict[str, str]] = {
    "硝酸盐": {
        "field": "硝酸盐浓度",
        "unit_field": "硝酸盐浓度单位",
        "threshold": "0.50",
    },
    "磷酸盐": {
        "field": "磷酸盐浓度",
        "unit_field": "磷酸盐浓度单位",
        "threshold": "0.03",
    },
    "氨氮": {
        "field": "氨氮浓度",
        "unit_field": "氨氮浓度单位",
        "threshold": "0.10",
    },
    "硅酸盐": {
        "field": "硅酸盐浓度",
        "unit_field": "硅酸盐浓度单位",
        "threshold": "2.0",
    },
}
PRIMARY_ANALYTE = "硝酸盐"
NORMALIZED_UNIT = "mg/L"

_VERSIONS: dict[str, dict[str, Any]] = {}
_VERSION_ORDER: list[str] = []
_ACCEPTANCES: dict[str, dict[str, Any]] = {}
_ACCEPTANCE_ORDER: list[str] = []
_RECEIPTS: dict[str, dict[str, Any]] = {}
_BATCHES: dict[str, dict[str, Any]] = {}
_ORIGINAL_SNAPSHOTS: dict[int, dict[str, Any]] = {}
_SEQ = {"version": 0, "receipt": 0, "acceptance": 0, "batch": 0}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _next(prefix: str, key: str) -> str:
    _SEQ[key] += 1
    return f"{prefix}-{_SEQ[key]:06d}"


def _fmt(value: Decimal) -> str:
    """输出不带科学计数法的十进制文本，0.50 与 0.5 视为同一数值。"""
    text = format(value.normalize(), "f")
    return "0" if text in ("-0", "") else text


def normalize_unit(unit: Any) -> str | None:
    """把常见单位写法归一为 μg/L 或 mg/L；无法识别返回 None。"""
    if unit is None:
        return None
    text = str(unit).strip()
    if not text:
        return None
    text = (
        text.replace("／", "/")
        .replace("µ", "μ")
        .replace(" ", "")
        .replace("μG", "μg")
    )
    compact = text.casefold()
    if compact in {"μg/l", "ug/l", "mcg/l", "微克/升", "微克每升", "微克升"}:
        return "μg/L"
    if compact in {"mg/l", "毫克/升", "毫克每升", "毫克升"}:
        return "mg/L"
    return None


def parse_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return number


def to_mg_l(value: Decimal, unit: str) -> Decimal:
    return value / Decimal(1000) if unit == "μg/L" else value


def threshold_for(analyte: str) -> Decimal:
    return Decimal(ANALYTES[analyte]["threshold"])


def threshold_judgement(normalized: Decimal, threshold: Decimal) -> tuple[bool, str]:
    """严格大于阈值才算达到新增预警条件。"""
    exceeds = normalized > threshold
    if exceeds:
        text = (
            f"{_fmt(normalized)} {NORMALIZED_UNIT} 严格大于阈值 "
            f"{_fmt(threshold)} {NORMALIZED_UNIT}，达到新增预警条件"
        )
    else:
        text = (
            f"{_fmt(normalized)} {NORMALIZED_UNIT} 未严格大于阈值 "
            f"{_fmt(threshold)} {NORMALIZED_UNIT}，不触发新增预警"
        )
    return exceeds, text


def reading_mg_l(row: dict[str, Any], analyte: str) -> tuple[Decimal | None, dict[str, Any]]:
    """读取一条营养盐记录并换算为 mg/L。

    有单位时按单位换算；没有单位时沿用历史口径按 mg/L 读取，并标记为
    legacy/unconfirmed，供调用方决定是否允许生成新预警。
    """
    config = ANALYTES[analyte]
    raw = row.get(config["field"])
    raw_unit = row.get(config["unit_field"])
    unit = normalize_unit(raw_unit)
    value = parse_decimal(raw)
    if value is None:
        return None, {
            "analyte": analyte,
            "original_value": raw,
            "original_unit": raw_unit,
            "unit_confirmed": bool(unit),
            "basis": "missing",
        }
    if unit:
        normalized = to_mg_l(value, unit)
        basis = "unit_confirmed"
    else:
        normalized = value
        basis = "legacy_assumed_mg_l"
    return normalized, {
        "analyte": analyte,
        "original_value": raw,
        "original_unit": raw_unit,
        "unit": unit,
        "unit_confirmed": bool(unit),
        "basis": basis,
        "normalized_mg_l": _fmt(normalized),
        "threshold_mg_l": _fmt(threshold_for(analyte)),
    }


def _sample(sample_id: int) -> dict[str, Any] | None:
    return store.find("nutrient_monitor", sample_id)


def _snapshot(sample_id: int, row: dict[str, Any]) -> dict[str, Any]:
    """首次修改前保存原文，历史记录始终能查到登记时的原值和原判定。"""
    if sample_id not in _ORIGINAL_SNAPSHOTS:
        _ORIGINAL_SNAPSHOTS[sample_id] = dict(row)
        # 历史记录没有单位时，把当时的原判定一并固化，后续补录单位不覆盖它。
        view = _legacy_determination(row)
        if any(item.get("warning_blocked") for item in view["analytes"]):
            row.setdefault("原判定", {
                "recorded_status": view["recorded_status"],
                "recorded_abnormal": view["recorded_abnormal"],
                "recorded_alert": view["recorded_alert"],
                "note": view["basis_note"],
            })
    return _ORIGINAL_SNAPSHOTS[sample_id]


def _station(row: dict[str, Any]) -> str:
    return str(row.get("监测站点") or row.get("站点名称") or row.get("station") or "")


# ---------------------------------------------------------------------------
# 批号
# ---------------------------------------------------------------------------


def _ensure_batch(batch_no: Any) -> str:
    batch = str(batch_no).strip() if batch_no not in (None, "") else ""
    if batch:
        return batch
    date = datetime.now(timezone.utc).strftime("%Y%m%d")
    while True:
        _SEQ["batch"] += 1
        candidate = f"NB-{date}-{_SEQ['batch']:04d}"
        if candidate not in _BATCHES:
            return candidate


def _touch_batch(
    batch_no: str,
    *,
    status: str,
    errors: list[str] | None = None,
    sample_id: int | None = None,
    receipt_no: str | None = None,
    version_ids: list[str] | None = None,
    operation: str = "concentration_review",
) -> dict[str, Any]:
    record = _BATCHES.get(batch_no)
    if record is None:
        record = {
            "batch_no": batch_no,
            "created_at": _now(),
            "attempts": 0,
            "history": [],
        }
        _BATCHES[batch_no] = record
    record["updated_at"] = _now()
    record["status"] = status
    record["operation"] = operation
    record["attempts"] = int(record.get("attempts", 0)) + 1
    if sample_id is not None:
        record["sample_id"] = sample_id
    if receipt_no is not None:
        record["receipt_no"] = receipt_no
    if version_ids is not None:
        record["version_ids"] = version_ids
    record["errors"] = list(errors or [])
    record["history"].append({
        "at": record["updated_at"],
        "status": status,
        "errors": list(errors or []),
        "receipt_no": receipt_no,
    })
    return record


def get_batch(batch_no: str) -> dict[str, Any] | None:
    return _BATCHES.get(batch_no)


def _failure(
    batch_no: Any,
    errors: list[str],
    *,
    sample_id: int | None = None,
    operation: str = "concentration_review",
    message: str | None = None,
) -> dict[str, Any]:
    preserved = _ensure_batch(batch_no)
    batch = _touch_batch(
        preserved,
        status="校验失败",
        errors=errors,
        sample_id=sample_id,
        operation=operation,
    )
    return {
        "ok": False,
        "message": message or "；".join(errors),
        "batch_no": preserved,
        "batch_status": batch["status"],
        "errors": errors,
        "receipt": None,
        "entry": None,
        "versions": [],
        "acceptance": None,
    }


# ---------------------------------------------------------------------------
# 浓度版本
# ---------------------------------------------------------------------------


def _find_version(
    sample_id: int,
    analyte: str,
    concentration: Decimal,
    unit: str,
) -> dict[str, Any] | None:
    for version_id in _VERSION_ORDER:
        version = _VERSIONS[version_id]
        if (
            version["sample_id"] == sample_id
            and version["analyte"] == analyte
            and version["unit"] == unit
            and parse_decimal(version["concentration"]) == concentration
        ):
            return version
    return None


def _new_version(
    *,
    sample_id: int,
    station: str,
    analyte: str,
    concentration: Decimal,
    concentration_text: str,
    unit: str,
    source: str,
    batch_no: str,
    receipt_no: str | None,
    supersedes: str | None = None,
) -> tuple[dict[str, Any], bool]:
    existing = _find_version(sample_id, analyte, concentration, unit)
    if existing is not None:
        return existing, True

    normalized = to_mg_l(concentration, unit)
    threshold = threshold_for(analyte)
    exceeds, judgement = threshold_judgement(normalized, threshold)
    version_id = _next("CV", "version")
    version = {
        "version_id": version_id,
        "sample_id": sample_id,
        "station": station,
        "analyte": analyte,
        "concentration": _fmt(concentration),
        "concentration_text": str(concentration_text),
        "unit": unit,
        "normalized_mg_l": _fmt(normalized),
        "normalized_unit": NORMALIZED_UNIT,
        "threshold_mg_l": _fmt(threshold),
        "exceeds_threshold": exceeds,
        "threshold_judgement": judgement,
        "valid": True,
        "state": "有效待处理",
        "pending": True,
        "source": source,
        "batch_no": batch_no,
        "receipt_no": receipt_no,
        "supersedes": supersedes,
        "superseded_by": None,
        "screening_acceptance_no": None,
        "created_at": _now(),
    }
    _VERSIONS[version_id] = version
    _VERSION_ORDER.append(version_id)
    return version, False


def list_versions(sample_id: int) -> list[dict[str, Any]]:
    return [
        _VERSIONS[version_id]
        for version_id in _VERSION_ORDER
        if _VERSIONS[version_id]["sample_id"] == sample_id
    ]


def get_version(version_id: str) -> dict[str, Any] | None:
    return _VERSIONS.get(version_id)


def correct_version(
    version_id: str,
    *,
    unit: Any = None,
    concentration: Any = None,
    batch_no: Any = None,
    operator: str | None = None,
) -> dict[str, Any]:
    """把某个浓度版本更正为单位或数值不同的新版本。

    旧版本不会被删除，仍保持有效待处理状态，保证已经发起的初筛受理可追溯。
    """
    old = _VERSIONS.get(version_id)
    if old is None:
        return _failure(
            batch_no,
            [f"浓度版本 {version_id} 不存在"],
            operation="correction",
            message=f"浓度版本 {version_id} 不存在",
        )

    errors: list[str] = []
    new_unit = old["unit"]
    if unit not in (None, ""):
        normalized_unit = normalize_unit(unit)
        if normalized_unit is None:
            errors.append(f"浓度单位「{unit}」无法识别，仅支持 μg/L 或 mg/L")
        else:
            new_unit = normalized_unit

    new_concentration = parse_decimal(concentration) if concentration not in (None, "") else parse_decimal(old["concentration"])
    if concentration not in (None, "") and new_concentration is None:
        errors.append(f"浓度「{concentration}」不是有效数值")
    if new_concentration is not None and new_concentration < 0:
        errors.append("浓度不能为负数")
    if errors or new_concentration is None:
        return _failure(
            batch_no,
            errors or ["浓度不是有效数值"],
            sample_id=old["sample_id"],
            operation="correction",
        )

    preserved = _ensure_batch(batch_no)
    version, reused = _new_version(
        sample_id=old["sample_id"],
        station=old["station"],
        analyte=old["analyte"],
        concentration=new_concentration,
        concentration_text=str(concentration if concentration not in (None, "") else old["concentration"]),
        unit=new_unit,
        source="correction",
        batch_no=preserved,
        receipt_no=None,
        supersedes=old["version_id"],
    )
    if not reused:
        old["superseded_by"] = version["version_id"]
        old["state"] = "已更正（仍有效待处理）"
        _touch_batch(
            preserved,
            status="已更正",
            sample_id=old["sample_id"],
            version_ids=[old["version_id"], version["version_id"]],
            operation="correction",
        )
    return {
        "ok": True,
        "message": (
            f"浓度版本 {old['version_id']} 已更正为 {version['concentration']} "
            f"{version['unit']}（新版本 {version['version_id']}）"
        ),
        "batch_no": preserved,
        "batch_status": "已更正",
        "errors": [],
        "previous_version": old,
        "version": version,
        "versions": list_versions(old["sample_id"]),
        "reused": reused,
        "operator": operator,
    }


# ---------------------------------------------------------------------------
# 核验回执
# ---------------------------------------------------------------------------


def _normalize_readings(
    values: dict[str, Any] | None,
    readings: Any,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    values = values or {}
    if isinstance(readings, dict):
        readings = [readings]
    if isinstance(readings, list):
        for raw in readings:
            if not isinstance(raw, dict):
                continue
            analyte = str(
                raw.get("analyte") or raw.get("指标") or raw.get("name") or ""
            ).strip()
            if analyte.endswith("浓度"):
                analyte = analyte[:-2]
            concentration = raw.get("concentration", raw.get("value", raw.get("浓度")))
            unit = raw.get("unit", raw.get("单位"))
            if analyte:
                items.append({
                    "analyte": analyte,
                    "concentration": concentration,
                    "unit": unit,
                })
    elif not items:
        # 从 values 里的 <指标>浓度 / <指标>浓度单位 读取。
        for analyte, config in ANALYTES.items():
            if config["field"] in values or config["unit_field"] in values:
                items.append({
                    "analyte": analyte,
                    "concentration": values.get(config["field"]),
                    "unit": values.get(config["unit_field"]),
                })
    return items


def _invalid_analyte(analyte: str) -> bool:
    return analyte not in ANALYTES


def _apply_readings_to_row(
    row: dict[str, Any],
    readings: list[dict[str, Any]],
    validated: list[dict[str, Any]],
) -> None:
    for item, checked in zip(readings, validated):
        config = ANALYTES[checked["analyte"]]
        row[config["field"]] = checked["concentration_text"]
        row[config["unit_field"]] = checked["unit"]


def register(
    values: dict[str, Any] | None = None,
    *,
    sample_id: int | None = None,
    readings: Any = None,
    batch_no: Any = None,
    operator: str | None = None,
    source: str = "registration",
    create_row: bool = True,
) -> dict[str, Any]:
    """核验一组营养盐读数，生成回执；失败时保留本次批号。"""
    values = dict(values or {})
    items = _normalize_readings(values, readings)
    if not items:
        return _failure(
            batch_no,
            ["请至少提供一项营养盐浓度及其计量单位"],
            sample_id=sample_id,
            message="没有可核验的营养盐浓度",
        )

    row: dict[str, Any] | None = None
    if sample_id is not None:
        row = _sample(sample_id)
        if row is None:
            return _failure(
                batch_no,
                [f"营养盐样本 {sample_id} 不存在"],
                sample_id=sample_id,
                message=f"营养盐样本 {sample_id} 不存在",
            )
        _snapshot(sample_id, row)
    elif create_row:
        station = str(
            values.get("监测站点") or values.get("station") or values.get("站点名称") or ""
        ).strip()
        if not station:
            return _failure(
                batch_no,
                ["缺少必填字段：监测站点"],
                message="缺少必填字段：监测站点",
            )

    errors: list[str] = []
    validated: list[dict[str, Any]] = []
    for item in items:
        analyte = str(item.get("analyte") or "").strip()
        if _invalid_analyte(analyte):
            errors.append(f"不支持的营养盐指标「{analyte}」")
            continue
        concentration_text = item.get("concentration")
        concentration = parse_decimal(concentration_text)
        if concentration is None:
            errors.append(f"{analyte}浓度「{concentration_text}」不是有效数值")
        elif concentration < 0:
            errors.append(f"{analyte}浓度不能为负数")
        unit = normalize_unit(item.get("unit"))
        if unit is None:
            errors.append(
                f"{analyte}浓度单位「{item.get('unit') or ''}」无法识别，"
                "请填写 μg/L 或 mg/L"
            )
        if concentration is not None and concentration >= 0 and unit is not None:
            validated.append({
                "analyte": analyte,
                "concentration": concentration,
                "concentration_text": str(concentration_text).strip(),
                "unit": unit,
            })

    if errors:
        return _failure(
            batch_no,
            errors,
            sample_id=sample_id,
            message="浓度核验失败，本次批号已保留，可修正后按同一批号重试",
        )

    # 核验通过后才落库；校验失败不会留下半条记录。
    if row is None:
        rows = store.rows("nutrient_monitor")
        row = {"id": max((int(r.get("id", 0)) for r in rows), default=0) + 1}
        row.update({
            "监测站点": values.get("监测站点") or values.get("station") or "",
            "采样深度": values.get("采样深度", ""),
            "监测时间": values.get("监测时间", ""),
            "备注说明": values.get("备注说明", ""),
        })
        row["status"] = "已采集"
        row["pending"] = True
        row["abnormal"] = False
        rows.append(row)
        sample_id = int(row["id"])

    _apply_readings_to_row(row, items, validated)

    preserved = _ensure_batch(batch_no)
    receipt_no = _next("NR", "receipt")
    station = _station(row)
    versions: list[dict[str, Any]] = []
    reused_versions: list[dict[str, Any]] = []
    for checked in validated:
        version, reused = _new_version(
            sample_id=int(sample_id),
            station=station,
            analyte=checked["analyte"],
            concentration=checked["concentration"],
            concentration_text=checked["concentration_text"],
            unit=checked["unit"],
            source=source,
            batch_no=preserved,
            receipt_no=receipt_no,
        )
        versions.append(version)
        if reused:
            reused_versions.append(version)

    primary = next(
        (version for version in versions if version["analyte"] == PRIMARY_ANALYTE),
        versions[0],
    )
    receipt = {
        "receipt_no": receipt_no,
        "batch_no": preserved,
        "sample_id": int(sample_id),
        "station": station,
        "operator": operator,
        "verified_at": _now(),
        "summary": f"共 {len(versions)} 项营养盐浓度核验通过，可移交赤潮预警初筛",
        "versions": versions,
        "primary_version_id": primary["version_id"],
        "threshold_determination": {
            "analyte": primary["analyte"],
            "version_id": primary["version_id"],
            "concentration": primary["concentration"],
            "unit": primary["unit"],
            "normalized_mg_l": primary["normalized_mg_l"],
            "threshold_mg_l": primary["threshold_mg_l"],
            "exceeds_threshold": primary["exceeds_threshold"],
            "threshold_judgement": primary["threshold_judgement"],
        },
    }
    _RECEIPTS[receipt_no] = receipt
    _touch_batch(
        preserved,
        status="已核验",
        sample_id=int(sample_id),
        receipt_no=receipt_no,
        version_ids=[version["version_id"] for version in versions],
    )
    return {
        "ok": True,
        "message": f"浓度核验通过，核验回执 {receipt_no} 已生成",
        "batch_no": preserved,
        "batch_status": "已核验",
        "errors": [],
        "receipt": receipt,
        "entry": row,
        "versions": versions,
        "reused_versions": reused_versions,
    }


def get_receipt(receipt_no: str) -> dict[str, Any] | None:
    return _RECEIPTS.get(receipt_no)


# ---------------------------------------------------------------------------
# 赤潮预警初筛
# ---------------------------------------------------------------------------


def _acceptances_for(sample_id: int, analyte: str | None = None) -> list[dict[str, Any]]:
    result = []
    for acceptance_no in _ACCEPTANCE_ORDER:
        acceptance = _ACCEPTANCES[acceptance_no]
        if acceptance["sample_id"] != sample_id:
            continue
        if analyte is not None and acceptance["analyte"] != analyte:
            continue
        result.append(acceptance)
    return result


def _acceptance_for_version(version_id: str) -> dict[str, Any] | None:
    for acceptance_no in _ACCEPTANCE_ORDER:
        acceptance = _ACCEPTANCES[acceptance_no]
        if acceptance["version_id"] == version_id:
            return acceptance
    return None


def _equivalent(acceptance: dict[str, Any], version: dict[str, Any]) -> bool:
    return (
        acceptance["analyte"] == version["analyte"]
        and acceptance["normalized_mg_l"] == version["normalized_mg_l"]
        and acceptance["threshold_mg_l"] == version["threshold_mg_l"]
        and bool(acceptance["exceeds_threshold"]) == bool(version["exceeds_threshold"])
    )


def _new_acceptance(
    version: dict[str, Any],
    *,
    batch_no: str,
    operator: str | None,
    previous: dict[str, Any] | None,
) -> dict[str, Any]:
    acceptance_no = _next("RT", "acceptance")
    requires_review = previous is not None
    if previous is not None:
        release = (
            "需重核：同一份样本存在两个有效待处理浓度版本，"
            f"上一轮受理 {previous['acceptance_no']} 使用的是 "
            f"{previous['concentration']} {previous['unit']}"
            f"（归一 {previous['normalized_mg_l']} mg/L），"
            f"本次版本为 {version['concentration']} {version['unit']}"
            f"（归一 {version['normalized_mg_l']} mg/L），不能直接沿前一次受理发布"
        )
    else:
        release = "无前次受理，本次初筛结果可直接进入值班确认"
    acceptance = {
        "acceptance_no": acceptance_no,
        "sample_id": version["sample_id"],
        "station": version["station"],
        "analyte": version["analyte"],
        "version_id": version["version_id"],
        "concentration": version["concentration"],
        "concentration_text": version["concentration_text"],
        "unit": version["unit"],
        "normalized_mg_l": version["normalized_mg_l"],
        "normalized_unit": NORMALIZED_UNIT,
        "threshold_mg_l": version["threshold_mg_l"],
        "exceeds_threshold": version["exceeds_threshold"],
        "threshold_judgement": version["threshold_judgement"],
        "alert_required": version["exceeds_threshold"],
        "decision": "建议新增预警" if version["exceeds_threshold"] else "无需新增预警",
        "status": "需重核" if requires_review else "待处理",
        "returned": False,
        "release": release,
        "release_guidance": release,
        "can_continue": not requires_review,
        "requires_review": requires_review,
        "previous_acceptance_no": previous["acceptance_no"] if previous else None,
        "previous_version_id": previous["version_id"] if previous else None,
        "equivalent_versions": [],
        "batch_no": batch_no,
        "operator": operator,
        "created_at": _now(),
    }
    acceptance["processing_result"] = {
        "acceptance_no": acceptance_no,
        "version_id": version["version_id"],
        "normalized_mg_l": version["normalized_mg_l"],
        "threshold_mg_l": version["threshold_mg_l"],
        "exceeds_threshold": version["exceeds_threshold"],
        "threshold_judgement": version["threshold_judgement"],
        "decision": acceptance["decision"],
        "alert_required": acceptance["alert_required"],
        "processed_at": acceptance["created_at"],
        "note": "该处理结果已保存，即使上一轮未返回也可以按受理号追溯",
    }
    _ACCEPTANCES[acceptance_no] = acceptance
    _ACCEPTANCE_ORDER.append(acceptance_no)
    version["screening_acceptance_no"] = acceptance_no
    if previous is not None:
        previous["review_required"] = True
        previous["review_reason"] = (
            f"后续出现浓度版本 {version['version_id']}，需与本次受理一并重核"
        )
        previous["next_acceptance_no"] = acceptance_no
    return acceptance


def _resolve_version(
    *,
    version_id: Any,
    sample_id: Any,
    analyte: str,
) -> tuple[dict[str, Any] | None, str | None]:
    if version_id:
        version = _VERSIONS.get(str(version_id))
        if version is None:
            return None, f"浓度版本 {version_id} 不存在"
        return version, None
    if sample_id is None:
        return None, "请提供 concentration version（version_id）或样本号（sample_id）"
    try:
        sid = int(sample_id)
    except (TypeError, ValueError):
        return None, f"样本号 {sample_id} 不是有效整数"
    versions = [
        version for version in list_versions(sid)
        if version["analyte"] == analyte
    ]
    if not versions:
        return None, (
            f"样本 {sid} 的{analyte}浓度尚未完成单位核验，"
            "单位确认前不能生成新的赤潮预警"
        )
    return versions[-1], None


def screen(
    *,
    version_id: Any = None,
    sample_id: Any = None,
    analyte: str = PRIMARY_ANALYTE,
    unit: Any = None,
    batch_no: Any = None,
    operator: str | None = None,
) -> dict[str, Any]:
    """发起赤潮预警初筛：一个浓度版本只保留一份预警受理。"""
    analyte = str(analyte or PRIMARY_ANALYTE).strip()
    if analyte.endswith("浓度"):
        analyte = analyte[:-2]
    if analyte not in ANALYTES:
        return _failure(
            batch_no,
            [f"不支持的营养盐指标「{analyte}」"],
            operation="screening",
        )

    version, error = _resolve_version(
        version_id=version_id, sample_id=sample_id, analyte=analyte,
    )
    if error or version is None:
        return _failure(
            batch_no,
            [error or "找不到可初筛的浓度版本"],
            sample_id=int(sample_id) if sample_id not in (None, "") else None,
            operation="screening",
            message=error or "找不到可初筛的浓度版本",
        )

    correction_result: dict[str, Any] | None = None
    if unit not in (None, "") and normalize_unit(unit) != version["unit"]:
        correction_result = correct_version(
            version["version_id"], unit=unit, batch_no=batch_no, operator=operator,
        )
        if not correction_result["ok"]:
            return correction_result
        version = correction_result["version"]

    preserved = _ensure_batch(batch_no)
    existing = _acceptance_for_version(version["version_id"])
    if existing is not None:
        _touch_batch(
            preserved,
            status="重复受理",
            sample_id=version["sample_id"],
            receipt_no=version.get("receipt_no"),
            version_ids=[version["version_id"]],
            operation="screening",
        )
        return {
            "ok": True,
            "message": (
                f"浓度版本 {version['version_id']} 已受理（{existing['acceptance_no']}），"
                "重复提交不新增受理"
            ),
            "batch_no": preserved,
            "batch_status": "重复受理",
            "errors": [],
            "duplicate": True,
            "acceptance": existing,
            "version": version,
            "release_guidance": "该浓度版本已有受理，可沿前一次受理继续发布",
            "can_continue": True,
            "requires_review": bool(existing.get("requires_review")),
            "correction": correction_result,
        }

    priors = [
        acceptance for acceptance in _acceptances_for(version["sample_id"], version["analyte"])
        if acceptance["version_id"] != version["version_id"]
    ]
    previous = priors[-1] if priors else None

    if previous is not None and _equivalent(previous, version):
        # 单位写法不同但归一后的数值和阈值判断完全一致：沿用原受理。
        previous.setdefault("equivalent_versions", []).append(version["version_id"])
        previous["updated_at"] = _now()
        version["screening_acceptance_no"] = previous["acceptance_no"]
        version["equivalence_note"] = (
            f"与受理 {previous['acceptance_no']} 的浓度归一后等价，沿前一次受理继续发布"
        )
        _touch_batch(
            preserved,
            status="沿前次受理",
            sample_id=version["sample_id"],
            receipt_no=version.get("receipt_no"),
            version_ids=[version["version_id"]],
            operation="screening",
        )
        return {
            "ok": True,
            "message": (
                f"浓度版本 {version['version_id']} 与上一轮受理等价，"
                "可沿前一次受理继续发布，不新增受理"
            ),
            "batch_no": preserved,
            "batch_status": "沿前次受理",
            "errors": [],
            "duplicate": False,
            "acceptance": previous,
            "version": version,
            "release_guidance": "可沿前一次受理继续发布",
            "can_continue": True,
            "requires_review": False,
            "correction": correction_result,
        }

    acceptance = _new_acceptance(
        version,
        batch_no=preserved,
        operator=operator,
        previous=previous,
    )
    _touch_batch(
        preserved,
        status="需重核" if acceptance["requires_review"] else "已受理",
        sample_id=version["sample_id"],
        receipt_no=version.get("receipt_no"),
        version_ids=[version["version_id"]],
        operation="screening",
    )
    return {
        "ok": True,
        "message": (
            f"赤潮预警初筛完成：{acceptance['acceptance_no']}，"
            f"{acceptance['threshold_judgement']}"
        ),
        "batch_no": preserved,
        "batch_status": "需重核" if acceptance["requires_review"] else "已受理",
        "errors": [],
        "duplicate": False,
        "acceptance": acceptance,
        "version": version,
        "release_guidance": acceptance["release_guidance"],
        "can_continue": acceptance["can_continue"],
        "requires_review": acceptance["requires_review"],
        "correction": correction_result,
    }


def list_acceptances(sample_id: int | None = None) -> list[dict[str, Any]]:
    acceptances = [
        _ACCEPTANCES[acceptance_no] for acceptance_no in _ACCEPTANCE_ORDER
    ]
    if sample_id is not None:
        acceptances = [
            acceptance for acceptance in acceptances
            if acceptance["sample_id"] == sample_id
        ]
    return acceptances


def screen_sample(
    sample_id: int,
    *,
    batch_no: Any = None,
    operator: str | None = None,
) -> dict[str, Any]:
    """对一个样本里所有已完成单位核验的指标发起初筛。

    硝酸盐作为主指标返回，其余指标的结果一并附在 `analytes` 中。
    """
    versions = list_versions(sample_id)
    if not versions:
        return _failure(
            batch_no,
            [f"样本 {sample_id} 的浓度尚未完成单位核验，单位确认前不能生成新的赤潮预警"],
            sample_id=sample_id,
            operation="screening",
        )
    present = {version["analyte"] for version in versions}
    ordered = [PRIMARY_ANALYTE] + [
        analyte for analyte in ANALYTES if analyte != PRIMARY_ANALYTE and analyte in present
    ]
    results = [
        screen(
            sample_id=sample_id,
            analyte=analyte,
            batch_no=batch_no,
            operator=operator,
        )
        for analyte in ordered
        if analyte in present
    ]
    primary = next(
        (result for result in results if result["ok"] and result.get("acceptance")),
        results[0] if results else None,
    )
    if primary is None or not primary["ok"]:
        return primary or _failure(batch_no, ["没有可初筛的浓度版本"], sample_id=sample_id)
    payload = dict(primary)
    payload["analytes"] = results
    payload["batch_no"] = _ensure_batch(batch_no)
    return payload


def get_acceptance(acceptance_no: str) -> dict[str, Any] | None:
    return _ACCEPTANCES.get(acceptance_no)


def confirm_acceptance(
    acceptance_no: str,
    *,
    batch_no: Any = None,
    operator: str | None = None,
) -> dict[str, Any]:
    acceptance = _ACCEPTANCES.get(acceptance_no)
    if acceptance is None:
        return _failure(
            batch_no,
            [f"预警受理 {acceptance_no} 不存在"],
            operation="confirm",
        )
    desk = duty_desk(acceptance["sample_id"])
    preserved = _ensure_batch(batch_no)
    if acceptance.get("requires_review") or desk["review_required"]:
        _touch_batch(
            preserved,
            status="需重核",
            sample_id=acceptance["sample_id"],
            version_ids=[acceptance["version_id"]],
            operation="confirm",
        )
        return {
            "ok": False,
            "message": (
                f"受理 {acceptance_no} 不能继续确认：{desk['review_reason']}"
            ),
            "batch_no": preserved,
            "batch_status": "需重核",
            "errors": [desk["review_reason"]],
            "acceptance": acceptance,
            "duty_desk": desk,
        }
    acceptance["status"] = "已确认"
    acceptance["returned"] = True
    acceptance["confirmed_at"] = _now()
    acceptance["confirmed_by"] = operator
    _touch_batch(
        preserved,
        status="已确认",
        sample_id=acceptance["sample_id"],
        version_ids=[acceptance["version_id"]],
        operation="confirm",
    )
    return {
        "ok": True,
        "message": f"受理 {acceptance_no} 已确认，采用浓度 {acceptance['concentration']} {acceptance['unit']}",
        "batch_no": preserved,
        "batch_status": "已确认",
        "errors": [],
        "acceptance": acceptance,
        "duty_desk": desk,
    }


# ---------------------------------------------------------------------------
# 历史记录与值班台
# ---------------------------------------------------------------------------


def _legacy_determination(row: dict[str, Any]) -> dict[str, Any]:
    analytes: list[dict[str, Any]] = []
    issues: list[str] = []
    for analyte, config in ANALYTES.items():
        raw = row.get(config["field"])
        if raw in (None, ""):
            continue
        unit_raw = row.get(config["unit_field"])
        unit = normalize_unit(unit_raw)
        value = parse_decimal(raw)
        item: dict[str, Any] = {
            "analyte": analyte,
            "field": config["field"],
            "original_value": raw,
            "original_unit": unit_raw or "",
            "unit_confirmed": bool(unit),
        }
        if value is None:
            item["judgement"] = "原文不是有效数值，无法判定"
            analytes.append(item)
            continue
        if unit:
            normalized = to_mg_l(value, unit)
            threshold = threshold_for(analyte)
            exceeds, text = threshold_judgement(normalized, threshold)
            item.update({
                "basis": "按已确认单位换算",
                "normalized_mg_l": _fmt(normalized),
                "threshold_mg_l": _fmt(threshold),
                "exceeds_threshold": exceeds,
                "judgement": text,
            })
        else:
            # 历史记录没有单位，保留原口径（按 mg/L）得到的原判定。
            threshold = threshold_for(analyte)
            exceeds, text = threshold_judgement(value, threshold)
            item.update({
                "basis": "历史原文未标注单位，沿用原口径按 mg/L 复算",
                "normalized_mg_l": _fmt(value),
                "threshold_mg_l": _fmt(threshold),
                "exceeds_threshold": exceeds,
                "judgement": text,
                "warning_blocked": True,
                "warning_blocked_reason": "单位未确认，不能据此生成新的赤潮预警",
            })
            if exceeds:
                issues.append(f"{analyte}{raw}（单位未确认）原口径判定为超标")
        analytes.append(item)

    recorded_status = str(row.get("status") or "")
    recorded_abnormal = bool(row.get("abnormal"))
    return {
        "analytes": analytes,
        "issues": issues,
        "recorded_status": recorded_status,
        "recorded_abnormal": recorded_abnormal,
        "recorded_alert": recorded_status == "超标预警" or recorded_abnormal,
        "basis_note": (
            "历史记录未标注单位时保留原文和原判定；原判定仅用于追溯，"
            "单位确认前不可生成新的预警受理"
        ),
    }


def sample_history(sample_id: int) -> dict[str, Any] | None:
    current = _sample(sample_id)
    if current is None:
        return None
    # 原文与原判定固化在首次修改前的快照上；单位确认状态看当前记录。
    original = dict(_ORIGINAL_SNAPSHOTS.get(sample_id, current))
    determination = _legacy_determination(original)
    current_view = _legacy_determination(current)
    confirmed = {
        analyzed["analyte"]: bool(analyzed["unit_confirmed"])
        for analyzed in current_view["analytes"]
    }
    return {
        "sample_id": sample_id,
        "station": _station(current),
        "original_text": original,
        "original_determination": determination,
        "current_text": dict(current),
        "unit_confirmed": confirmed,
        "versions": list_versions(sample_id),
        # 按指标分别判断：至少一个指标的单位已确认，就可以对该指标发起初筛；
        # 未确认单位的历史读数只能查原文和原判定。
        "can_generate_new_warning": any(confirmed.values()),
        "note": determination["basis_note"],
    }


def primary_version(sample_id: int) -> dict[str, Any] | None:
    """值班台采用的浓度：该样本最近核验的硝酸盐版本，没有则取最近版本。"""
    versions = list_versions(sample_id)
    if not versions:
        return None
    nitrate = [version for version in versions if version["analyte"] == PRIMARY_ANALYTE]
    return (nitrate or versions)[-1]


def duty_desk(sample_id: int) -> dict[str, Any]:
    row = _sample(sample_id)
    if row is None:
        return {
            "sample_id": sample_id,
            "found": False,
            "message": f"营养盐样本 {sample_id} 不存在",
            "versions": [],
            "acceptances": [],
            "review_required": False,
            "can_continue_confirm": False,
            "adopted_concentration": None,
            "previous_unreturned_acceptance": None,
        }

    versions = list_versions(sample_id)
    pending_versions = [version for version in versions if version["valid"] and version["pending"]]
    acceptances = _acceptances_for(sample_id)
    latest_acceptance = acceptances[-1] if acceptances else None
    latest_version = pending_versions[-1] if pending_versions else (versions[-1] if versions else None)

    # 同一指标出现多个归一后数值不同的有效待处理版本 -> 必须重核。
    conflicts: list[str] = []
    analytes = {version["analyte"] for version in pending_versions}
    for analyte in sorted(analytes):
        group = [version for version in pending_versions if version["analyte"] == analyte]
        judgements = {(version["normalized_mg_l"], version["exceeds_threshold"]) for version in group}
        if len(judgements) > 1:
            conflicts.append(
                f"{analyte}存在 {len(group)} 个有效待处理版本："
                + "、".join(
                    f"{version['version_id']}={version['concentration']} {version['unit']}"
                    for version in group
                )
            )
    review_required = bool(conflicts) or bool(latest_acceptance and latest_acceptance.get("requires_review"))

    # 值班台采用该样本最近核验的硝酸盐浓度版本。
    adopted = primary_version(sample_id) or latest_version

    previous_unreturned = None
    for acceptance in reversed(acceptances):
        if not acceptance.get("returned"):
            previous_unreturned = acceptance
            break

    if review_required:
        reason = "；".join(conflicts) or latest_acceptance["release_guidance"]
        can_continue = False
        next_action = "需重核后再确认"
    elif not versions:
        reason = "该样本尚未完成浓度单位核验"
        can_continue = False
        next_action = "先完成浓度核验"
    else:
        reason = "只有一个有效待处理浓度版本，可继续确认"
        can_continue = True
        next_action = "可继续确认"

    adopted_payload = None
    if adopted is not None:
        adopted_payload = {
            "version_id": adopted["version_id"],
            "analyte": adopted["analyte"],
            "concentration": adopted["concentration"],
            "unit": adopted["unit"],
            "normalized_mg_l": adopted["normalized_mg_l"],
            "threshold_mg_l": adopted["threshold_mg_l"],
            "exceeds_threshold": adopted["exceeds_threshold"],
            "threshold_judgement": adopted["threshold_judgement"],
            "state": adopted["state"],
            "source": adopted["source"],
        }

    return {
        "sample_id": sample_id,
        "found": True,
        "station": _station(row),
        "versions": versions,
        "valid_pending_versions": pending_versions,
        "valid_pending_version_count": len(pending_versions),
        "acceptances": acceptances,
        "latest_acceptance": latest_acceptance,
        "previous_unreturned_acceptance": previous_unreturned,
        "review_required": review_required,
        "review_reason": reason,
        "can_continue_confirm": can_continue,
        "next_action": next_action,
        "adopted_concentration": adopted_payload,
    }


# ---------------------------------------------------------------------------
# 入参提取工具（供通用资源路由复用）
# ---------------------------------------------------------------------------


def values_have_units(values: dict[str, Any]) -> bool:
    return any(
        str(values.get(config["unit_field"]) or "").strip()
        for config in ANALYTES.values()
    )


def thresholds_document() -> dict[str, Any]:
    return {
        "normalized_unit": NORMALIZED_UNIT,
        "comparison": "严格大于（strictly greater than）",
        "conversion": {"1 mg/L": "1000 μg/L"},
        "analytes": {
            analyte: {
                "field": config["field"],
                "unit_field": config["unit_field"],
                "threshold_mg_l": config["threshold"],
            }
            for analyte, config in ANALYTES.items()
        },
        "examples": [
            {
                "concentration": "500",
                "unit": "μg/L",
                "normalized_mg_l": "0.5",
                "threshold_mg_l": "0.5",
                "exceeds_threshold": False,
                "explanation": "500 μg/L 与 0.50 mg/L 等价，二者都不属于严格大于 0.50",
            },
            {
                "concentration": "0.50",
                "unit": "mg/L",
                "normalized_mg_l": "0.5",
                "threshold_mg_l": "0.5",
                "exceeds_threshold": False,
                "explanation": "等于阈值不算严格大于",
            },
            {
                "concentration": "550",
                "unit": "μg/L",
                "normalized_mg_l": "0.55",
                "threshold_mg_l": "0.5",
                "exceeds_threshold": True,
                "explanation": "换算为 0.55 mg/L，严格大于 0.50",
            },
        ],
    }
