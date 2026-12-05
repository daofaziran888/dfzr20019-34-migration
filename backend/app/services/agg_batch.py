"""归集批次领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

分析员提交/确认归集批次时，额外调用时间协议 v2 对账引擎：把数据库中
无时区旧字段与带时区 RFC3339 新报文关联到同一桥段窗口，同一采样瞬间的
两种表示只计一个有效样本，并把可核样本清单作为回执固化到批次记录。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class AggBatchService(BaseModuleService):
    MODULE = "agg_batch"
    ENTITY = "归集批次"
    OPERATION_TERM = "生成批次"
    ACTION_HOLD = None
    LIST_FIELDS = ["覆盖桥段", "时间窗口", "采读数", "批次状态", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["覆盖桥段", "时间窗口", "采读数"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"生成批次": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id: int, action: str) -> tuple[dict | None, str]:
        entry, message = super()._run_action(entry_id, action)
        if entry is not None and action in ("提交确认", "生成批次"):
            from app.timev2 import time_service

            receipt = time_service.reconcile_generic_batch(entry)
            entry["时间对账回执"] = receipt
            counts = receipt.get("counts", {})
            used = counts.get("used_samples", counts.get("deduped_samples", 0))
            pending = counts.get("pending_excluded", 0)
            if receipt.get("ok", True):
                message = (
                    f"{message}；旧新时间已关联到同一桥段窗口：计入可核样本 {used} 条"
                )
                if counts.get("merged_duplicate_representations"):
                    message += (
                        f"，归并重复表示 {counts['merged_duplicate_representations']} 份"
                    )
                if pending:
                    message += f"，另有待核样本 {pending} 条未计入"
                if receipt.get("basis_status"):
                    message += f"；{receipt['basis_status']}"
            else:
                message = f"{message}；时间对账未完成：{receipt.get('error')}"
        return entry, message
