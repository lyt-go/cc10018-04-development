"""营养盐监测领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from typing import Any

from app.services import concentration_review
from app.services.base import BaseModuleService


class NutrientMonitorService(BaseModuleService):
    MODULE = "nutrient_monitor"
    ENTITY = "营养盐数据"
    OPERATION_TERM = "采集水样"
    LIST_FIELDS = [
        "监测站点",
        "硝酸盐浓度", "硝酸盐浓度单位",
        "磷酸盐浓度", "磷酸盐浓度单位",
        "硅酸盐浓度", "硅酸盐浓度单位",
        "氨氮浓度", "氨氮浓度单位",
        "采样深度", "监测时间", "备注说明",
    ]
    REQUIRED_FIELDS = ["监测站点", "硝酸盐浓度", "磷酸盐浓度"]
    STATUS_ORDER = ["待采集", "已采集", "已分析", "超标预警"]
    ACTION_RULES = {"采集水样": "已采集", "提交数据": "已分析", "标记预警": "超标预警"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 标记预警必须能追到已确认单位的浓度版本和归一后的阈值判断；
        # 历史无单位记录在补录单位前不能直接生成预警。
        if action == "标记预警":
            versions = concentration_review.list_versions(entry_id)
            if not versions:
                return None, (
                    f"营养盐数据 {entry_id} 尚未完成浓度单位核验，"
                    "单位确认前不能生成新的赤潮预警"
                )
            entry, message = super().run_action(entry_id, action)
            if entry is None:
                return entry, message
            primary = concentration_review.primary_version(entry_id) or versions[-1]
            entry["预警浓度版本"] = primary["version_id"]
            entry["归一浓度_mg_L"] = primary["normalized_mg_l"]
            entry["阈值判断"] = primary["threshold_judgement"]
            return entry, f"{message}（浓度版本 {primary['version_id']}，{primary['threshold_judgement']}）"
        return super().run_action(entry_id, action)
