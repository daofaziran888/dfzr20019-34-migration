#!/usr/bin/env python3
"""端到端场景验证：启动真实 uvicorn，用 urllib 走完整条时间 v2 迁移故事线。

仅用标准库；由 backend/.venv/bin/python 运行。结束后自动关闭服务。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path("/workspace/backend")
BASE = "http://127.0.0.1:8011"

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global CHECKS
    CHECKS += 1
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(f"{name} {detail}")


def call(method: str, path: str, body: dict | list | None = None, expect: int = 200):
    data = None
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    raw = b""
    status = 0
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b""
        status = exc.code
    except Exception as exc:  # connection-level failure
        check(f"{method} {path} -> {expect}", False, f"connection error: {exc}")
        return 0, {}
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except json.JSONDecodeError:
        payload = {"_raw": raw.decode("utf-8", "replace")[:500]}
    check(f"{method} {path} -> {expect}", status == expect,
          f"got {status}: {str(payload)[:300]}")
    return status, payload


def wait_health(timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=3) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.4)
    raise RuntimeError("server did not become healthy")


def main() -> int:
    runtime = Path(tempfile.mkdtemp(prefix="timev2-e2e-"))
    env = {
        **os.environ,
        "TIME_V2_DB": str(runtime / "time_v2.sqlite3"),
        "WORKBENCH_DB": str(runtime / "workbench.sqlite3"),
        "DISPATCH_DB": str(runtime / "dispatch.sqlite3"),
        "PYTHONPATH": str(BACKEND),
    }
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", "8011"],
        cwd=str(BACKEND), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        wait_health()
        print("== server healthy; runtime dir:", runtime)

        # 路由顺序：/api/v2/batches 不能被通用 /api/{module}/{entry_id} 吞掉。
        _, lst = call("GET", "/api/v2/batches")
        check("GET /api/v2/batches 命中 v2 路由", lst.get("ok") is True and lst.get("total") == 0)
        _, devs0 = call("GET", "/api/v2/devices")
        check("GET /api/v2/devices 命中 v2 路由", devs0.get("total") == 0)

        # 0) 分析师通过既有传感器登记接口登记设备时区（中文契约 + 新“时区”字段）。
        _, sen = call("POST", "/api/intake/sensor", {
            "传感器编号": "GW-NAN-UP", "安装桥段": "南岸桥段", "测量类型": "位移",
            "采样频率": "1Hz", "时区": "Asia/Shanghai", "负责人": "陈工",
        }, expect=201)
        check("intake 传感器带时区登记成功", sen.get("ok") is True, str(sen)[:300])
        _, devs = call("GET", "/api/v2/devices")
        check("传感器登记同步到 v2 设备台账",
              any(d["device_id"] == "GW-NAN-UP" and d["timezone"] == "Asia/Shanghai"
                  and d["segment"] == "南岸桥段" for d in devs["items"]),
              str(devs)[:300])

        call("POST", "/api/v2/devices", {
            "device_id": "GW-NAN-OLD", "name": "南岸旧批网关", "segment": "南岸桥段",
            "timezone": "Asia/Shanghai",
        }, expect=201)
        call("POST", "/api/v2/devices", {
            "device_id": "GW-XI-URUMQI", "name": "西岸网关", "segment": "西岸桥段",
            "timezone": "Asia/Urumqi",
        }, expect=201)
        # 非法时区必须 422，且不得静默使用服务器时区。
        call("POST", "/api/v2/devices", {"device_id": "GW-BAD", "timezone": "Mars/Base"}, expect=422)

        # 1) 南岸网关升级重放 00:05 读数组（v2 RFC3339），连送两次。
        group = [
            {"device_id": "GW-NAN-UP", "sensor_id": "SENS-DISP-01",
             "collected_at": "2026-12-05T00:05:00+08:00", "value": 1.21, "unit": "mm"},
            {"device_id": "GW-NAN-UP", "sensor_id": "SENS-DISP-02",
             "collected_at": "2026-12-05T00:05:00+08:00", "value": 2.32, "unit": "mm"},
            {"device_id": "GW-NAN-UP", "sensor_id": "SENS-DISP-03",
             "collected_at": "2026-12-05T00:05:00+08:00", "value": 3.43, "unit": "mm"},
        ]
        _, b1 = call("POST", "/api/v2/readings/batch", {"messages": group}, expect=201)
        check("南岸重放组首次 3 条有效", b1["summary"]["created_samples"] == 3, str(b1["summary"]))
        _, b2 = call("POST", "/api/v2/readings/batch", {"messages": group}, expect=201)
        check("南岸重放组第二次全部幂等重放", b2["summary"]["replayed"] == 3, str(b2["summary"]))

        # 2) 旧/新两种报文同一设备同一瞬间 → 一个有效样本，原文可查回。
        _, old = call("POST", "/api/v2/readings/v1", {
            "device_id": "GW-NAN-UP", "sensor_id": "SENS-REF-01",
            "collected_at": "2026-12-05 00:05:00", "value": 9.99,
        }, expect=201)
        check("旧表示按登记时区还原为 16:05Z",
              old["sample"]["instant_utc"] == "2026-12-04T16:05:00Z", str(old["sample"]))
        _, new = call("POST", "/api/v2/readings/v2", {
            "device_id": "GW-NAN-UP", "sensor_id": "SENS-REF-01",
            "collected_at": "2026-12-05T00:05:00+08:00", "value": 9.99,
        }, expect=201)
        check("新表示归并到同一有效样本",
              new["duplicate_representation"] is True and new["sample"]["id"] == old["sample"]["id"],
              str(new.get("sample", {}).get("id")))
        _, detail = call("GET", f"/api/v2/samples/{old['sample']['id']}")
        check("样本保留两种原报文表示", detail["sample"]["representation_count"] == 2,
              str(detail["sample"].get("representations"))[:300])
        _, msg = call("GET", f"/api/v2/messages/{old['message_id']}")
        check("原报文表示可查回且原始时间字符串不变",
              msg["message"]["raw_payload"]["collected_at"] == "2026-12-05 00:05:00",
              str(msg["message"]["raw_payload"])[:300])
        # v2 端点拒绝无时区时间。
        call("POST", "/api/v2/readings/v2",
             {"device_id": "GW-NAN-UP", "collected_at": "2026-12-05 00:05:00", "value": 1},
             expect=422)

        # 午夜前后的跨日重复对（23:59:59 本地）同样归并为一个样本。
        _, mid_new = call("POST", "/api/v2/readings/v2", {
            "device_id": "GW-NAN-UP", "sensor_id": "SENS-MIDNIGHT",
            "collected_at": "2026-12-04T23:59:59+08:00", "value": 4.0,
        }, expect=201)
        _, mid_old = call("POST", "/api/v2/readings/v1", {
            "device_id": "GW-NAN-UP", "sensor_id": "SENS-MIDNIGHT",
            "collected_at": "2026-12-04 23:59:59", "value": 4.0,
        }, expect=201)
        check("午夜跨日旧新表示归并",
              mid_old["duplicate_representation"] is True
              and mid_old["sample"]["id"] == mid_new["sample"]["id"]
              and mid_old["sample"]["instant_utc"] == "2026-12-04T15:59:59Z",
              str(mid_old.get("sample"))[:200])

        # 3) 另一批旧网关本地时间，午夜两侧 + 边界排除。
        for sensor, ts, val in [
            ("SENS-OLD-2355", "2026-12-04 23:55:00", 10),
            ("SENS-OLD-0010", "2026-12-05 00:10:00", 11),
            ("SENS-EDGE-BEFORE", "2026-12-04 19:59:00", 1),
            ("SENS-EDGE-END", "2026-12-05 08:00:00", 2),
            ("SENS-EDGE-AFTER", "2026-12-05 08:01:00", 3),
        ]:
            call("POST", "/api/v2/readings/v1",
                 {"device_id": "GW-NAN-OLD", "sensor_id": sensor,
                  "collected_at": ts, "value": val}, expect=201)

        # 4) 未登记设备 → 待核（不得赋服务器 UTC）。
        _, p9 = call("POST", "/api/v2/readings", {
            "设备编号": "GW-UNKNOWN-9", "采集时刻": "2026-12-05 00:07:00", "数值": 5,
        }, expect=201)
        check("未登记设备旧记录置待核且无绝对瞬间",
              p9["status"] == "待核" and p9["sample"]["instant_utc"] is None, str(p9)[:300])
        _, p10 = call("POST", "/api/v2/readings/v1", {
            "device_id": "GW-UNKNOWN-10", "collected_at": "2026-12-05 00:09:00", "value": 6,
        }, expect=201)
        _, pending = call("GET", "/api/v2/pending")
        check("待核清单包含两条", pending["total"] == 2, str(pending["total"]))

        # 5) 分析员经既有归集批次接口提交跨日夜班批次并“提交确认”，
        #    触发通用 agg_batch 动作里的 v2 对账回执。
        _, agg = call("POST", "/api/intake/agg_batch", {
            "覆盖桥段": "南岸桥段",
            "时间窗口": "2026-12-04 20:00~2026-12-05 08:00",
            "采读数": "7",
            "负责人": "分析师-林",
        }, expect=201)
        agg_id = agg["entry"]["id"]
        _, action = call("POST", f"/api/agg_batch/{agg_id}/actions",
                         {"action": "提交确认", "remark": "夜班批次确认"}, expect=200)
        receipt = action["entry"].get("时间对账回执", {})
        check("通用归集批次确认生成对账回执", receipt.get("ok") is True, str(receipt)[:300])
        check("首次对账可核样本=7（含归并对与重放组）",
              receipt.get("counts", {}).get("used_samples") == 7,
              str(receipt.get("counts")))
        check("归并重复表示=2", receipt.get("counts", {}).get("merged_duplicate_representations") == 2,
              str(receipt.get("counts")))
        check("回执列出样本明细", len(receipt.get("used_samples", [])) == 7)
        print("    回执计数:", json.dumps(receipt.get("counts"), ensure_ascii=False))

        # 6) 补足时区后继续办理：登记 GW-UNKNOWN-9；显式补 GW-UNKNOWN-10 再登记桥段。
        _, reg9 = call("POST", "/api/v2/devices", {
            "device_id": "GW-UNKNOWN-9", "name": "南岸补登9", "segment": "南岸桥段",
            "timezone": "Asia/Shanghai",
        }, expect=201)
        check("登记设备自动还原待核记录",
              len(reg9.get("resolved_pending", [])) == 1
              and reg9["resolved_pending"][0]["status"] == "有效", str(reg9)[:300])
        _, supp10 = call("POST", f"/api/v2/samples/{p10['sample']['id']}/supplement",
                          {"时区": "Asia/Shanghai"}, expect=200)
        check("显式补足时区成功且瞬间正确",
              supp10["sample"]["status"] == "有效"
              and supp10["sample"]["instant_utc"] == "2026-12-04T16:09:00Z",
              str(supp10["sample"])[:300])
        call("POST", "/api/v2/devices", {
            "device_id": "GW-UNKNOWN-10", "segment": "南岸桥段", "timezone": "Asia/Shanghai",
        }, expect=201)

        # 7) v2 专用批次确认：9 条可核样本，午夜边界不漏不重。
        _, batch = call("POST", "/api/v2/batches", {
            "reference": "NIGHT-SOUTH-20261205", "name": "南岸跨日夜班",
            "segment": "南岸桥段", "start": "2026-12-04 20:00", "end": "2026-12-05 08:00",
            "timezone": "Asia/Shanghai", "submitted_by": "分析师-林", "claimed_count": 9,
        }, expect=201)
        bid = batch["batch"]["id"]
        # 本脚本中两条待核已在创建前补足时区，故创建回执即为 9；确认会再对账固化。
        check("批次创建回执 used=9（补时区后）", batch["receipt"]["counts"]["used_samples"] == 9,
              str(batch["receipt"]["counts"]))
        _, confirmed = call("POST", f"/api/v2/batches/{bid}/confirm", expect=200)
        cc = confirmed["receipt"]["counts"]
        check("确认后 used=9 且待核=0", cc["used_samples"] == 9 and cc["pending_excluded"] == 0, str(cc))
        sensors = {s.get("sensor_id") for s in confirmed["receipt"]["used_samples"]}
        check("边界外三条未计入", not ({"SENS-EDGE-BEFORE", "SENS-EDGE-END", "SENS-EDGE-AFTER"} & sensors),
              str(sensors))
        check("午夜两侧旧网关读数计入", {"SENS-OLD-2355", "SENS-OLD-0010"} <= sensors, str(sensors))
        check("补登两条进入回执", {p9["sample"]["id"], p10["sample"]["id"]} <=
              {s["id"] for s in confirmed["receipt"]["used_samples"]})
        _, batch_get = call("GET", f"/api/v2/batches/{bid}")
        check("批次详情可查回固化回执", batch_get["batch"]["status"] == "已确认"
              and batch_get["receipt"]["counts"]["used_samples"] == 9)

        # 8) 旧口径已交付窗口 + 迁移失败复算。
        _, legacy = call("POST", "/api/v2/batches", {
            "reference": "DELIVERED-LEGACY-01", "segment": "南岸桥段",
            "start": "2026-12-04 20:00", "end": "2026-12-05 08:00", "caliber": "legacy",
        }, expect=201)
        lid = legacy["batch"]["id"]
        call("POST", f"/api/v2/batches/{lid}/confirm", expect=200)
        delivered_counts = legacy["receipt"]["counts"]
        _, fail_state = call("POST", "/api/v2/migration/state", {"state": "failed"}, expect=200)
        check("迁移状态可置失败", fail_state["status"]["migration_state"] == "failed")
        _, recompute = call("POST", f"/api/v2/batches/{lid}/recompute",
                            {"caliber": "legacy"}, expect=200)
        check("失败期间旧口径复算计数与交付时一致",
              recompute["receipt"]["counts"] == delivered_counts,
              f"delivered={delivered_counts} recompute={recompute['receipt']['counts']}")
        # 失败期间待核仍可补。
        _, fp = call("POST", "/api/v2/readings/v1", {
            "device_id": "GW-FAIL-1", "collected_at": "2026-12-05 00:30:00", "value": 8,
        }, expect=201)
        check("失败期间新记录先待核", fp["status"] == "待核")
        _, fr = call("POST", "/api/v2/devices", {
            "device_id": "GW-FAIL-1", "segment": "南岸桥段", "timezone": "Asia/Shanghai",
        }, expect=201)
        check("失败期间补时区仍可还原",
              fr["resolved_pending"][0]["status"] == "有效", str(fr)[:200])
        call("POST", "/api/v2/migration/state", {"state": "healthy"}, expect=200)

        # 9) 扫描通用 raw_reading 旧字段（含种子样例垃圾值 → 待核）。
        _, bf = call("POST", "/api/v2/migration/backfill", {}, expect=200)
        summ = bf["report"]["summary"]
        check("旧库扫描返回报告", summ["received"] >= 3 and summ["pending"] >= 3, str(summ))
        _, mstatus = call("GET", "/api/v2/migration/status")
        check("迁移状态计数完整", mstatus["status"]["counts"]["devices"] >= 6, str(mstatus["status"]["counts"]))

        # 10) OpenAPI 包含 v2 契约。
        with urllib.request.urlopen(BASE + "/openapi.json", timeout=10) as resp:
            schema = json.loads(resp.read().decode())
        v2_paths = [p for p in schema["paths"] if p.startswith("/api/v2")]
        check("OpenAPI 暴露 v2 端点", len(v2_paths) >= 15, f"{len(v2_paths)} paths")

        print(f"\n== {CHECKS - len(FAILURES)}/{CHECKS} checks passed ==")
        if FAILURES:
            print("FAILURES:")
            for f in FAILURES:
                print(" -", f)
            return 1
        print("E2E SCENARIO OK")
        return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        out = server.stdout.read() if server.stdout else ""
        if FAILURES and out:
            print("---- server output tail ----")
            print("\n".join(out.splitlines()[-30:]))


if __name__ == "__main__":
    sys.exit(main())
