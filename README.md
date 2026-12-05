# 桥梁结构监测数据总线服务

接收各桥址传感器上报的位移、应变与振动数据，按桥梁分段和采集周期归集，将分析批次结果推送至第三方评估平台。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 采集时刻协议 v2（时区迁移）

采集时刻上报已迁移到带时区的 RFC 3339（如 `2026-12-05T00:05:00+08:00`）。新旧协议并存期间，时间口径子系统位于 `app/timev2/`，持久化在 `backend/runtime/time_v2.sqlite3`（可用 `TIME_V2_DB` 覆盖），路由前缀 `/api/v2`，OpenAPI 见 `/openapi.json` 的“时间协议 v2 迁移”分组。

核心规则：

- **设备时区台账**：旧报文只有本地墙钟时间时，按已登记设备（网关/传感器）所属 IANA 时区还原绝对瞬间；未登记设备或非法时区的记录置 `待核`，**绝不回退服务器时区**（服务容器为 UTC 时也不会把 `00:05` 当成 `00:05Z`）。可经 `POST /api/v2/devices` 登记，或在 `POST /api/intake/sensor` 的 `时区` 字段登记（会自动同步台账并还原该设备的待核记录）。
- **跨协议去重**：同一设备（及测点）与同一采样瞬间的 v1 本地表示、v2 RFC3339 表示归并为**一个有效样本**；每份原始报文完整保存在 `messages`，可经 `GET /api/v2/messages/{id}` 或 `GET /api/v2/samples/{id}` 的 `representations` 查回原文与原始时间字符串。相同报文重放按内容指纹幂等返回。
- **待核补全**：`GET /api/v2/pending` 看待核清单；`POST /api/v2/samples/{id}/supplement` 补 `时区` 或绑定 `device_id` 后即可还原并并入归集；登记设备时区也会自动办理其待核记录。
- **桥段窗口与回执**：`POST /api/v2/batches` 按 `覆盖桥段 + 跨日时间窗口 + 窗口时区` 归集，窗口按 `[start, end)` 半开、以可追原时区的采样瞬间确定跨日边界（夜班 `20:00→次日08:00` 覆盖午夜两侧）。回执 `receipt.used_samples` 逐条列出使用的可核样本（归一化 UTC 瞬间、原时区依据、原报文表示），并给出归并表示数与排除的待核数；`POST /api/v2/batches/{id}/confirm` 重新对账并固化回执。既有 `POST /api/intake/agg_batch` 批次在执行 `提交确认`/`生成批次` 动作时会自动做同一套对账，回执写入批次记录的 `时间对账回执`。
- **旧口径复算与迁移失败**：`POST /api/v2/batches/{id}/recompute` 支持 `caliber=legacy`（只比较无时区原始字面值，不做时区换算/跨协议归并）与 `caliber=v2`。`POST /api/v2/migration/state` 可标记 `healthy/failed`；迁移失败期间已交付窗口仍可按 legacy 复算且结果稳定，待核数据补时区后照常办理。`POST /api/v2/migration/backfill` 扫描通用 `raw_reading` 旧字段（也可在 body 传 `records`），返回逐条迁移报告。

常用端点速览：

```sh
curl -X POST http://127.0.0.1:8000/api/v2/devices -H 'Content-Type: application/json' \
  -d '{"device_id":"GW-SOUTH-01","name":"南岸网关","segment":"南岸桥段","timezone":"Asia/Shanghai"}'
curl -X POST http://127.0.0.1:8000/api/v2/readings/v2 -H 'Content-Type: application/json' \
  -d '{"device_id":"GW-SOUTH-01","sensor_id":"S1","collected_at":"2026-12-05T00:05:00+08:00","value":1.2}'
curl -X POST http://127.0.0.1:8000/api/v2/batches -H 'Content-Type: application/json' \
  -d '{"segment":"南岸桥段","start":"2026-12-04 20:00","end":"2026-12-05 08:00","timezone":"Asia/Shanghai"}'
```

验证：`make test` 运行全部契约与场景测试（含 `tests/test_time_migration.py` 的完整南岸重放/旧新归并/夜班跨日/待核恢复/失败复算故事线）；`backend/.venv/bin/python /workspace/e2e_verify.py` 会在 8011 端口启动真实服务并执行 73 项 HTTP 场景断言。
