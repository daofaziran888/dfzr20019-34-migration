"""v2 时间迁移领域服务：报文接入、时区还原、跨协议去重、窗口归集与回执。

本模块不依赖 Web 框架，可被 HTTP 路由、既有归集批次动作和单元测试直接调用。
所有持久化走 :class:`app.timev2.storage.TimeStore`（独立 SQLite，事务边界清晰）。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime
from typing import Any

from app.timev2 import timecore as tc
from app.timev2.timecore import TimeMigrationError
from app.timev2.storage import TimeStore, _now


class NotFound(TimeMigrationError):
    status_code = 404


class Conflict(TimeMigrationError):
    status_code = 409


_DEVICE_KEYS = ("device_id", "deviceId", "device", "设备编号", "网关编号", "传感器编号")
_SENSOR_KEYS = ("sensor_id", "sensorId", "sensor", "测点编号", "测点")
_TIME_KEYS = (
    "collected_at", "collectedAt", "timestamp", "time", "sampled_at",
    "采集时刻", "采集时间", "采样时刻", "采集时间点", "时间",
)
_VALUE_KEYS = ("value", "reading", "measured_value", "数值", "读数", "测量值")
_UNIT_KEYS = ("unit", "单位")
_PROTOCOL_KEYS = ("protocol", "proto", "协议", "上报协议", "版本")


def fingerprint_payload(raw_payload: dict[str, Any]) -> str:
    blob = json.dumps(
        raw_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _pick(raw: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return None


def normalize_protocol(value: Any) -> str:
    text = str(value or "auto").strip().lower()
    if text in ("v2", "2", "2.0", "v2.0", "rfc3339", "rfc-3339", "new"):
        return "v2"
    if text in ("v1", "1", "1.0", "legacy", "old", "local", "旧"):
        return "v1"
    return "auto"


class TimeMigrationService:
    """时间协议 v2 迁移的全部用例。"""

    def __init__(self, store: TimeStore | None = None):
        self.store = store or TimeStore()

    # ================= 设备时区登记 =================

    def register_device(
        self,
        *,
        device_id: str,
        timezone: str,
        name: str | None = None,
        segment: str | None = None,
    ) -> dict[str, Any]:
        device_id = str(device_id or "").strip()
        timezone = str(timezone or "").strip()
        if not device_id:
            raise TimeMigrationError("设备编号不能为空")
        if not timezone:
            raise TimeMigrationError("设备所属时区不能为空（不得默认服务器时区）")
        tc.zone_for(timezone)  # 非法 IANA 名直接抛 InvalidTimezone(422)
        row = self.store.upsert_device(
            {
                "device_id": device_id,
                "name": (name or device_id),
                "segment": (segment or None),
                "timezone": timezone,
                "now": _now(),
            }
        )
        resolved_pending = self._resolve_pending_for_device(device_id)
        return {"device": self.device_public(row), "resolved_pending": resolved_pending}

    def list_devices(self) -> list[dict[str, Any]]:
        return [self.device_public(row) for row in self.store.list_devices()]

    def get_device(self, device_id: str) -> dict[str, Any]:
        row = self.store.get_device(device_id)
        if row is None:
            raise NotFound(f"设备未登记：{device_id}")
        return self.device_public(row)

    @staticmethod
    def device_public(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "device_id": row["device_id"],
            "name": row["name"],
            "segment": row["segment"],
            "timezone": row["timezone"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _resolve_pending_for_device(self, device_id: str) -> list[dict[str, Any]]:
        results = []
        for row in self.store.pending_for_device(device_id):
            outcome = self.supplement_sample(row["id"])
            results.append(
                {
                    "sample_id": row["id"],
                    "status": outcome["sample"]["status"],
                    "merged_into": outcome["sample"].get("merged_into"),
                    "timezone_basis": outcome["sample"].get("timezone_basis"),
                }
            )
        return results

    def _segment_timezone(self, segment: str | None) -> str | None:
        if not segment:
            return None
        zones = sorted({d["timezone"] for d in self.store.devices_by_segment(segment) if d["timezone"]})
        return zones[0] if len(zones) == 1 else None

    def _device_ids_for_segment(self, segment: str) -> set[str]:
        ids = {d["device_id"] for d in self.store.devices_by_segment(segment)}
        # 兼容通用传感器登记模块：传感器的“安装桥段”也作为桥段归属依据。
        try:
            from app.store import store as workbench_store

            for row in workbench_store.rows("sensor"):
                if row.get("安装桥段") == segment and row.get("传感器编号"):
                    ids.add(str(row["传感器编号"]))
        except Exception:  # noqa: BLE001 - 通用库不可用时不影响 v2 库自身匹配
            pass
        return ids

    # ================= 报文接入与去重 =================

    def ingest_dict(self, raw: dict[str, Any], *, protocol_override: str | None = None,
                    on_error: str = "raise") -> dict[str, Any]:
        """按中英文别名从原始报文 dict 抽取字段并接入；raw 本身原样留存。"""
        device_id = _pick(raw, _DEVICE_KEYS)
        collected_at = _pick(raw, _TIME_KEYS)
        value = _pick(raw, _VALUE_KEYS)
        unit = _pick(raw, _UNIT_KEYS)
        sensor_id = _pick(raw, _SENSOR_KEYS)
        protocol = protocol_override or normalize_protocol(_pick(raw, _PROTOCOL_KEYS))
        try:
            return self.ingest(
                device_id=device_id,
                collected_at=collected_at,
                value=value,
                unit=unit,
                sensor_id=sensor_id,
                protocol=protocol,
                raw_payload=raw,
            )
        except tc.TimeMigrationError:
            if on_error != "pending":
                raise
            return self._create_unresolvable_pending(
                raw_payload=raw,
                device_id=str(device_id or "未知设备"),
                sensor_id=str(sensor_id) if sensor_id else None,
                raw_time=str(collected_at or ""),
                value=value,
                unit=unit,
                protocol=protocol,
                reason=f"采集时刻无法还原：{collected_at!r}",
            )

    def ingest(
        self,
        *,
        device_id: str | None,
        collected_at: str | None,
        value: Any = None,
        unit: str | None = None,
        sensor_id: str | None = None,
        protocol: str = "auto",
        raw_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not device_id or not str(device_id).strip():
            raise tc.TimeMigrationError("缺少设备编号（device_id / 传感器编号）")
        if collected_at is None or not str(collected_at).strip():
            raise tc.UnparseableTime("缺少采集时刻（collected_at / 采集时刻）")
        device_id = str(device_id).strip()
        sensor_id = str(sensor_id).strip() if sensor_id else None
        raw_time = str(collected_at).strip()
        payload = raw_payload if isinstance(raw_payload, dict) else {
            "protocol": protocol,
            "device_id": device_id,
            "sensor_id": sensor_id,
            "collected_at": raw_time,
            "value": value,
            "unit": unit,
        }
        fingerprint = fingerprint_payload(payload)

        existing_message = self.store.get_message_by_fingerprint(fingerprint)
        if existing_message is not None:
            return self._outcome_for_message(existing_message, replayed=True)

        device_row = self.store.find_device_for_report(device_id, sensor_id)
        canonical_device = device_row["device_id"] if device_row else device_id
        device_tz = device_row["timezone"] if device_row else None

        resolved, pending_reason = tc.resolve_report_time(raw_time, protocol, device_tz)
        stored_protocol = (
            resolved.protocol
            if resolved is not None
            else ("v2" if protocol == "v2" or tc.has_explicit_offset(raw_time) else "v1")
        )
        value_text = None if value is None else str(value)
        now = _now()
        message = self.store.insert_message(
            {
                "fingerprint": fingerprint,
                "protocol": stored_protocol,
                "device_id": canonical_device,
                "sensor_id": sensor_id,
                "raw_time": raw_time,
                "value": value_text,
                "unit": unit,
                "raw_payload": json.dumps(payload, ensure_ascii=False, default=str),
                "received_at": now,
            }
        )

        if resolved is None:
            sample = self.store.insert_sample(
                {
                    "dedup_key": None,
                    "device_id": canonical_device,
                    "sensor_id": sensor_id,
                    "instant_utc": None,
                    "local_wall": None,
                    "timezone_basis": None,
                    "offset_minutes": None,
                    "tz_source": None,
                    "status": "待核",
                    "reason": pending_reason,
                    "merged_into": None,
                    "canonical_message_id": message["id"],
                    "value": value_text,
                    "unit": unit,
                    "now": now,
                }
            )
            self.store.link_message(sample["id"], message["id"], "canonical")
            return self._build_outcome(sample, message, created=True, duplicate=False, replayed=False)

        key = tc.dedup_key(canonical_device, sensor_id, resolved.instant_iso)
        existing_sample = self.store.get_sample_by_dedup(key)
        if existing_sample is not None and existing_sample["status"] == "有效":
            # 旧/新两种表示、或升级重放，只要设备与采样瞬间相同，就归并为同一有效样本。
            self.store.link_message(existing_sample["id"], message["id"], "representation")
            return self._build_outcome(
                existing_sample, message, created=False, duplicate=True, replayed=False
            )

        try:
            sample = self.store.insert_sample(
                {
                    "dedup_key": key,
                    "device_id": canonical_device,
                    "sensor_id": sensor_id,
                    "instant_utc": resolved.instant_iso,
                    "local_wall": resolved.local_iso,
                    "timezone_basis": resolved.timezone_basis,
                    "offset_minutes": resolved.offset_minutes,
                    "tz_source": resolved.tz_source,
                    "status": "有效",
                    "reason": None,
                    "merged_into": None,
                    "canonical_message_id": message["id"],
                    "value": value_text,
                    "unit": unit,
                    "now": now,
                }
            )
        except sqlite3.IntegrityError:
            # 并发下唯一键兜底：重新归并。
            sample = self.store.get_sample_by_dedup(key)
            self.store.link_message(sample["id"], message["id"], "representation")
            return self._build_outcome(sample, message, created=False, duplicate=True, replayed=False)
        self.store.link_message(sample["id"], message["id"], "canonical")
        return self._build_outcome(sample, message, created=True, duplicate=False, replayed=False)

    def ingest_batch(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        outcomes = []
        for index, raw in enumerate(messages):
            outcome = self.ingest_dict(raw)
            outcome["index"] = index
            outcomes.append(outcome)
        summary = {
            "received": len(messages),
            "created_samples": sum(1 for o in outcomes if o["created_sample"]),
            "merged_representations": sum(1 for o in outcomes if o["duplicate_representation"]),
            "replayed": sum(1 for o in outcomes if o["replayed"]),
            "pending": sum(1 for o in outcomes if o["status"] == "待核"),
            "valid": sum(1 for o in outcomes if o["status"] == "有效"),
        }
        return {"summary": summary, "outcomes": outcomes}

    def _create_unresolvable_pending(
        self,
        *,
        raw_payload: dict[str, Any],
        device_id: str,
        sensor_id: str | None,
        raw_time: str,
        value: Any,
        unit: str | None,
        protocol: str,
        reason: str,
    ) -> dict[str, Any]:
        fingerprint = fingerprint_payload(raw_payload)
        existing = self.store.get_message_by_fingerprint(fingerprint)
        if existing is not None:
            return self._outcome_for_message(existing, replayed=True)
        now = _now()
        message = self.store.insert_message(
            {
                "fingerprint": fingerprint,
                "protocol": "v1" if protocol != "v2" else "v2",
                "device_id": device_id,
                "sensor_id": sensor_id,
                "raw_time": raw_time,
                "value": None if value is None else str(value),
                "unit": unit,
                "raw_payload": json.dumps(raw_payload, ensure_ascii=False, default=str),
                "received_at": now,
            }
        )
        sample = self.store.insert_sample(
            {
                "dedup_key": None,
                "device_id": device_id,
                "sensor_id": sensor_id,
                "instant_utc": None,
                "local_wall": None,
                "timezone_basis": None,
                "offset_minutes": None,
                "tz_source": None,
                "status": "待核",
                "reason": reason,
                "merged_into": None,
                "canonical_message_id": message["id"],
                "value": None if value is None else str(value),
                "unit": unit,
                "now": now,
            }
        )
        self.store.link_message(sample["id"], message["id"], "canonical")
        return self._build_outcome(sample, message, created=True, duplicate=False, replayed=False)

    # ================= 待核补全 =================

    def supplement_sample(
        self,
        sample_id: int,
        *,
        timezone: str | None = None,
        device_id: str | None = None,
    ) -> dict[str, Any]:
        row = self.store.get_sample(sample_id)
        if row is None:
            raise NotFound(f"待核样本不存在：{sample_id}")
        if row["status"] == "已合并" and row["merged_into"]:
            target = self.store.get_sample(row["merged_into"])
            return {"merged": True, "already_merged": True, "sample": self.sample_detail(target)}

        canonical_device = row["device_id"]
        tz_name = timezone.strip() if timezone else None
        if tz_name:
            tc.zone_for(tz_name)
        elif device_id:
            dev = self.store.get_device(device_id)
            if dev is None:
                raise NotFound(f"设备未登记，无法沿用其时区：{device_id}")
            tz_name = dev["timezone"]
            canonical_device = dev["device_id"]
        else:
            dev = self.store.get_device(row["device_id"])
            if dev is not None:
                tz_name = dev["timezone"]
                canonical_device = dev["device_id"]
        if not tz_name:
            raise tc.TimeMigrationError(
                "该存量记录缺少时区依据：请提供 timezone（IANA 时区），或先登记设备所属时区"
            )

        messages = self.store.messages_for_sample(sample_id)
        canonical_msg = next((m for m in messages if m["link_role"] == "canonical"), messages[0])
        resolved, reason = tc.resolve_report_time(canonical_msg["raw_time"], "v1", tz_name)
        if resolved is None:
            raise tc.TimeMigrationError(reason or "时区补全后仍无法还原采样瞬间")

        key = tc.dedup_key(canonical_device, row["sensor_id"], resolved.instant_iso)
        target = self.store.get_sample_by_dedup(key)
        if target is not None and target["id"] != sample_id and target["status"] == "有效":
            self.store.attach_messages_to_sample(sample_id, target["id"])
            self.store.mark_sample_merged(sample_id, target["id"])
            return {
                "merged": True,
                "supplemented_timezone": tz_name,
                "sample": self.sample_detail(self.store.get_sample(target["id"])),
            }

        self.store.update_sample_resolution(
            sample_id,
            {
                "dedup_key": key,
                "device_id": canonical_device,
                "instant_utc": resolved.instant_iso,
                "local_wall": resolved.local_iso,
                "timezone_basis": resolved.timezone_basis,
                "offset_minutes": resolved.offset_minutes,
                "tz_source": "supplemented",
                "status": "有效",
                "reason": None,
            },
        )
        return {
            "merged": False,
            "supplemented_timezone": tz_name,
            "sample": self.sample_detail(self.store.get_sample(sample_id)),
        }

    # ================= 存量迁移扫描 =================

    def backfill_legacy(
        self, records: list[dict[str, Any]], *, source: str = "legacy_records"
    ) -> dict[str, Any]:
        started = _now()
        summary = {
            "received": len(records),
            "resolved": 0,
            "pending": 0,
            "merged_duplicates": 0,
            "replayed": 0,
            "failed": 0,
        }
        items = []
        for index, record in enumerate(records):
            try:
                outcome = self.ingest_dict(record, protocol_override="v1", on_error="pending")
            except Exception as exc:  # noqa: BLE001 - 逐条隔离，迁移批次不整体失败
                summary["failed"] += 1
                items.append({"index": index, "ok": False, "error": str(exc)})
                continue
            if outcome["replayed"]:
                summary["replayed"] += 1
            if outcome["duplicate_representation"]:
                summary["merged_duplicates"] += 1
            if outcome["status"] == "待核":
                summary["pending"] += 1
            elif outcome["status"] == "有效":
                summary["resolved"] += 1
            items.append(
                {
                    "index": index,
                    "ok": True,
                    "message_id": outcome["message_id"],
                    "sample_id": outcome["sample"]["id"],
                    "status": outcome["status"],
                    "duplicate": outcome["duplicate_representation"],
                    "replayed": outcome["replayed"],
                    "reason": outcome["sample"].get("reason"),
                }
            )
        report = {"source": source, "summary": summary, "items": items}
        run_id = self.store.add_run(
            "legacy_backfill", "succeeded", json.dumps(report, ensure_ascii=False), started, _now()
        )
        return {"run_id": run_id, "report": report}

    def backfill_from_workbench(self) -> dict[str, Any]:
        """扫描通用 raw_reading 模块中已有的无时区旧字段。"""
        from app.store import store as workbench_store

        rows = workbench_store.rows("raw_reading")
        return self.backfill_legacy(list(rows), source="workbench:raw_reading")

    # ================= 查询与原文回溯 =================

    def list_samples(
        self, *, status: str | None = None, device_id: str | None = None,
        segment: str | None = None, include_merged: bool = False,
    ) -> list[dict[str, Any]]:
        rows = self.store.list_samples(
            status=status, device_id=device_id, segment=segment, include_merged=include_merged
        )
        return [self.sample_detail(self.store.get_sample(r["id"])) for r in rows]

    def sample_detail(self, row: sqlite3.Row | None) -> dict[str, Any]:
        if row is None:
            raise NotFound("样本不存在")
        detail = dict(row)
        reps = [self.message_public(m) for m in self.store.messages_for_sample(row["id"])]
        detail["representations"] = reps
        detail["representation_count"] = len(reps)
        device = self.store.get_device(row["device_id"])
        detail["segment"] = device["segment"] if device else None
        detail["device_name"] = device["name"] if device else None
        return detail

    def get_sample(self, sample_id: int) -> dict[str, Any]:
        return self.sample_detail(self.store.get_sample(sample_id))

    def get_message(self, message_id: int) -> dict[str, Any]:
        row = self.store.get_message(message_id)
        if row is None:
            raise NotFound(f"原报文不存在：{message_id}")
        return self.message_public(row)

    @staticmethod
    def message_public(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        try:
            data["raw_payload"] = json.loads(row["raw_payload"])
        except (ValueError, TypeError):
            pass
        return data

    def list_pending(self, segment: str | None = None) -> list[dict[str, Any]]:
        return [self.sample_detail(r) for r in self.store.list_pending(segment=segment)]

    # ================= 窗口归集与回执 =================

    def collect_window(
        self,
        *,
        segment: str,
        start: str,
        end: str | None = None,
        timezone: str | None = None,
        caliber: str = "v2",
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if caliber == "legacy":
            return self._collect_legacy(segment, start, end)
        return self._collect_v2(segment, start, end, timezone)

    def _collect_v2(
        self, segment: str, start: str, end: str | None, timezone: str | None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        tz = timezone or self._segment_timezone(segment)
        window = tc.build_window(start, end, tz, caliber="v2")
        rows = self.store.list_samples(status="有效", segment=segment, limit=10000)
        used: list[dict[str, Any]] = []
        for row in rows:
            instant = datetime.fromisoformat(row["instant_utc"].replace("Z", "+00:00"))
            if window.contains(instant):
                used.append(self.sample_detail(self.store.get_sample(row["id"])))
        used.sort(key=lambda item: (item["instant_utc"], item["id"]))

        pending = [self.sample_detail(r) for r in self.store.list_pending(segment=segment)]
        merged_reps = sum(item["representation_count"] - 1 for item in used)
        receipt = {
            "ok": True,
            "caliber": "v2",
            "time_basis": "采样瞬间（由带偏移 RFC3339 或已登记设备时区还原，保留原时区依据）",
            "segment": segment,
            "window": {
                "start_raw": start,
                "end_raw": end,
                "timezone": window.timezone_basis,
                "start_wall": window.start_wall.isoformat(sep=" "),
                "end_wall": window.end_wall.isoformat(sep=" "),
                "start_utc": tc.to_iso_utc(window.start_utc),
                "end_utc": tc.to_iso_utc(window.end_utc),
                "half_open": "[start, end)",
            },
            "counts": {
                "used_samples": len(used),
                "used_messages": sum(item["representation_count"] for item in used),
                "merged_duplicate_representations": merged_reps,
                "pending_excluded": len(pending),
            },
            "used_samples": used,
            "pending_samples": pending,
        }
        links = [{"sample_id": item["id"], "inclusion": "used",
                  "note": f"窗口内可核样本，含 {item['representation_count']} 份原报文表示"}
                 for item in used]
        links += [{"sample_id": item["id"], "inclusion": "pending",
                   "note": item.get("reason")} for item in pending]
        return receipt, links

    def _collect_legacy(
        self, segment: str, start: str, end: str | None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        start_wall, end_wall = tc.build_legacy_naive_window(start, end)
        segment_ids = self._device_ids_for_segment(segment)
        matched: list[dict[str, Any]] = []
        with self.store.connect() as conn:
            message_rows = conn.execute("SELECT * FROM messages ORDER BY id").fetchall()
        for row in message_rows:
            if row["device_id"] not in segment_ids:
                continue
            try:
                wall = tc.parse_naive_wall(row["raw_time"])
            except tc.UnparseableTime:
                continue  # 旧口径只认无时区本地字面值
            if start_wall <= wall < end_wall:
                matched.append(self.message_public(row))

        # 旧口径去重：同设备/测点 + 同一原始本地时刻只计一条。
        deduped: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        for item in matched:
            identity = (item["device_id"], item.get("sensor_id") or "", item["raw_time"])
            if identity in seen:
                continue
            seen.add(identity)
            deduped.append(item)

        sample_id_by_message: dict[int, int] = {}
        with self.store.connect() as conn:
            link_rows = conn.execute(
                "SELECT message_id, sample_id FROM sample_messages"
            ).fetchall()
        for link in link_rows:
            sample_id_by_message.setdefault(link["message_id"], link["sample_id"])

        links: list[dict[str, Any]] = []
        linked_samples = set()
        for item in deduped:
            sid = sample_id_by_message.get(item["id"])
            if sid and sid not in linked_samples:
                links.append({"sample_id": sid, "inclusion": "used",
                               "note": "旧口径按原始本地字面值归集"})
                linked_samples.add(sid)
        receipt = {
            "ok": True,
            "caliber": "legacy",
            "time_basis": "旧口径：直接比较无时区原始时间字面值，不做时区换算、不跨协议归并",
            "segment": segment,
            "window": {
                "start_raw": start,
                "end_raw": end,
                "start_wall": start_wall.isoformat(sep=" "),
                "end_wall": end_wall.isoformat(sep=" "),
                "half_open": "[start, end)",
            },
            "counts": {
                "matched_messages": len(matched),
                "deduped_samples": len(deduped),
            },
            "used_messages": matched,
            "deduped_messages": deduped,
        }
        return receipt, links

    # ================= 批次 =================

    def create_batch(
        self,
        *,
        segment: str,
        start: str,
        end: str | None = None,
        timezone: str | None = None,
        caliber: str = "v2",
        reference: str | None = None,
        name: str | None = None,
        submitted_by: str | None = None,
        claimed_count: int | None = None,
    ) -> dict[str, Any]:
        if caliber not in ("v2", "legacy"):
            raise TimeMigrationError(f"未知归集口径：{caliber}")
        if reference:
            existing = self.store.get_batch_by_reference(reference)
            if existing is not None:
                return {
                    "idempotent": True,
                    "batch": self.batch_public(existing),
                    "receipt": json.loads(existing["receipt_json"]),
                }
        receipt, links = self.collect_window(
            segment=segment, start=start, end=end, timezone=timezone, caliber=caliber
        )
        now = _now()
        row = self.store.save_batch(
            {
                "id": None,
                "reference": reference,
                "name": name,
                "segment": segment,
                "window_start_raw": start,
                "window_end_raw": end,
                "window_timezone": timezone or receipt["window"].get("timezone"),
                "caliber": caliber,
                "status": "待确认",
                "submitted_by": submitted_by,
                "claimed_count": claimed_count,
                "receipt_json": json.dumps(receipt, ensure_ascii=False),
                "created_at": now,
                "updated_at": now,
                "confirmed_at": None,
            },
            links,
        )
        return {"idempotent": False, "batch": self.batch_public(row), "receipt": receipt}

    def confirm_batch(self, batch_id: int) -> dict[str, Any]:
        row = self.store.get_batch(batch_id)
        if row is None:
            raise NotFound(f"归集批次不存在：{batch_id}")
        receipt, links = self.collect_window(
            segment=row["segment"],
            start=row["window_start_raw"],
            end=row["window_end_raw"],
            timezone=row["window_timezone"],
            caliber=row["caliber"],
        )
        now = _now()
        row = self.store.save_batch(
            {
                "id": batch_id,
                "reference": row["reference"],
                "name": row["name"],
                "segment": row["segment"],
                "window_start_raw": row["window_start_raw"],
                "window_end_raw": row["window_end_raw"],
                "window_timezone": row["window_timezone"],
                "caliber": row["caliber"],
                "status": "已确认",
                "submitted_by": row["submitted_by"],
                "claimed_count": row["claimed_count"],
                "receipt_json": json.dumps(receipt, ensure_ascii=False),
                "created_at": row["created_at"],
                "updated_at": now,
                "confirmed_at": now,
            },
            links,
        )
        return {"batch": self.batch_public(row), "receipt": receipt}

    def recompute_batch(self, batch_id: int, caliber: str | None = None) -> dict[str, Any]:
        row = self.store.get_batch(batch_id)
        if row is None:
            raise NotFound(f"归集批次不存在：{batch_id}")
        effective = caliber or row["caliber"]
        if effective not in ("v2", "legacy"):
            raise TimeMigrationError(f"未知归集口径：{effective}")
        receipt, _links = self.collect_window(
            segment=row["segment"],
            start=row["window_start_raw"],
            end=row["window_end_raw"],
            timezone=row["window_timezone"],
            caliber=effective,
        )
        return {
            "batch_id": batch_id,
            "stored_caliber": row["caliber"],
            "caliber": effective,
            "recomputed_at": _now(),
            "receipt": receipt,
        }

    def get_batch(self, batch_id: int) -> dict[str, Any]:
        row = self.store.get_batch(batch_id)
        if row is None:
            raise NotFound(f"归集批次不存在：{batch_id}")
        return {"batch": self.batch_public(row), "receipt": json.loads(row["receipt_json"])}

    def list_batches(self) -> list[dict[str, Any]]:
        result = []
        for row in self.store.list_batches():
            public = self.batch_public(row)
            public["receipt_counts"] = json.loads(row["receipt_json"]).get("counts", {})
            result.append(public)
        return result

    @staticmethod
    def batch_public(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["receipt"] = json.loads(data.pop("receipt_json"))
        return data

    # ================= 与通用归集批次模块对账 =================

    def reconcile_generic_batch(self, entry: dict[str, Any]) -> dict[str, Any]:
        """分析员在既有 agg_batch 记录上提交确认时调用：把旧新时间关联到同一桥段窗口。"""
        segment = entry.get("覆盖桥段") or entry.get("segment")
        window_text = str(entry.get("时间窗口") or entry.get("window") or "")
        start, end, hint_tz = tc.extract_window_text(window_text)
        claimed = None
        match = re.search(r"\d+", str(entry.get("采读数") or ""))
        if match:
            claimed = int(match.group(0))
        base = {
            "source": "generic_agg_batch",
            "generic_entry_id": entry.get("id"),
            "segment": segment,
            "window_text": window_text,
            "claimed_count": claimed,
        }
        if not segment or not start:
            return {
                **base,
                "ok": False,
                "error": "无法从归集批次的覆盖桥段/时间窗口解析出可对账窗口",
            }
        tz = hint_tz if hint_tz and not re.fullmatch(r"[+-]\d{2}:\d{2}", hint_tz) else None
        try:
            receipt, _links = self._collect_v2(segment, start, end, tz or self._segment_timezone(segment))
            receipt["claimed_count"] = claimed
            receipt["count_match"] = (
                None if claimed is None else claimed == receipt["counts"]["used_samples"]
            )
            return {**base, **receipt}
        except tc.WindowBasisMissing:
            legacy, _links = self._collect_legacy(segment, start, end)
            return {
                **base,
                **legacy,
                "basis_status": "待核：窗口缺少可追溯时区，已按旧口径复算；补登设备时区后可按 v2 口径对账",
                "claimed_count": claimed,
                "count_match": (
                    None if claimed is None else claimed == legacy["counts"]["deduped_samples"]
                ),
            }

    # ================= 迁移状态 =================

    def migration_status(self) -> dict[str, Any]:
        state = self.store.kv_get("migration_state", "healthy")
        run = self.store.latest_run("legacy_backfill")
        return {
            "protocol": "v2",
            "rfc3339_timezone_aware": True,
            "migration_state": state,
            "latest_backfill": (
                {
                    "id": run["id"],
                    "status": run["status"],
                    "report": json.loads(run["report_json"]),
                    "started_at": run["started_at"],
                    "finished_at": run["finished_at"],
                }
                if run
                else None
            ),
            "counts": self.store.counts(),
        }

    def set_migration_state(self, state: str) -> dict[str, Any]:
        if state not in ("healthy", "failed"):
            raise TimeMigrationError("migration_state 仅支持 healthy / failed")
        self.store.kv_set("migration_state", state)
        return self.migration_status()

    # ================= 内部装配 =================

    def _outcome_for_message(self, message_row: sqlite3.Row, *, replayed: bool) -> dict[str, Any]:
        with self.store.connect() as conn:
            link = conn.execute(
                """
                SELECT sm.sample_id AS sid
                FROM sample_messages sm JOIN samples s ON s.id = sm.sample_id
                WHERE sm.message_id=?
                ORDER BY (s.status='有效') DESC, sm.sample_id DESC LIMIT 1
                """,
                (message_row["id"],),
            ).fetchone()
        sample_row = self.store.get_sample(link["sid"]) if link else None
        if sample_row is None:
            # 理论上不会发生：报文必挂样本。
            return {
                "ok": True, "replayed": replayed, "created_sample": False,
                "duplicate_representation": False, "message_id": message_row["id"],
                "sample": None, "status": None,
            }
        return self._build_outcome(
            sample_row, message_row, created=False, duplicate=False, replayed=replayed
        )

    def _build_outcome(
        self,
        sample_row: sqlite3.Row,
        message_row: sqlite3.Row,
        *,
        created: bool,
        duplicate: bool,
        replayed: bool,
    ) -> dict[str, Any]:
        detail = self.sample_detail(sample_row)
        return {
            "ok": True,
            "replayed": replayed,
            "created_sample": created,
            "duplicate_representation": duplicate,
            "message_id": message_row["id"],
            "status": sample_row["status"],
            "sample": detail,
        }


# 进程级单例：HTTP 路由与既有模块动作共用同一持久化库。
time_service = TimeMigrationService()
