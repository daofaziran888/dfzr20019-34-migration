"""``/api/v2`` HTTP 接口：带时区 RFC3339 上报、设备时区登记、去重、待核补全、
跨日窗口归集回执与旧口径复算。

接口同时接受英文契约字段与既有中文登记字段（如 ``采集时刻`` / ``传感器编号``），
便于旧网关、新网关与分析员脚本在同一阶段并存调用。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.timev2.service import TimeMigrationError, time_service

router = APIRouter(prefix="/api/v2", tags=["时间协议 v2 迁移"])


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, TimeMigrationError):
        return HTTPException(status_code=getattr(exc, "status_code", 400), detail=str(exc))
    return HTTPException(status_code=500, detail=f"时间迁移处理失败：{exc}")


def _message_for_outcome(outcome: dict[str, Any]) -> str:
    if outcome.get("replayed"):
        return "相同报文重放：返回既有记录，未产生新样本"
    if outcome.get("status") == "待核":
        return "报文已留存；时区依据不足，样本置为待核，补足设备时区后可继续办理"
    if outcome.get("duplicate_representation"):
        return "同一设备与采样瞬间的另一种时间表示已归并为同一有效样本，原报文表示仍可查回"
    return "已按 v2 时间口径持久化可核样本"


class DeviceIn(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    device_id: str = Field(
        validation_alias=AliasChoices(
            "device_id", "deviceId", "device", "设备编号", "网关编号", "传感器编号"
        ),
        min_length=1,
    )
    timezone: str = Field(
        validation_alias=AliasChoices("timezone", "tz", "时区", "设备时区", "所属时区"),
        min_length=1,
    )
    name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("name", "device_name", "名称", "网关名称"),
    )
    segment: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "segment", "bridge_segment", "bridgeSeg", "覆盖桥段", "桥段", "安装桥段"
        ),
    )


class ReadingIn(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    device_id: Any = Field(
        validation_alias=AliasChoices(
            "device_id", "deviceId", "device", "设备编号", "网关编号", "传感器编号"
        )
    )
    collected_at: Any = Field(
        validation_alias=AliasChoices(
            "collected_at", "collectedAt", "timestamp", "time", "sampled_at",
            "采集时刻", "采集时间", "采样时刻", "采集时间点", "时间",
        )
    )
    value: Any = Field(default=None, validation_alias=AliasChoices("value", "reading", "数值", "读数", "测量值"))
    unit: Any = Field(default=None, validation_alias=AliasChoices("unit", "单位"))
    sensor_id: Any = Field(
        default=None,
        validation_alias=AliasChoices("sensor_id", "sensorId", "sensor", "测点编号", "测点"),
    )
    protocol: str | None = Field(
        default=None,
        validation_alias=AliasChoices("protocol", "proto", "协议", "上报协议", "版本"),
    )


class ReadingBatchIn(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    messages: list[dict[str, Any]] = Field(
        validation_alias=AliasChoices("messages", "readings", "items", "报文", "读数", "报文列表", "读数列表")
    )


class SupplementIn(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    timezone: str | None = Field(
        default=None, validation_alias=AliasChoices("timezone", "tz", "时区", "补填时区")
    )
    device_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("device_id", "deviceId", "设备编号", "网关编号"),
    )


class BackfillIn(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    records: list[dict[str, Any]] | None = Field(
        default=None,
        validation_alias=AliasChoices("records", "readings", "items", "记录", "存量记录", "读数"),
    )
    scan_workbench: bool = Field(
        default=True,
        validation_alias=AliasChoices("scan_workbench", "scanWorkbench", "扫描旧库", "扫描工作台"),
    )


class MigrationStateIn(BaseModel):
    state: str = Field(validation_alias=AliasChoices("state", "migration_state", "状态", "迁移状态"))


class BatchIn(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    segment: str = Field(
        validation_alias=AliasChoices("segment", "bridge_segment", "覆盖桥段", "桥段", "安装桥段")
    )
    start: str = Field(
        validation_alias=AliasChoices(
            "start", "window_start", "start_time", "windowStart", "窗口开始", "开始时间", "起点时刻"
        )
    )
    end: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "end", "window_end", "end_time", "windowEnd", "窗口结束", "结束时间", "终点时刻"
        ),
    )
    timezone: str | None = Field(
        default=None, validation_alias=AliasChoices("timezone", "tz", "时区", "窗口时区")
    )
    caliber: str = Field(
        default="v2",
        validation_alias=AliasChoices("caliber", "口径", "时间口径"),
    )
    reference: str | None = Field(
        default=None,
        validation_alias=AliasChoices("reference", "ref", "batch_ref", "批次编号", "业务编号"),
    )
    name: str | None = Field(
        default=None, validation_alias=AliasChoices("name", "batch_name", "批次名称", "名称")
    )
    submitted_by: str | None = Field(
        default=None,
        validation_alias=AliasChoices("submitted_by", "analyst", "operator", "提交人", "负责人", "分析师"),
    )
    claimed_count: int | None = Field(
        default=None,
        validation_alias=AliasChoices("claimed_count", "claimed", "expected_count", "采读数", "申报读数"),
    )


class RecomputeIn(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    caliber: str | None = Field(
        default=None, validation_alias=AliasChoices("caliber", "口径", "时间口径")
    )


# ================= 设备时区登记 =================


@router.post("/devices", status_code=201, summary="登记设备/网关所属时区")
async def register_device(body: DeviceIn) -> dict[str, Any]:
    try:
        result = time_service.register_device(
            device_id=body.device_id,
            timezone=body.timezone,
            name=body.name,
            segment=body.segment,
        )
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "message": "设备时区已登记；该设备待核记录已尝试按此时区还原", **result}


@router.get("/devices", summary="已登记设备与时区")
def list_devices() -> dict[str, Any]:
    items = time_service.list_devices()
    return {"ok": True, "total": len(items), "items": items}


@router.get("/devices/{device_id}", summary="查询单个设备时区登记")
def get_device(device_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "device": time_service.get_device(device_id)}
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc


# ================= 读数上报（v2 / v1 / 自动） =================


@router.post("/readings", status_code=201, summary="统一上报读数（自动识别 RFC3339 或本地时间）")
async def ingest_reading(request: Request, body: ReadingIn) -> dict[str, Any]:
    raw = await request.json()
    try:
        outcome = time_service.ingest(
            device_id=body.device_id,
            collected_at=body.collected_at,
            value=body.value,
            unit=body.unit,
            sensor_id=body.sensor_id,
            protocol=body.protocol or "auto",
            raw_payload=raw if isinstance(raw, dict) else None,
        )
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "message": _message_for_outcome(outcome), **outcome}


@router.post("/readings/v2", status_code=201, summary="v2 上报：采集时刻必须为带时区 RFC3339")
async def ingest_reading_v2(request: Request, body: ReadingIn) -> dict[str, Any]:
    raw = await request.json()
    try:
        outcome = time_service.ingest(
            device_id=body.device_id,
            collected_at=body.collected_at,
            value=body.value,
            unit=body.unit,
            sensor_id=body.sensor_id,
            protocol="v2",
            raw_payload=raw if isinstance(raw, dict) else None,
        )
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "message": _message_for_outcome(outcome), **outcome}


@router.post("/readings/v1", status_code=201, summary="v1 旧网关上报：无时区本地时间，按登记设备时区还原")
async def ingest_reading_v1(request: Request, body: ReadingIn) -> dict[str, Any]:
    raw = await request.json()
    try:
        outcome = time_service.ingest(
            device_id=body.device_id,
            collected_at=body.collected_at,
            value=body.value,
            unit=body.unit,
            sensor_id=body.sensor_id,
            protocol="v1",
            raw_payload=raw if isinstance(raw, dict) else None,
        )
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "message": _message_for_outcome(outcome), **outcome}


@router.post("/readings/batch", status_code=201, summary="成组上报/重放一组读数（逐条幂等归并）")
async def ingest_reading_batch(request: Request, body: ReadingBatchIn) -> dict[str, Any]:
    data = await request.json()
    records = body.messages
    if isinstance(data, dict):
        for key in ("messages", "readings", "items", "报文", "读数", "报文列表", "读数列表"):
            if key in data and isinstance(data[key], list):
                records = data[key]
                break
    result = time_service.ingest_batch(records)
    return {
        "ok": True,
        "message": f"成组处理完成：{result['summary']['valid']} 条有效、"
                   f"{result['summary']['pending']} 条待核、"
                   f"{result['summary']['merged_representations']} 条归并、"
                   f"{result['summary']['replayed']} 条重放",
        **result,
    }


# ================= 样本 / 报文 / 待核 =================


@router.get("/samples", summary="查询规范样本（含全部原报文表示）")
def list_samples(
    status: str | None = None,
    device_id: str | None = None,
    segment: str | None = None,
    include_merged: bool = False,
) -> dict[str, Any]:
    items = time_service.list_samples(
        status=status, device_id=device_id, segment=segment, include_merged=include_merged
    )
    return {"ok": True, "total": len(items), "items": items}


@router.get("/samples/{sample_id}", summary="样本详情：归一化瞬间与原报文表示列表")
def get_sample(sample_id: int) -> dict[str, Any]:
    try:
        return {"ok": True, "sample": time_service.get_sample(sample_id)}
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc


@router.post("/samples/{sample_id}/supplement", summary="为待核样本补足时区后继续办理")
def supplement_sample(sample_id: int, body: SupplementIn) -> dict[str, Any]:
    try:
        result = time_service.supplement_sample(
            sample_id, timezone=body.timezone, device_id=body.device_id
        )
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {
        "ok": True,
        "message": "时区已补足，待核样本已还原为可核样本并可纳入归集",
        **result,
    }


@router.get("/pending", summary="待核记录清单（无法还原时区的存量/新报）")
def list_pending(segment: str | None = None) -> dict[str, Any]:
    items = time_service.list_pending(segment=segment)
    return {"ok": True, "total": len(items), "items": items}


@router.get("/messages/{message_id}", summary="查回原始报文表示（原文与原始时间字符串）")
def get_message(message_id: int) -> dict[str, Any]:
    try:
        return {"ok": True, "message": time_service.get_message(message_id)}
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc


# ================= 迁移 =================


@router.post("/migration/backfill", status_code=200, summary="扫描旧 raw_reading 字段并按 v1 口径迁移")
def migration_backfill(body: BackfillIn | None = None) -> dict[str, Any]:
    body = body or BackfillIn()
    if body.records:
        result = time_service.backfill_legacy(body.records, source="api:records")
    else:
        result = time_service.backfill_from_workbench()
    return {"ok": True, "message": "存量迁移扫描完成", **result}


@router.get("/migration/status", summary="迁移状态与库内计数")
def migration_status() -> dict[str, Any]:
    return {"ok": True, "status": time_service.migration_status()}


@router.post("/migration/state", summary="标记迁移健康/失败（失败期间旧口径复算仍可用）")
def migration_state(body: MigrationStateIn) -> dict[str, Any]:
    try:
        status = time_service.set_migration_state(body.state)
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "message": f"迁移状态已置为 {body.state}", "status": status}


# ================= 窗口试算与归集批次 =================


@router.post("/windows/match", summary="按窗口试算可核样本与回执（不落批次）")
def windows_match(body: BatchIn) -> dict[str, Any]:
    try:
        receipt, _links = time_service.collect_window(
            segment=body.segment,
            start=body.start,
            end=body.end,
            timezone=body.timezone,
            caliber=body.caliber,
        )
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "receipt": receipt}


@router.post("/batches", status_code=201, summary="创建归集批次并生成样本回执")
def create_batch(body: BatchIn) -> dict[str, Any]:
    try:
        result = time_service.create_batch(
            segment=body.segment,
            start=body.start,
            end=body.end,
            timezone=body.timezone,
            caliber=body.caliber,
            reference=body.reference,
            name=body.name,
            submitted_by=body.submitted_by,
            claimed_count=body.claimed_count,
        )
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {
        "ok": True,
        "message": "归集批次已生成，回执列出本次使用的可核样本",
        **result,
    }


@router.get("/batches", summary="归集批次列表")
def list_batches() -> dict[str, Any]:
    items = time_service.list_batches()
    return {"ok": True, "total": len(items), "items": items}


@router.get("/batches/{batch_id}", summary="归集批次详情与回执")
def get_batch(batch_id: int) -> dict[str, Any]:
    try:
        return {"ok": True, **time_service.get_batch(batch_id)}
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc


@router.post("/batches/{batch_id}/confirm", summary="分析师确认批次：重新对账并固化回执")
def confirm_batch(batch_id: int) -> dict[str, Any]:
    try:
        result = time_service.confirm_batch(batch_id)
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    counts = result["receipt"]["counts"]
    return {
        "ok": True,
        "message": f"批次已确认：使用可核样本 {counts.get('used_samples', counts.get('deduped_samples'))} 条",
        **result,
    }


@router.post("/batches/{batch_id}/recompute", summary="按指定口径复算（迁移失败期间可用 legacy 旧口径）")
def recompute_batch(batch_id: int, body: RecomputeIn | None = None) -> dict[str, Any]:
    caliber = body.caliber if body else None
    try:
        result = time_service.recompute_batch(batch_id, caliber=caliber)
    except TimeMigrationError as exc:
        raise _http_error(exc) from exc
    return {"ok": True, "message": f"已按 {result['caliber']} 口径复算", **result}


@router.post("/agg-batches/{entry_id}/reconcile", summary="对既有通用归集批次记录执行旧新时间对账")
def reconcile_generic_agg_batch(entry_id: int) -> dict[str, Any]:
    from app.services import service_for

    service = service_for("agg_batch")
    entry = service.get_entry(entry_id) if service else None
    if entry is None:
        raise HTTPException(status_code=404, detail=f"归集批次 {entry_id} 不存在或已归档")
    receipt = time_service.reconcile_generic_batch(entry)
    return {"ok": bool(receipt.get("ok", True)), "entry_id": entry_id, "receipt": receipt}
