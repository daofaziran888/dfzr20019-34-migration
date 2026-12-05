"""时间协议 v2 迁移的场景化契约测试。

完整复刻任务叙述中的事件链：
南岸网关升级重放 00:05 读数组、旧网关继续发本地时间、跨日夜班批次、
旧数据按登记设备时区还原、无法还原者待核并在补足时区后继续办理、
旧新报文同设备同瞬间只产生一个有效样本且原文可查回、
迁移失败期间旧口径复算、回执列出可核样本、午夜前后不漏不重。
"""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.timev2 import timecore as tc
from app.timev2.service import TimeMigrationService, time_service
from app.timev2.storage import TimeStore
from app.store import Store as WorkbenchStore

try:  # TestClient 依赖 httpx；精简环境未安装时跳过 ASGI 层用例（领域层已全覆盖）。
    from fastapi.testclient import TestClient

    HAS_TEST_CLIENT = True
except Exception:  # noqa: BLE001
    TestClient = None
    HAS_TEST_CLIENT = False


class TimeCoreTests(unittest.TestCase):
    def test_v2_requires_timezone_aware_rfc3339(self):
        resolved = tc.resolve_v2("2026-12-05T00:05:00+08:00")
        self.assertEqual(resolved.instant_iso, "2026-12-04T16:05:00Z")
        self.assertEqual(resolved.timezone_basis, "+08:00")
        self.assertEqual(resolved.local_iso, "2026-12-05 00:05:00")
        z = tc.resolve_v2("2026-12-05T00:05:00Z")
        self.assertEqual(z.instant_iso, "2026-12-05T00:05:00Z")
        with self.assertRaises(tc.UnparseableTime):
            tc.resolve_v2("2026-12-05T00:05:00")  # 无时区的 v2 报文必须被拒

    def test_naive_uses_registered_device_timezone_never_server_utc(self):
        # 测试容器服务器时区为 UTC；本地 00:05 在 Asia/Shanghai 是前一天 16:05Z。
        shanghai = tc.resolve_naive_with_device("2026-12-05 00:05:00", "Asia/Shanghai")
        self.assertEqual(shanghai.instant_iso, "2026-12-04T16:05:00Z")
        urumqi = tc.resolve_naive_with_device("2026-12-05 00:05:00", "Asia/Urumqi")
        self.assertEqual(urumqi.instant_iso, "2026-12-04T18:05:00Z")
        # 绝不能把无时区值直接当服务器时区（UTC）。
        self.assertNotEqual(shanghai.instant_iso, "2026-12-05T00:05:00Z")
        with self.assertRaises(tc.InvalidTimezone):
            tc.resolve_naive_with_device("2026-12-05 00:05:00", "Not/AZone")

    def test_cross_midnight_window_half_open(self):
        window = tc.build_window("2026-12-04 20:00", "2026-12-05 08:00", "Asia/Shanghai")
        from datetime import datetime

        def at(text):
            return datetime.fromisoformat(text.replace("Z", "+00:00"))

        self.assertTrue(window.contains(at("2026-12-04T15:59:59Z")))  # 本地 23:59:59
        self.assertTrue(window.contains(at("2026-12-04T16:00:00Z")))  # 本地 00:00
        self.assertTrue(window.contains(at("2026-12-04T12:00:00Z")))  # 窗口起点本地 20:00
        self.assertFalse(window.contains(at("2026-12-05T00:00:00Z")))  # 窗口终点本地 08:00
        self.assertFalse(window.contains(at("2026-12-04T11:59:59Z")))  # 起点前一秒

    def test_extract_window_text_forms(self):
        start, end, tz = tc.extract_window_text("2026-12-04 20:00~2026-12-05 08:00")
        self.assertEqual(start, "2026-12-04 20:00")
        self.assertEqual(end, "2026-12-05 08:00")
        self.assertIsNone(tz)
        s2, e2, tz2 = tc.extract_window_text(
            '{"start":"2026-12-04T20:00:00","end":"2026-12-05T08:00:00","timezone":"Asia/Shanghai"}'
        )
        self.assertEqual(s2, "2026-12-04T20:00:00")
        self.assertEqual(e2, "2026-12-05T08:00:00")
        self.assertEqual(tz2, "Asia/Shanghai")

    def test_dedup_key_equates_two_representations_of_same_instant(self):
        old = tc.resolve_naive_with_device("2026-12-05 00:05:00", "Asia/Shanghai")
        new = tc.resolve_v2("2026-12-05T00:05:00+08:00")
        self.assertEqual(old.instant_iso, new.instant_iso)
        self.assertEqual(
            tc.dedup_key("GW-1", "S1", old.instant_iso),
            tc.dedup_key("GW-1", "S1", new.instant_iso),
        )
        # 不同设备或不同测点不合并
        self.assertNotEqual(
            tc.dedup_key("GW-1", "S1", old.instant_iso),
            tc.dedup_key("GW-2", "S1", old.instant_iso),
        )


class ScenarioMigrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "time_v2.sqlite3"
        self.store = TimeStore(self.db_path)
        self.svc = TimeMigrationService(self.store)

        self.svc.register_device(
            device_id="GW-NAN-UP", timezone="Asia/Shanghai",
            name="南岸网关（升级为 v2）", segment="南岸桥段",
        )
        self.svc.register_device(
            device_id="GW-NAN-OLD", timezone="Asia/Shanghai",
            name="南岸旧批网关（仍发本地时间）", segment="南岸桥段",
        )
        self.svc.register_device(
            device_id="GW-XI-URUMQI", timezone="Asia/Urumqi",
            name="西岸网关（异地时区）", segment="西岸桥段",
        )

    # ---- 完整事件链 -------------------------------------------------

    def test_south_replay_oldnew_dedup_night_batch_and_recovery(self):
        # 1) 南岸网关升级后重放 00:05 的一组读数（3 个测点），重放两次必须幂等。
        replay_group = [
            {"device_id": "GW-NAN-UP", "sensor_id": "SENS-NAN-DISP-01",
             "collected_at": "2026-12-05T00:05:00+08:00", "value": 1.21, "unit": "mm"},
            {"device_id": "GW-NAN-UP", "sensor_id": "SENS-NAN-DISP-02",
             "collected_at": "2026-12-05T00:05:00+08:00", "value": 2.32, "unit": "mm"},
            {"device_id": "GW-NAN-UP", "sensor_id": "SENS-NAN-DISP-03",
             "collected_at": "2026-12-05T00:05:00+08:00", "value": 3.43, "unit": "mm"},
        ]
        first = self.svc.ingest_batch(replay_group)
        self.assertEqual(first["summary"]["created_samples"], 3)
        self.assertEqual(first["summary"]["pending"], 0)
        second = self.svc.ingest_batch(replay_group)
        self.assertEqual(second["summary"]["replayed"], 3)
        self.assertEqual(self.store.counts()["messages"], 3)
        self.assertEqual(self.store.counts()["samples_valid"], 3)

        # 2) 同一采样瞬间的旧报文（无时区本地时间）与新报文（RFC3339）归并。
        old_repr = self.svc.ingest(
            device_id="GW-NAN-UP", sensor_id="SENS-NAN-REF-01",
            collected_at="2026-12-05 00:05:00", value=9.99, protocol="v1",
        )
        self.assertTrue(old_repr["created_sample"])
        self.assertEqual(old_repr["status"], "有效")
        self.assertEqual(old_repr["sample"]["instant_utc"], "2026-12-04T16:05:00Z")
        self.assertEqual(old_repr["sample"]["tz_source"], "device_registry")

        new_repr = self.svc.ingest(
            device_id="GW-NAN-UP", sensor_id="SENS-NAN-REF-01",
            collected_at="2026-12-05T00:05:00+08:00", value=9.99, protocol="v2",
        )
        self.assertTrue(new_repr["duplicate_representation"])
        self.assertFalse(new_repr["created_sample"])
        self.assertEqual(new_repr["sample"]["id"], old_repr["sample"]["id"])

        merged = self.svc.get_sample(old_repr["sample"]["id"])
        self.assertEqual(merged["representation_count"], 2)
        self.assertEqual({r["protocol"] for r in merged["representations"]}, {"v1", "v2"})
        raw_times = {r["raw_time"] for r in merged["representations"]}
        self.assertIn("2026-12-05 00:05:00", raw_times)
        self.assertIn("2026-12-05T00:05:00+08:00", raw_times)
        # 原报文表示仍可逐条查回，且原文完整保留。
        old_message = self.svc.get_message(old_repr["message_id"])
        self.assertEqual(old_message["raw_payload"]["collected_at"], "2026-12-05 00:05:00")
        self.assertEqual(old_message["raw_payload"]["value"], 9.99)

        # 午夜前后的跨日重复对（23:59:59 本地）同样只算一个样本。
        midnight_new = self.svc.ingest(
            device_id="GW-NAN-UP", sensor_id="SENS-MIDNIGHT",
            collected_at="2026-12-04T23:59:59+08:00", value=4.0, protocol="v2",
        )
        midnight_old = self.svc.ingest(
            device_id="GW-NAN-UP", sensor_id="SENS-MIDNIGHT",
            collected_at="2026-12-04 23:59:59", value=4.0, protocol="v1",
        )
        self.assertTrue(midnight_old["duplicate_representation"])
        self.assertEqual(midnight_new["sample"]["id"], midnight_old["sample"]["id"])
        self.assertEqual(midnight_old["sample"]["instant_utc"], "2026-12-04T15:59:59Z")

        # 3) 另一批旧网关仍发本地时间：午夜两侧各一条，窗口边界三条应排除。
        self.svc.ingest(device_id="GW-NAN-OLD", sensor_id="SENS-OLD-2355",
                        collected_at="2026-12-04 23:55:00", value=10, protocol="v1")
        self.svc.ingest(device_id="GW-NAN-OLD", sensor_id="SENS-OLD-0010",
                        collected_at="2026-12-05 00:10:00", value=11, protocol="v1")
        self.svc.ingest(device_id="GW-NAN-OLD", sensor_id="SENS-EDGE-BEFORE",
                        collected_at="2026-12-04 19:59:00", value=1, protocol="v1")
        self.svc.ingest(device_id="GW-NAN-OLD", sensor_id="SENS-EDGE-END",
                        collected_at="2026-12-05 08:00:00", value=2, protocol="v1")
        self.svc.ingest(device_id="GW-NAN-OLD", sensor_id="SENS-EDGE-AFTER",
                        collected_at="2026-12-05 08:01:00", value=3, protocol="v1")

        # 4) 未登记设备的旧本地时间无法还原 → 待核，不得赋服务器时区。
        pending9 = self.svc.ingest(
            device_id="GW-UNKNOWN-9", collected_at="2026-12-05 00:07:00",
            value=5, protocol="v1",
        )
        pending10 = self.svc.ingest(
            device_id="GW-UNKNOWN-10", collected_at="2026-12-05 00:09:00",
            value=6, protocol="v1",
        )
        self.assertEqual(pending9["status"], "待核")
        self.assertIsNone(pending9["sample"]["instant_utc"])
        self.assertIn("设备未登记所属时区", pending9["sample"]["reason"])
        self.assertIsNone(pending10["sample"]["instant_utc"])
        pending_list = self.svc.list_pending()
        self.assertEqual({p["device_id"] for p in pending_list}, {"GW-UNKNOWN-9", "GW-UNKNOWN-10"})

        # 5) 分析员提交跨日夜班批次（先确认前的回执）：此刻可核样本应为 7 条。
        batch = self.svc.create_batch(
            reference="NIGHT-SOUTH-20261205",
            name="南岸跨日夜班归集批次",
            segment="南岸桥段",
            start="2026-12-04 20:00",
            end="2026-12-05 08:00",
            timezone="Asia/Shanghai",
            submitted_by="分析师-林",
            claimed_count=7,
        )
        receipt = batch["receipt"]
        self.assertEqual(receipt["caliber"], "v2")
        self.assertEqual(receipt["counts"]["used_samples"], 7)
        self.assertEqual(receipt["counts"]["merged_duplicate_representations"], 2)
        used_ids = [s["id"] for s in receipt["used_samples"]]
        self.assertEqual(len(used_ids), len(set(used_ids)))  # 无重复样本
        # 回执逐条列出可核样本的原时区依据与原报文表示。
        ref_sample = next(s for s in receipt["used_samples"] if s["sensor_id"] == "SENS-NAN-REF-01")
        self.assertEqual(ref_sample["timezone_basis"], "Asia/Shanghai")
        self.assertEqual(ref_sample["representation_count"], 2)
        self.assertTrue(all("raw_time" in r for r in ref_sample["representations"]))
        # 同编号重复提交返回原批次（幂等）。
        again = self.svc.create_batch(
            reference="NIGHT-SOUTH-20261205", segment="南岸桥段",
            start="2026-12-04 20:00", end="2026-12-05 08:00", timezone="Asia/Shanghai",
        )
        self.assertTrue(again["idempotent"])
        self.assertEqual(again["batch"]["id"], batch["batch"]["id"])

        # 6) 补足时区：登记 GW-UNKNOWN-9 即自动还原其待核记录；
        #    GW-UNKNOWN-10 走显式补时区接口，随后登记桥段归属。
        reg9 = self.svc.register_device(
            device_id="GW-UNKNOWN-9", timezone="Asia/Shanghai", segment="南岸桥段",
            name="南岸补登网关9",
        )
        self.assertEqual(len(reg9["resolved_pending"]), 1)
        recovered9 = self.svc.get_sample(pending9["sample"]["id"])
        self.assertEqual(recovered9["status"], "有效")
        self.assertEqual(recovered9["instant_utc"], "2026-12-04T16:07:00Z")

        supp10 = self.svc.supplement_sample(pending10["sample"]["id"], timezone="Asia/Shanghai")
        self.assertFalse(supp10["merged"])
        self.assertEqual(supp10["sample"]["status"], "有效")
        self.assertEqual(supp10["sample"]["instant_utc"], "2026-12-04T16:09:00Z")
        self.assertEqual(supp10["sample"]["tz_source"], "supplemented")
        self.svc.register_device(
            device_id="GW-UNKNOWN-10", timezone="Asia/Shanghai", segment="南岸桥段",
            name="南岸补登网关10",
        )

        # 7) 分析员确认批次：重新对账，9 条可核样本全部入回执，待核清零。
        confirmed = self.svc.confirm_batch(batch["batch"]["id"])
        creceipt = confirmed["receipt"]
        self.assertEqual(confirmed["batch"]["status"], "已确认")
        self.assertEqual(creceipt["counts"]["used_samples"], 9)
        self.assertEqual(creceipt["counts"]["pending_excluded"], 0)
        final_ids = {s["id"] for s in creceipt["used_samples"]}
        self.assertIn(pending9["sample"]["id"], final_ids)
        self.assertIn(pending10["sample"]["id"], final_ids)
        # 午夜前后边界读数没有混入（19:59 / 08:00 整点 / 08:01）。
        sensors_in_window = {s["sensor_id"] for s in creceipt["used_samples"]}
        self.assertNotIn("SENS-EDGE-BEFORE", sensors_in_window)
        self.assertNotIn("SENS-EDGE-END", sensors_in_window)
        self.assertNotIn("SENS-EDGE-AFTER", sensors_in_window)
        self.assertIn("SENS-OLD-2355", sensors_in_window)
        self.assertIn("SENS-OLD-0010", sensors_in_window)

        # 8) 异地登记时区的同窗文本按其自身时区确定跨日边界，瞬间不同。
        self.svc.ingest(
            device_id="GW-XI-URUMQI", sensor_id="SENS-XI-0005",
            collected_at="2026-12-05 00:05:00", value=7, protocol="v1",
        )
        west = self.svc.create_batch(
            reference="NIGHT-WEST-20261205", segment="西岸桥段",
            start="2026-12-04 20:00", end="2026-12-05 08:00", timezone="Asia/Urumqi",
        )
        west_used = west["receipt"]["used_samples"]
        self.assertEqual(len(west_used), 1)
        self.assertEqual(west_used[0]["instant_utc"], "2026-12-04T18:05:00Z")

        # 9) 迁移失败期间，已交付的旧口径窗口仍可按 legacy 复算且结果稳定。
        legacy = self.svc.create_batch(
            reference="DELIVERED-LEGACY-01", segment="南岸桥段",
            start="2026-12-04 20:00", end="2026-12-05 08:00",
            caliber="legacy",
        )
        legacy_confirmed = self.svc.confirm_batch(legacy["batch"]["id"])
        self.assertEqual(legacy_confirmed["batch"]["status"], "已确认")
        delivered_counts = legacy_confirmed["receipt"]["counts"]
        # 旧口径只数无时区原始报文：旧表示对、午夜旧表示、两条旧网关、两条补登记录 = 6。
        self.assertEqual(delivered_counts["matched_messages"], 6)
        self.assertEqual(delivered_counts["deduped_samples"], 6)

        status = self.svc.set_migration_state("failed")
        self.assertEqual(status["migration_state"], "failed")
        recompute = self.svc.recompute_batch(legacy["batch"]["id"], caliber="legacy")
        self.assertEqual(recompute["receipt"]["counts"], delivered_counts)
        delivered_msg_ids = [m["id"] for m in legacy_confirmed["receipt"]["deduped_messages"]]
        recompute_msg_ids = [m["id"] for m in recompute["receipt"]["deduped_messages"]]
        self.assertEqual(recompute_msg_ids, delivered_msg_ids)

        # 失败期间新的待核数据补足时区后仍可继续办理。
        fail_pending = self.svc.ingest(
            device_id="GW-FAIL-1", collected_at="2026-12-05 00:30:00", value=8, protocol="v1",
        )
        self.assertEqual(fail_pending["status"], "待核")
        resolved = self.svc.register_device(
            device_id="GW-FAIL-1", timezone="Asia/Shanghai", segment="南岸桥段",
        )
        self.assertEqual(len(resolved["resolved_pending"]), 1)
        self.assertEqual(self.svc.get_sample(fail_pending["sample"]["id"])["status"], "有效")

        # v2 口径复算同一批次得到当前对账真相（9 条南岸样本）。
        v2_recompute = self.svc.recompute_batch(legacy["batch"]["id"], caliber="v2")
        self.assertEqual(v2_recompute["receipt"]["counts"]["used_samples"], 10)  # 9 + GW-FAIL-1@00:30

    # ---- 存量扫描迁移 -------------------------------------------------

    def test_backfill_legacy_classifies_resolved_pending_and_garbage(self):
        records = [
            {"传感器编号": "GW-NAN-OLD", "采集时刻": "2026-12-05 00:20:00", "数值": "12.5", "单位": "mm"},
            {"传感器编号": "GW-MIG-UNKNOWN", "采集时刻": "2026-12-05 00:21:00", "数值": "1"},
            {"传感器编号": "RAW_-0001", "采集时刻": "原始读数样例1", "数值": "样例"},
        ]
        result = self.svc.backfill_legacy(records)
        summary = result["report"]["summary"]
        self.assertEqual(summary["received"], 3)
        self.assertEqual(summary["resolved"], 1)
        self.assertEqual(summary["pending"], 2)
        pending = self.svc.list_pending()
        reasons = {p["device_id"]: p["reason"] for p in pending}
        self.assertIn("GW-MIG-UNKNOWN", reasons)
        self.assertIn("RAW_-0001", reasons)
        # 同一批存量重复扫描完全幂等。
        again = self.svc.backfill_legacy(records)
        self.assertEqual(again["report"]["summary"]["replayed"], 3)
        self.assertEqual(self.store.counts()["messages"], 3)


class GenericModuleIntegrationTests(unittest.TestCase):
    """既有 sensor / agg_batch 模块与 v2 引擎的衔接。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # 只为构造临时 WorkbenchStore 而临时设置环境，构造后立即还原，
        # 避免污染同进程内其它测试模块使用的 app.store 全局单例。
        old_wb_env = os.environ.get("WORKBENCH_DB")
        os.environ["WORKBENCH_DB"] = str(Path(self._tmp.name) / "workbench.sqlite3")
        try:
            self.workbench = WorkbenchStore()
        finally:
            if old_wb_env is None:
                os.environ.pop("WORKBENCH_DB", None)
            else:
                os.environ["WORKBENCH_DB"] = old_wb_env

        from app.services import base as base_module

        self._store_patch = patch.object(base_module, "store", self.workbench)
        self._store_patch.start()
        self.addCleanup(self._store_patch.stop)

        self.time_store = TimeStore(Path(self._tmp.name) / "time_v2.sqlite3")
        self._old_time_store = time_service.store
        time_service.store = self.time_store
        self.addCleanup(setattr, time_service, "store", self._old_time_store)

    def test_sensor_registration_syncs_timezone_and_agg_confirm_reconciles(self):
        from app.services.agg_batch import AggBatchService
        from app.services.sensor import SensorService

        sensor_service = SensorService()
        entry, missing = sensor_service.create_entry(
            {
                "传感器编号": "GW-NAN-UP",
                "安装桥段": "南岸桥段",
                "测量类型": "位移",
                "时区": "Asia/Shanghai",
            }
        )
        self.assertEqual(missing, [])
        devices = time_service.list_devices()
        self.assertTrue(
            any(
                d["device_id"] == "GW-NAN-UP"
                and d["timezone"] == "Asia/Shanghai"
                and d["segment"] == "南岸桥段"
                for d in devices
            )
        )
        self.assertIn("时区登记", entry)

        # 非法时区不阻断资料登记，但留下警告（该设备读数将进入待核）。
        bad, bad_missing = sensor_service.create_entry(
            {
                "传感器编号": "GW-BAD-TZ",
                "安装桥段": "南岸桥段",
                "测量类型": "振动",
                "时区": "Not/AZone",
            }
        )
        self.assertEqual(bad_missing, [])
        self.assertIn("时区登记警告", bad)

        # 旧新两种表示同瞬间 → 一个有效样本。
        time_service.ingest(
            device_id="GW-NAN-UP", sensor_id="S1",
            collected_at="2026-12-05 00:05:00", value=1, protocol="v1",
        )
        time_service.ingest(
            device_id="GW-NAN-UP", sensor_id="S1",
            collected_at="2026-12-05T00:05:00+08:00", value=1, protocol="v2",
        )

        batch_service = AggBatchService()
        batch, missing = batch_service.create_entry(
            {
                "覆盖桥段": "南岸桥段",
                "时间窗口": "2026-12-04 20:00~2026-12-05 08:00",
                "采读数": "1",
            }
        )
        self.assertEqual(missing, [])
        updated, message = batch_service.run_action(batch["id"], "提交确认")
        receipt = updated["时间对账回执"]
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["counts"]["used_samples"], 1)
        self.assertEqual(receipt["counts"]["merged_duplicate_representations"], 1)
        self.assertEqual(receipt["claimed_count"], 1)
        self.assertTrue(receipt["count_match"])
        self.assertIn("同一桥段窗口", message)

        # 回执随批次记录持久化，重新查询仍可查回。
        reloaded = batch_service.get_entry(batch["id"])
        self.assertIsNotNone(reloaded)
        self.assertIn("时间对账回执", reloaded)
        self.assertEqual(reloaded["status"], "待确认")


@unittest.skipUnless(HAS_TEST_CLIENT, "未安装 httpx，跳过 FastAPI TestClient 契约测试")
class HttpV2ContractTests(unittest.TestCase):
    """通过 ASGI 栈验证路由顺序、中文别名与关键 HTTP 契约。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = TimeStore(Path(self._tmp.name) / "http_time.db")
        self._old_store = time_service.store
        time_service.store = self.store
        self.addCleanup(setattr, time_service, "store", self._old_store)
        from app.main import app

        self.client = TestClient(app)

    def test_route_ordering_and_full_http_flow(self):
        # 两级路径不能被通用 /api/{module}/{entry_id} 动态路由吞掉。
        r = self.client.get("/api/v2/batches")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(r.json()["total"], 0)

        r = self.client.post("/api/v2/devices", json={
            "设备编号": "GW-NAN-UP", "覆盖桥段": "南岸桥段", "时区": "Asia/Shanghai",
        })
        self.assertEqual(r.status_code, 201, r.text)

        r = self.client.post("/api/v2/readings/v1", json={
            "device_id": "GW-NAN-UP", "sensor_id": "S1",
            "collected_at": "2026-12-05 00:05:00", "value": 1,
        })
        self.assertEqual(r.status_code, 201, r.text)
        old_id = r.json()["sample"]["id"]
        old_message_id = r.json()["message_id"]
        self.assertEqual(r.json()["sample"]["instant_utc"], "2026-12-04T16:05:00Z")

        r = self.client.post("/api/v2/readings/v2", json={
            "device_id": "GW-NAN-UP", "sensor_id": "S1",
            "collected_at": "2026-12-05T00:05:00+08:00", "value": 1,
        })
        self.assertEqual(r.status_code, 201, r.text)
        body = r.json()
        self.assertTrue(body["duplicate_representation"])
        self.assertEqual(body["sample"]["id"], old_id)

        r = self.client.post("/api/v2/readings/v2", json={
            "device_id": "GW-NAN-UP", "collected_at": "2026-12-05 00:05:00", "value": 1,
        })
        self.assertEqual(r.status_code, 422)

        r = self.client.post("/api/v2/batches", json={
            "segment": "南岸桥段", "start": "2026-12-04 20:00", "end": "2026-12-05 08:00",
            "timezone": "Asia/Shanghai", "reference": "HTTP-NIGHT-1",
        })
        self.assertEqual(r.status_code, 201, r.text)
        batch_id = r.json()["batch"]["id"]
        self.assertEqual(r.json()["receipt"]["counts"]["used_samples"], 1)

        r = self.client.post(f"/api/v2/batches/{batch_id}/confirm")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["batch"]["status"], "已确认")
        self.assertEqual(r.json()["receipt"]["counts"]["used_samples"], 1)

        r = self.client.get(f"/api/v2/messages/{old_message_id}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["message"]["raw_payload"]["collected_at"], "2026-12-05 00:05:00")

        r = self.client.post("/api/v2/migration/state", json={"state": "failed"})
        self.assertEqual(r.status_code, 200)
        r = self.client.post(f"/api/v2/batches/{batch_id}/recompute", json={"caliber": "legacy"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["caliber"], "legacy")

        schema = self.client.get("/openapi.json").json()
        self.assertGreaterEqual(sum(p.startswith("/api/v2") for p in schema["paths"]), 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
