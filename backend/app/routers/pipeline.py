"""跨模块数据流分析管道：水质监测→营养盐→赤潮预警→生物多样性→评价报告。

提供跨模块数据关联分析，支持从监测站点逐级追溯至最终评估报告。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.services import concentration_review, service_for, SERVICES

router = APIRouter(prefix="/api/pipeline", tags=["跨模块数据流"])


def _safe_float(val: Any) -> float:
    try:
        return float(val)
    except (ValueError, TypeError):
        return 0.0


def _fmt_decimal(value: Any) -> str:
    from decimal import Decimal
    return format(Decimal(str(value)).normalize(), "f")


def _all_rows(module_key: str) -> list[dict[str, Any]]:
    svc = service_for(module_key)
    if svc is None:
        return []
    rows, _ = svc.list_entries(size=10000)
    return rows


@router.get("/analysis-chain")
def analysis_chain(station: str = Query(..., description="监测站点名称")) -> dict[str, Any]:
    """从站点出发，按业务链追溯：水质→营养盐→赤潮→生物多样性→评价报告。"""
    chain: list[dict[str, Any]] = []
    alerts: list[str] = []
    summary_severity = "正常"

    water_rows = _all_rows("water_quality")
    nutrient_rows = _all_rows("nutrient_monitor")
    red_tide_rows = _all_rows("red_tide_alert")
    bio_rows = _all_rows("biodiversity_index")
    report_rows = _all_rows("assessment_report")
    sediment_rows = _all_rows("sediment_analysis")
    pollution_rows = _all_rows("pollution_source")

    # 1. 水质监测 → 营养盐监测
    station_water = [r for r in water_rows if station in str(r.get("监测站点", ""))]
    station_nutrient = [r for r in nutrient_rows if station in str(r.get("监测站点", ""))]
    station_sediment = [r for r in sediment_rows if station in str(r.get("采样站点", ""))]
    station_pollution = [r for r in pollution_rows if station in str(r.get("排查区域", ""))]

    # 2. 分析水质异常
    for wr in station_water:
        ph = _safe_float(wr.get("pH值"))
        do_val = _safe_float(wr.get("溶解氧"))
        turbidity = _safe_float(wr.get("浊度"))
        issues = []
        if ph < 6.5 or ph > 8.5:
            issues.append(f"pH值{ph}超出正常范围[6.5,8.5]")
            alerts.append(f"水质异常(pH={ph})")
        if do_val < 4.0:
            issues.append(f"溶解氧{do_val}mg/L低于4.0mg/L阈值")
            alerts.append(f"低氧预警(DO={do_val})")
        if turbidity > 25.0:
            issues.append(f"浊度{turbidity}NTU超过25NTU阈值")

        chain.append({
            "module": "water_quality",
            "name": "水质监测",
            "record_id": wr.get("id"),
            "status": wr.get("status"),
            "data": {k: wr.get(k) for k in ["水温读数", "盐度读数", "溶解氧", "pH值", "浊度"]},
            "issues": issues,
        })

    # 3. 营养盐超标分析（按实际计量单位换算到 mg/L 后再做严格大于比较）
    for nr in station_nutrient:
        readings = {
            analyte: concentration_review.reading_mg_l(nr, analyte)
            for analyte in concentration_review.ANALYTES
        }
        nitrate, nitrate_meta = readings["硝酸盐"]
        phosphate, phosphate_meta = readings["磷酸盐"]
        ammonia, ammonia_meta = readings["氨氮"]
        nutrient_issues = []
        if nitrate is not None and nitrate > concentration_review.threshold_for("硝酸盐"):
            if nitrate_meta["unit_confirmed"]:
                nutrient_issues.append(
                    f"硝酸盐{nr.get('硝酸盐浓度')}{nr.get('硝酸盐浓度单位')}"
                    f"（归一{_fmt_decimal(nitrate)}mg/L）严格大于0.5mg/L富营养化阈值"
                )
                alerts.append(f"营养盐超标(硝酸盐={_fmt_decimal(nitrate)}mg/L)")
            else:
                # 历史无单位记录：只展示原判定，不进入新的预警通道。
                nutrient_issues.append(
                    f"硝酸盐{nr.get('硝酸盐浓度')}（单位未确认，原判定按mg/L口径超标；确认前不生成新预警）"
                )
        if phosphate is not None and phosphate > concentration_review.threshold_for("磷酸盐"):
            if phosphate_meta["unit_confirmed"]:
                nutrient_issues.append(
                    f"磷酸盐{nr.get('磷酸盐浓度')}{nr.get('磷酸盐浓度单位')}"
                    f"（归一{_fmt_decimal(phosphate)}mg/L）严格大于0.03mg/L阈值"
                )
                alerts.append(f"营养盐超标(磷酸盐={_fmt_decimal(phosphate)}mg/L)")
            else:
                nutrient_issues.append(
                    f"磷酸盐{nr.get('磷酸盐浓度')}（单位未确认，原判定按mg/L口径超标；确认前不生成新预警）"
                )
        if (
            ammonia is not None
            and ammonia_meta["unit_confirmed"]
            and ammonia > concentration_review.threshold_for("氨氮")
        ):
            nutrient_issues.append(
                f"氨氮{nr.get('氨氮浓度')}{nr.get('氨氮浓度单位')}"
                f"（归一{_fmt_decimal(ammonia)}mg/L）严格大于0.1mg/L阈值"
            )

        unconfirmed = [
            analyte for analyte, (_, meta) in readings.items()
            if meta.get("original_value") not in (None, "") and not meta.get("unit_confirmed")
        ]
        chain.append({
            "module": "nutrient_monitor",
            "name": "营养盐监测",
            "record_id": nr.get("id"),
            "status": nr.get("status"),
            "data": {k: nr.get(k) for k in ["硝酸盐浓度", "硝酸盐浓度单位", "磷酸盐浓度", "磷酸盐浓度单位", "硅酸盐浓度", "氨氮浓度", "采样深度"]},
            "issues": nutrient_issues,
            "unit_confirmed": not unconfirmed,
            "unconfirmed_analytes": unconfirmed,
            "eutrophication_risk": "高" if (
                (nitrate is not None and nitrate > concentration_review.threshold_for("硝酸盐"))
                or (phosphate is not None and phosphate > concentration_review.threshold_for("磷酸盐"))
            ) else "低",
        })

    # 4. 赤潮预警关联（按海域模糊匹配）
    # 从站点名生成可能的区域关键词
    area_keywords = {station}
    for suffix in ("监测站", "站", "观测站", "测量站"):
        if station.endswith(suffix):
            area_keywords.add(station[:-len(suffix)])
            break
    # 同时按海域关键字（如黄海、东海）尝试匹配站名中含有的海域名
    for sea in ("黄海", "东海", "南海", "渤海", "北部湾"):
        if sea in station:
            area_keywords.add(sea)

    station_red_tide = []
    for rt in red_tide_rows:
        area = str(rt.get("发生海域", ""))
        if any(kw in area for kw in area_keywords) or station in area:
            station_red_tide.append(rt)

    for rt in station_red_tide:
        chain.append({
            "module": "red_tide_alert",
            "name": "赤潮预警",
            "record_id": rt.get("id"),
            "status": rt.get("status"),
            "data": {k: rt.get(k) for k in ["发生海域", "优势藻种", "藻密度", "影响面积", "持续天数"]},
            "active": rt.get("status") in ("持续中", "已上报"),
        })
        if rt.get("status") in ("持续中", "已上报"):
            alerts.append(f"赤潮预警({rt.get('优势藻种')},{rt.get('发生海域')})")

    # 5. 生物多样性评估
    station_bio = []
    for br in bio_rows:
        area = str(br.get("评估区域", ""))
        if any(kw in area for kw in area_keywords) or station in area:
            station_bio.append(br)

    for br in station_bio:
        shannon = _safe_float(br.get("Shannon指数"))
        simpson = _safe_float(br.get("Simpson指数"))
        bio_issues = []
        if shannon < 2.0:
            bio_issues.append(f"Shannon指数{shannon}<2.0，生物多样性偏低")
            alerts.append(f"生物多样性偏低(Shannon={shannon})")
        if simpson > 0.3:
            bio_issues.append(f"Simpson指数{simpson}>0.3，优势种过于集中")

        chain.append({
            "module": "biodiversity_index",
            "name": "生物多样性评估",
            "record_id": br.get("id"),
            "status": br.get("status"),
            "data": {k: br.get(k) for k in ["Shannon指数", "Simpson指数", "物种丰富度", "均匀度指数"]},
            "issues": bio_issues,
        })

    # 6. 沉积物分析
    for sr in station_sediment:
        oc = _safe_float(sr.get("有机碳含量"))
        sed_issues = []
        if oc > 3.0:
            sed_issues.append(f"有机碳含量{oc}%超过3.0%阈值")

        chain.append({
            "module": "sediment_analysis",
            "name": "沉积物分析",
            "record_id": sr.get("id"),
            "status": sr.get("status"),
            "data": {k: sr.get(k) for k in ["采样深度", "粒度组成", "有机碳含量", "重金属指标"]},
            "issues": sed_issues,
        })

    # 7. 污染源排查
    for pr in station_pollution:
        chain.append({
            "module": "pollution_source",
            "name": "污染源排查",
            "record_id": pr.get("id"),
            "status": pr.get("status"),
            "data": {k: pr.get(k) for k in ["污染类型", "疑似来源", "污染程度"]},
            "issues": [f"{pr.get('污染类型')}污染({pr.get('污染程度')})"] if pr.get("污染程度") in ("严重", "中等") else [],
        })

    # 8. 评价报告
    station_reports = []
    for rep in report_rows:
        area = str(rep.get("评价海域", ""))
        if any(kw in area for kw in area_keywords) or station in area:
            station_reports.append(rep)

    for rep in station_reports:
        chain.append({
            "module": "assessment_report",
            "name": "评价报告",
            "record_id": rep.get("id"),
            "status": rep.get("status"),
            "data": {k: rep.get(k) for k in ["报告标题", "监测周期", "评价海域", "环境等级", "主要结论"]},
        })

    # 汇总
    if len(alerts) >= 3:
        summary_severity = "严重"
    elif len(alerts) >= 1:
        summary_severity = "关注"
    elif any(c.get("eutrophication_risk") == "高" for c in chain):
        summary_severity = "关注"

    return {
        "station": station,
        "chain": chain,
        "alerts": alerts,
        "alert_count": len(alerts),
        "summary_severity": summary_severity,
        "total_modules_analyzed": len(set(c["module"] for c in chain)),
    }


@router.get("/station-health")
def station_health_summary(station: str = Query(...)) -> dict[str, Any]:
    """站点健康度综合评估：汇总水质、营养盐、生物多样性等多维度指标。"""
    water_rows = _all_rows("water_quality")
    nutrient_rows = _all_rows("nutrient_monitor")
    bio_rows = _all_rows("biodiversity_index")
    red_tide_rows = _all_rows("red_tide_alert")

    station_water = [r for r in water_rows if station in str(r.get("监测站点", ""))]
    station_nutrient = [r for r in nutrient_rows if station in str(r.get("监测站点", ""))]
    station_bio = [r for r in bio_rows if station in str(r.get("评估区域", ""))]

    # 如果找不到任何数据，返回满分（健康）
    if not station_water and not station_nutrient and not station_bio:
        scores = {"water_quality": 100, "nutrient": 100, "biodiversity": 100, "red_tide_risk": 0}
        return {
            "station": station,
            "scores": scores,
            "overall_health": 100.0,
            "status": "健康",
            "red_tide_active": False,
        }

    scores = {
        "water_quality": 100,
        "nutrient": 100,
        "biodiversity": 100,
        "red_tide_risk": 0,
    }

    for wr in station_water:
        ph = _safe_float(wr.get("pH值"))
        do_val = _safe_float(wr.get("溶解氧"))
        if ph < 6.5 or ph > 8.5:
            scores["water_quality"] -= 20
        if do_val < 4.0:
            scores["water_quality"] -= 25

    for nr in station_nutrient:
        nitrate, _ = concentration_review.reading_mg_l(nr, "硝酸盐")
        phosphate, _ = concentration_review.reading_mg_l(nr, "磷酸盐")
        if nitrate is not None and nitrate > concentration_review.threshold_for("硝酸盐"):
            scores["nutrient"] -= 25
        if phosphate is not None and phosphate > concentration_review.threshold_for("磷酸盐"):
            scores["nutrient"] -= 25

    for br in station_bio:
        shannon = _safe_float(br.get("Shannon指数"))
        if shannon < 2.0:
            scores["biodiversity"] -= 30

    total_score = sum(scores.values()) / len(scores)

    return {
        "station": station,
        "scores": scores,
        "overall_health": round(total_score, 1),
        "status": "健康" if total_score >= 80 else ("一般" if total_score >= 60 else "需要关注"),
        "red_tide_active": any(
            station in str(r.get("发生海域", "")) and r.get("status") in ("持续中", "已上报")
            for r in red_tide_rows
        ),
    }


@router.get("/module-dependencies")
def module_dependencies() -> dict[str, Any]:
    """返回模块间数据依赖关系图，供前端展示跨模块交互。"""
    dependencies = [
        {"source": "water_quality", "target": "nutrient_monitor", "relation": "水质数据→营养盐分析", "artifact": "监测站点"},
        {"source": "nutrient_monitor", "target": "red_tide_alert", "relation": "营养盐超标→赤潮预警", "artifact": "海域"},
        {"source": "water_quality", "target": "red_tide_alert", "relation": "水质恶化→赤潮形成", "artifact": "海域"},
        {"source": "plankton_survey", "target": "biodiversity_index", "relation": "浮游生物数据→多样性计算", "artifact": "物种丰度"},
        {"source": "benthos_survey", "target": "biodiversity_index", "relation": "底栖生物数据→多样性计算", "artifact": "物种丰度"},
        {"source": "biodiversity_index", "target": "assessment_report", "relation": "多样性评估→环境评价", "artifact": "评估区域"},
        {"source": "water_quality", "target": "assessment_report", "relation": "水质数据→环境评价", "artifact": "监测站点"},
        {"source": "sediment_analysis", "target": "assessment_report", "relation": "沉积物分析→环境评价", "artifact": "采样站点"},
        {"source": "pollution_source", "target": "assessment_report", "relation": "污染排查→环境评价", "artifact": "排查区域"},
        {"source": "equipment_deploy", "target": "data_calibration", "relation": "设备部署→仪器校准", "artifact": "仪器编号"},
        {"source": "meteorological_obs", "target": "model_simulation", "relation": "气象数据→模型输入", "artifact": "观测站点"},
        {"source": "current_measure", "target": "model_simulation", "relation": "海流数据→模型输入", "artifact": "测量站点"},
        {"source": "research_voyage", "target": "model_simulation", "relation": "航次数据→模型验证", "artifact": "调查海域"},
        {"source": "station_register", "target": "water_quality", "relation": "站点登记→水质监测", "artifact": "站点编号"},
        {"source": "station_register", "target": "equipment_deploy", "relation": "站点登记→设备部署", "artifact": "站点编号"},
        {"source": "habitat_map", "target": "assessment_report", "relation": "栖息地制图→环境评价", "artifact": "覆盖海域"},
        {"source": "cooperation_unit", "target": "research_voyage", "relation": "协作单位→调查航次", "artifact": "联系人"},
        {"source": "research_voyage", "target": "assessment_report", "relation": "航次数据→评价报告编制", "artifact": "调查海域"},
    ]
    return {"dependencies": dependencies, "chain_description": "海洋环境监测数据分析系统跨模块数据流"}