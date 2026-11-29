"""营养盐浓度单位核验 → 赤潮预警初筛的集成测试。

覆盖：单位归一、严格大于阈值、重复受理、单位更正后的双版本、批号保留、
历史无单位记录以及值班台追溯。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import concentration_review
from app.store import store

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_state():
    """每个用例使用独立的内存状态，避免编号、版本和种子数据互相污染。"""
    nutrient_rows = [dict(row) for row in store.rows("nutrient_monitor")]
    concentration_review._VERSIONS.clear()
    concentration_review._VERSION_ORDER.clear()
    concentration_review._ACCEPTANCES.clear()
    concentration_review._ACCEPTANCE_ORDER.clear()
    concentration_review._RECEIPTS.clear()
    concentration_review._BATCHES.clear()
    concentration_review._ORIGINAL_SNAPSHOTS.clear()
    concentration_review._SEQ.update({"version": 0, "receipt": 0, "acceptance": 0, "batch": 0})
    yield
    store.rows("nutrient_monitor").clear()
    store.rows("nutrient_monitor").extend(nutrient_rows)


def _register(concentration: str, unit: str, batch: str = "B-T1", station: str = "黄海站"):
    resp = client.post("/api/nutrient_monitor/review", json={
        "values": {
            "监测站点": station,
            "硝酸盐浓度": concentration,
            "硝酸盐浓度单位": unit,
        },
        "batch_no": batch,
    })
    assert resp.status_code == 200
    return resp.json()


def _screen_version(version_id: str, batch: str = "B-S1", **extra):
    payload = {"version_id": version_id, "batch_no": batch, **extra}
    resp = client.post("/api/red_tide_alert/screenings", json=payload)
    assert resp.status_code == 200
    return resp.json()


class TestUnitNormalization:
    def test_unit_aliases(self):
        assert concentration_review.normalize_unit("ug/L") == "μg/L"
        assert concentration_review.normalize_unit("µg/L") == "μg/L"
        assert concentration_review.normalize_unit(" μm/L ") is None
        assert concentration_review.normalize_unit("mg/L") == "mg/L"
        assert concentration_review.normalize_unit("毫克/升") == "mg/L"
        assert concentration_review.normalize_unit("") is None

    def test_500_ug_l_equals_050_mg_l_and_is_not_greater(self):
        result = _register("500", "μg/L")
        assert result["ok"]
        determination = result["receipt"]["threshold_determination"]
        assert determination["normalized_mg_l"] == "0.5"
        assert determination["threshold_mg_l"] == "0.5"
        assert determination["exceeds_threshold"] is False

        mg = _register("0.50", "mg/L", batch="B-T2")
        assert mg["ok"]
        assert mg["receipt"]["threshold_determination"]["exceeds_threshold"] is False

    def test_550_ug_l_exceeds(self):
        result = _register("550", "μg/L")
        determination = result["receipt"]["threshold_determination"]
        assert determination["normalized_mg_l"] == "0.55"
        assert determination["exceeds_threshold"] is True

    def test_missing_unit_fails_and_keeps_batch(self):
        resp = client.post("/api/nutrient_monitor/review", json={
            "values": {"监测站点": "黄海站", "硝酸盐浓度": "0.6"},
            "batch_no": "B-KEEP-1",
        })
        data = resp.json()
        assert data["ok"] is False
        assert data["batch_no"] == "B-KEEP-1"
        assert data["batch_status"] == "校验失败"
        assert any("单位" in error for error in data["errors"])

        batches = client.get("/api/nutrient_monitor/batches/B-KEEP-1").json()
        assert batches["status"] == "校验失败"
        assert batches["attempts"] == 1

    def test_retry_same_batch_after_failure(self):
        bad = client.post("/api/nutrient_monitor/review", json={
            "values": {"监测站点": "黄海站", "硝酸盐浓度": "0.6"},
            "batch_no": "B-RETRY",
        }).json()
        assert bad["ok"] is False

        good = client.post("/api/nutrient_monitor/review", json={
            "sample_id": 1,
            "values": {"硝酸盐浓度": "0.6", "硝酸盐浓度单位": "mg/L"},
            "batch_no": "B-RETRY",
        }).json()
        assert good["ok"] is True
        assert good["batch_no"] == "B-RETRY"
        assert good["batch_status"] == "已核验"

        batch = client.get("/api/nutrient_monitor/batches/B-RETRY").json()
        assert batch["attempts"] == 2
        assert batch["status"] == "已核验"


class TestAcceptanceDedup:
    def test_same_version_gets_one_acceptance(self):
        receipt = _register("550", "μg/L")
        version_id = receipt["receipt"]["primary_version_id"]

        first = _screen_version(version_id)
        second = _screen_version(version_id, batch="B-S2")

        assert first["acceptance"]["acceptance_no"] == second["acceptance"]["acceptance_no"]
        assert second["duplicate"] is True
        items = client.get("/api/red_tide_alert/screenings").json()["items"]
        assert len(items) == 1
        assert items[0]["version_id"] == version_id

    def test_resubmitted_equivalent_reading_reuses_version_and_acceptance(self):
        first = _register("550", "μg/L")
        version_id = first["receipt"]["primary_version_id"]
        acceptance = _screen_version(version_id)["acceptance"]

        # 相同浓度和单位重新核验 -> 复用同一浓度版本。
        again = client.post("/api/nutrient_monitor/review", json={
            "sample_id": first["receipt"]["sample_id"],
            "values": {"硝酸盐浓度": "550", "硝酸盐浓度单位": "μg/L"},
            "batch_no": "B-AGAIN",
        }).json()
        assert again["receipt"]["primary_version_id"] == version_id
        assert again["reused_versions"][0]["version_id"] == version_id

        repeat = _screen_version(version_id, batch="B-AGAIN-2")
        assert repeat["acceptance"]["acceptance_no"] == acceptance["acceptance_no"]
        assert len(client.get("/api/red_tide_alert/screenings").json()["items"]) == 1

    def test_equivalent_units_do_not_create_second_acceptance(self):
        first = _register("500", "μg/L")
        acceptance = _screen_version(first["receipt"]["primary_version_id"])["acceptance"]
        assert acceptance["exceeds_threshold"] is False

        second = client.post("/api/nutrient_monitor/review", json={
            "sample_id": first["receipt"]["sample_id"],
            "values": {"硝酸盐浓度": "0.50", "硝酸盐浓度单位": "mg/L"},
            "batch_no": "B-T2",
        }).json()
        version_id = second["receipt"]["primary_version_id"]
        result = _screen_version(version_id)

        assert result["acceptance"]["acceptance_no"] == acceptance["acceptance_no"]
        assert result["duplicate"] is False
        assert result["can_continue"] is True
        assert len(client.get("/api/red_tide_alert/screenings").json()["items"]) == 1


class TestCorrectionDualVersions:
    def test_correction_creates_two_valid_pending_versions(self):
        receipt = _register("550", "μg/L")
        original_version = receipt["receipt"]["primary_version_id"]
        original_acceptance = _screen_version(original_version)["acceptance"]

        # 更正单位后同一份样本出现第二个有效待处理版本。
        corrected = client.post(
            f"/api/nutrient_monitor/versions/{original_version}/correct",
            json={"unit": "mg/L", "batch_no": "B-FIX-1"},
        ).json()
        assert corrected["ok"]
        new_version = corrected["version"]
        assert new_version["version_id"] != original_version
        assert new_version["unit"] == "mg/L"
        assert new_version["normalized_mg_l"] == "550"

        versions = client.get(
            f"/api/nutrient_monitor/{receipt['receipt']['sample_id']}/versions",
        ).json()["items"]
        assert {version["version_id"] for version in versions} >= {original_version, new_version["version_id"]}
        assert all(version["valid"] for version in versions)
        assert all(version["pending"] for version in versions)

        old = next(version for version in versions if version["version_id"] == original_version)
        assert old["superseded_by"] == new_version["version_id"]
        # 旧版本仍保留原受理。
        assert old["screening_acceptance_no"] == original_acceptance["acceptance_no"]

    def test_screening_with_unit_correction_requires_review(self):
        receipt = _register("550", "μg/L")
        original_version = receipt["receipt"]["primary_version_id"]
        first = _screen_version(original_version)["acceptance"]

        result = _screen_version(original_version, batch="B-FIX-S", unit="mg/L")

        assert result["ok"]
        assert result["requires_review"] is True
        assert result["can_continue"] is False
        assert result["acceptance"]["acceptance_no"] != first["acceptance_no"]
        assert "需重核" in result["release_guidance"]
        assert result["acceptance"]["version_id"] == result["version"]["version_id"]

        stale = client.get(f"/api/red_tide_alert/screenings/{first['acceptance_no']}").json()
        assert stale["acceptance"]["returned"] is False

    def test_confirm_blocked_when_two_pending_versions(self):
        receipt = _register("550", "μg/L")
        original_version = receipt["receipt"]["primary_version_id"]
        first = _screen_version(original_version)["acceptance"]
        _screen_version(original_version, batch="B-FIX-S", unit="mg/L")

        confirm = client.post(
            f"/api/red_tide_alert/screenings/{first['acceptance_no']}/confirm",
            json={"batch_no": "B-CFM"},
        ).json()
        assert confirm["ok"] is False
        assert confirm["batch_status"] == "需重核"
        assert "有效待处理版本" in confirm["message"]

    def test_duty_desk_reports_adopted_concentration_and_versions(self):
        receipt = _register("550", "μg/L")
        original_version = receipt["receipt"]["primary_version_id"]
        _screen_version(original_version)
        _screen_version(original_version, batch="B-FIX-S", unit="mg/L")
        sample_id = receipt["receipt"]["sample_id"]

        desk = client.get(f"/api/red_tide_alert/duty-desk/{sample_id}").json()
        assert desk["found"] is True
        assert desk["valid_pending_version_count"] == 2
        assert desk["review_required"] is True
        assert desk["can_continue_confirm"] is False
        assert desk["adopted_concentration"]["version_id"] != original_version
        assert desk["adopted_concentration"]["unit"] == "mg/L"
        assert desk["adopted_concentration"]["normalized_mg_l"] == "550"
        original = next(
            item for item in desk["acceptances"]
            if item["version_id"] == original_version
        )
        assert original["returned"] is False
        assert original["processing_result"]["version_id"] == original_version
        assert desk["previous_unreturned_acceptance"]["returned"] is False

    def test_acceptance_traces_unique_version_and_threshold(self):
        receipt = _register("550", "μg/L")
        version_id = receipt["receipt"]["primary_version_id"]
        acceptance = _screen_version(version_id)["acceptance"]

        assert acceptance["version_id"] == version_id
        assert acceptance["normalized_mg_l"] == "0.55"
        assert acceptance["threshold_mg_l"] == "0.5"
        assert acceptance["exceeds_threshold"] is True
        assert acceptance["alert_required"] is True

        detail = client.get(f"/api/red_tide_alert/screenings/{acceptance['acceptance_no']}").json()
        assert detail["processing_result"]["version_id"] == version_id


class TestLegacyRecords:
    def test_history_keeps_original_text_and_determination(self):
        history = client.get("/api/nutrient_monitor/history/1").json()
        assert history["original_text"]["硝酸盐浓度"] == "0.35"
        nitrate = next(
            item for item in history["original_determination"]["analytes"]
            if item["analyte"] == "硝酸盐"
        )
        assert nitrate["unit_confirmed"] is False
        assert nitrate["warning_blocked"] is True
        assert history["can_generate_new_warning"] is False

    def test_legacy_sample_cannot_start_new_screening(self):
        result = client.post("/api/red_tide_alert/screenings", json={
            "sample_id": 1,
            "batch_no": "B-LEG",
        }).json()
        assert result["ok"] is False
        assert result["batch_no"] == "B-LEG"
        assert "单位" in result["message"]

    def test_mark_alert_action_blocked_without_units(self):
        result = client.post(
            "/api/nutrient_monitor/1/actions", json={"action": "标记预警"},
        ).json()
        assert result["ok"] is False
        assert "单位核验" in result["message"]

    def test_units_can_be_confirmed_later_and_original_judgement_kept(self):
        legacy = client.get("/api/nutrient_monitor/history/1").json()
        original_nitrate = legacy["original_text"]["硝酸盐浓度"]

        confirmed = client.post("/api/nutrient_monitor/review", json={
            "sample_id": 1,
            "values": {"硝酸盐浓度": original_nitrate, "硝酸盐浓度单位": "mg/L"},
            "batch_no": "B-CONFIRM",
        }).json()
        assert confirmed["ok"]

        history = client.get("/api/nutrient_monitor/history/1").json()
        assert history["original_text"]["硝酸盐浓度"] == original_nitrate
        assert history["unit_confirmed"]["硝酸盐"] is True
        assert history["original_determination"]["analytes"][0]["unit_confirmed"] is False


class TestPipelineUnitAwareness:
    def test_pipeline_uses_units(self):
        # 种子数据没有单位，按历史口径仍能给出富营养化风险，不会因字符串比较误判。
        resp = client.get("/api/pipeline/analysis-chain?station=黄海监测站")
        assert resp.status_code == 200
        data = resp.json()
        nutrient_nodes = [node for node in data["chain"] if node["module"] == "nutrient_monitor"]
        assert nutrient_nodes
        assert all("unit_confirmed" in node for node in nutrient_nodes)
