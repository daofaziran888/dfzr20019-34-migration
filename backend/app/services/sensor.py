"""传感器注册领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class SensorService(BaseModuleService):
    MODULE = "sensor"
    ENTITY = "传感器"
    OPERATION_TERM = "注册传感器"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "传感器编号", "安装桥段", "测量类型", "采样频率", "登记编号",
        "负责人", "生效版本", "备注说明", "时区",
    ]
    REQUIRED_FIELDS = ["传感器编号", "安装桥段", "测量类型"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"注册传感器": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict) -> tuple[dict | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is not None and entry.get("时区"):
            # 登记传感器时同步 v2 设备时区台账：旧版无时区读数据此还原，
            # 未登记时区的设备其存量记录一律进入待核，绝不套用服务器时区。
            from app.timev2 import time_service

            try:
                sync = time_service.register_device(
                    device_id=str(entry["传感器编号"]),
                    timezone=str(entry["时区"]),
                    name=str(entry["传感器编号"]),
                    segment=entry.get("安装桥段"),
                )
                entry["时区登记"] = {
                    "timezone": str(entry["时区"]),
                    "resolved_pending": sync["resolved_pending"],
                }
            except Exception as exc:  # noqa: BLE001 - 非法时区不阻断资料登记，留警告待核
                entry["时区登记警告"] = str(exc)
        return entry, missing
