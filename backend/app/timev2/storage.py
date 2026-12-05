"""v2 时间迁移子系统的持久化层。

与通用模块的 JSON 快照库（``app.store``）分离，使用独立 SQLite 库
（``TIME_V2_DB`` 可覆盖路径，默认 ``backend/runtime/time_v2.sqlite3``），
保证报文原文、规范样本、去重身份与批次回执都可追溯、可重放。
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
from typing import Any, Iterator

DEFAULT_DB = Path(__file__).resolve().parents[2] / "runtime" / "time_v2.sqlite3"


class TimeStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.environ.get("TIME_V2_DB") or DEFAULT_DB)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    name TEXT,
                    segment TEXT,
                    timezone TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fingerprint TEXT UNIQUE NOT NULL,
                    protocol TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    sensor_id TEXT,
                    raw_time TEXT NOT NULL,
                    value TEXT,
                    unit TEXT,
                    raw_payload TEXT NOT NULL,
                    received_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedup_key TEXT UNIQUE,
                    device_id TEXT NOT NULL,
                    sensor_id TEXT,
                    instant_utc TEXT,
                    local_wall TEXT,
                    timezone_basis TEXT,
                    offset_minutes INTEGER,
                    tz_source TEXT,
                    status TEXT NOT NULL,
                    reason TEXT,
                    merged_into INTEGER,
                    canonical_message_id INTEGER,
                    value TEXT,
                    unit TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sample_messages (
                    sample_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    role TEXT NOT NULL DEFAULT 'representation',
                    PRIMARY KEY (sample_id, message_id)
                );

                CREATE TABLE IF NOT EXISTS batches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    reference TEXT UNIQUE,
                    name TEXT,
                    segment TEXT NOT NULL,
                    window_start_raw TEXT NOT NULL,
                    window_end_raw TEXT,
                    window_timezone TEXT,
                    caliber TEXT NOT NULL DEFAULT 'v2',
                    status TEXT NOT NULL DEFAULT '草稿',
                    submitted_by TEXT,
                    claimed_count INTEGER,
                    receipt_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    confirmed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS batch_samples (
                    batch_id INTEGER NOT NULL,
                    sample_id INTEGER NOT NULL,
                    inclusion TEXT NOT NULL,
                    note TEXT,
                    PRIMARY KEY (batch_id, sample_id, inclusion)
                );

                CREATE TABLE IF NOT EXISTS kv (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS migration_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_samples_status ON samples(status);
                CREATE INDEX IF NOT EXISTS idx_samples_device ON samples(device_id);
                CREATE INDEX IF NOT EXISTS idx_messages_device ON messages(device_id);
                CREATE INDEX IF NOT EXISTS idx_batch_samples_batch ON batch_samples(batch_id);
                """
            )

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------- devices ----------

    def upsert_device(self, row: dict[str, Any]) -> sqlite3.Row:
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO devices(device_id, name, segment, timezone, created_at, updated_at)
                VALUES (:device_id, :name, :segment, :timezone, :now, :now)
                ON CONFLICT(device_id) DO UPDATE SET
                    name=excluded.name,
                    segment=excluded.segment,
                    timezone=excluded.timezone,
                    updated_at=excluded.updated_at
                """,
                {**row, "now": row.get("now")},
            )
            return conn.execute(
                "SELECT * FROM devices WHERE device_id=?", (row["device_id"],)
            ).fetchone()

    def get_device(self, device_id: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM devices WHERE device_id=?", (device_id,)
            ).fetchone()

    def find_device_for_report(self, device_id: str | None, sensor_id: str | None) -> sqlite3.Row | None:
        """报文里的设备编号可能是网关号，也可能直接是传感器编号。"""
        with self.connect() as conn:
            for candidate in (device_id, sensor_id):
                if not candidate:
                    continue
                row = conn.execute(
                    "SELECT * FROM devices WHERE device_id=?", (candidate,)
                ).fetchone()
                if row:
                    return row
        return None

    def list_devices(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute("SELECT * FROM devices ORDER BY device_id").fetchall()
            )

    def devices_by_segment(self, segment: str) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    "SELECT * FROM devices WHERE segment=? ORDER BY device_id", (segment,)
                ).fetchall()
            )

    # ---------- messages ----------

    def insert_message(self, row: dict[str, Any]) -> sqlite3.Row:
        with self.tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages(fingerprint, protocol, device_id, sensor_id, raw_time,
                                     value, unit, raw_payload, received_at)
                VALUES (:fingerprint, :protocol, :device_id, :sensor_id, :raw_time,
                        :value, :unit, :raw_payload, :received_at)
                """,
                row,
            )
            return conn.execute(
                "SELECT * FROM messages WHERE id=?", (cur.lastrowid,)
            ).fetchone()

    def get_message_by_fingerprint(self, fingerprint: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM messages WHERE fingerprint=?", (fingerprint,)
            ).fetchone()

    def get_message(self, message_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()

    def messages_for_sample(self, sample_id: int) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT m.*, sm.role AS link_role
                    FROM messages m
                    JOIN sample_messages sm ON sm.message_id = m.id
                    WHERE sm.sample_id=?
                    ORDER BY m.id
                    """,
                    (sample_id,),
                ).fetchall()
            )

    # ---------- samples ----------

    def insert_sample(self, row: dict[str, Any]) -> sqlite3.Row:
        with self.tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO samples(dedup_key, device_id, sensor_id, instant_utc, local_wall,
                                   timezone_basis, offset_minutes, tz_source, status, reason,
                                   merged_into, canonical_message_id, value, unit,
                                   created_at, updated_at)
                VALUES (:dedup_key, :device_id, :sensor_id, :instant_utc, :local_wall,
                        :timezone_basis, :offset_minutes, :tz_source, :status, :reason,
                        :merged_into, :canonical_message_id, :value, :unit, :now, :now)
                """,
                {**row, "now": row.get("now")},
            )
            return conn.execute(
                "SELECT * FROM samples WHERE id=?", (cur.lastrowid,)
            ).fetchone()

    def get_sample(self, sample_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM samples WHERE id=?", (sample_id,)).fetchone()

    def get_sample_by_dedup(self, dedup_key: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM samples WHERE dedup_key=?", (dedup_key,)
            ).fetchone()

    def link_message(self, sample_id: int, message_id: int, role: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sample_messages(sample_id, message_id, role) VALUES (?,?,?)",
                (sample_id, message_id, role),
            )

    def attach_messages_to_sample(self, source_sample_id: int, target_sample_id: int) -> int:
        """把待核/重复样本下的全部报文挂到规范样本（补足时区后的合并）。"""
        with self.tx() as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT message_id FROM sample_messages WHERE sample_id=?",
                    (source_sample_id,),
                ).fetchall()
            ]
            for message_id in ids:
                conn.execute(
                    "INSERT OR IGNORE INTO sample_messages(sample_id, message_id, role) "
                    "VALUES (?,?, 'representation')",
                    (target_sample_id, message_id),
                )
            return len(ids)

    def update_sample_resolution(self, sample_id: int, fields: dict[str, Any]) -> None:
        fields["updated_at"] = fields.get("updated_at") or _now()
        assignments = ", ".join(f"{k}=:{k}" for k in fields)
        with self.tx() as conn:
            conn.execute(
                f"UPDATE samples SET {assignments} WHERE id=:id",
                {**fields, "id": sample_id},
            )

    def mark_sample_merged(self, sample_id: int, merged_into: int) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE samples SET status='已合并', merged_into=?, updated_at=? WHERE id=?",
                (merged_into, _now(), sample_id),
            )

    def list_samples(
        self,
        *,
        status: str | None = None,
        device_id: str | None = None,
        segment: str | None = None,
        include_merged: bool = False,
        limit: int = 500,
    ) -> list[sqlite3.Row]:
        sql = """
            SELECT DISTINCT s.*, d.segment AS segment, d.name AS device_name
            FROM samples s
            LEFT JOIN devices d ON d.device_id = s.device_id
        """
        clauses: list[str] = []
        params: list[Any] = []
        if not include_merged:
            clauses.append("s.status != '已合并'")
        if status:
            clauses.append("s.status = ?")
            params.append(status)
        if device_id:
            clauses.append("s.device_id = ?")
            params.append(device_id)
        if segment:
            clauses.append("d.segment = ?")
            params.append(segment)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY s.id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            return list(conn.execute(sql, params).fetchall())

    def list_pending(self, segment: str | None = None) -> list[sqlite3.Row]:
        return self.list_samples(status="待核", segment=segment)

    def pending_for_device(self, device_id: str) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    "SELECT * FROM samples WHERE status='待核' AND device_id=? ORDER BY id",
                    (device_id,),
                ).fetchall()
            )

    # ---------- batches ----------

    def save_batch(self, batch: dict[str, Any], links: list[dict[str, Any]]) -> sqlite3.Row:
        with self.tx() as conn:
            if batch.get("id"):
                conn.execute(
                    """
                    UPDATE batches SET name=:name, segment=:segment,
                        window_start_raw=:window_start_raw, window_end_raw=:window_end_raw,
                        window_timezone=:window_timezone, caliber=:caliber, status=:status,
                        submitted_by=:submitted_by, claimed_count=:claimed_count,
                        receipt_json=:receipt_json, updated_at=:updated_at,
                        confirmed_at=:confirmed_at WHERE id=:id
                    """,
                    batch,
                )
                batch_id = batch["id"]
                conn.execute("DELETE FROM batch_samples WHERE batch_id=?", (batch_id,))
            else:
                cur = conn.execute(
                    """
                    INSERT INTO batches(reference, name, segment, window_start_raw, window_end_raw,
                                        window_timezone, caliber, status, submitted_by,
                                        claimed_count, receipt_json, created_at, updated_at,
                                        confirmed_at)
                    VALUES (:reference, :name, :segment, :window_start_raw, :window_end_raw,
                            :window_timezone, :caliber, :status, :submitted_by,
                            :claimed_count, :receipt_json, :created_at, :updated_at,
                            :confirmed_at)
                    """,
                    batch,
                )
                batch_id = cur.lastrowid
            for link in links:
                conn.execute(
                    "INSERT INTO batch_samples(batch_id, sample_id, inclusion, note) "
                    "VALUES (?,?,?,?)",
                    (batch_id, link["sample_id"], link["inclusion"], link.get("note")),
                )
            return conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()

    def get_batch(self, batch_id: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()

    def get_batch_by_reference(self, reference: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM batches WHERE reference=?", (reference,)
            ).fetchone()

    def list_batches(self) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute("SELECT * FROM batches ORDER BY id DESC LIMIT 200").fetchall()
            )

    def set_batch_status(self, batch_id: int, status: str, confirmed_at: str | None) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE batches SET status=?, confirmed_at=?, updated_at=? WHERE id=?",
                (status, confirmed_at, _now(), batch_id),
            )

    def batch_sample_links(self, batch_id: int) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(
                conn.execute(
                    "SELECT * FROM batch_samples WHERE batch_id=? ORDER BY id", (batch_id,)
                ).fetchall()
            )

    # ---------- kv / runs ----------

    def kv_get(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
            return row["v"] if row else default

    def kv_set(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (key, value),
            )

    def add_run(self, kind: str, status: str, report_json: str, started_at: str,
                finished_at: str | None = None) -> int:
        with self.tx() as conn:
            cur = conn.execute(
                "INSERT INTO migration_runs(kind,status,report_json,started_at,finished_at) "
                "VALUES (?,?,?,?,?)",
                (kind, status, report_json, started_at, finished_at),
            )
            return int(cur.lastrowid)

    def latest_run(self, kind: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM migration_runs WHERE kind=? ORDER BY id DESC LIMIT 1",
                (kind,),
            ).fetchone()

    def counts(self) -> dict[str, int]:
        with self.connect() as conn:
            def scalar(sql: str) -> int:
                return int(conn.execute(sql).fetchone()[0])

            return {
                "devices": scalar("SELECT COUNT(*) FROM devices"),
                "messages": scalar("SELECT COUNT(*) FROM messages"),
                "samples_valid": scalar(
                    "SELECT COUNT(*) FROM samples WHERE status='有效'"
                ),
                "samples_pending": scalar(
                    "SELECT COUNT(*) FROM samples WHERE status='待核'"
                ),
                "samples_merged": scalar(
                    "SELECT COUNT(*) FROM samples WHERE status='已合并'"
                ),
                "batches": scalar("SELECT COUNT(*) FROM batches"),
            }


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()
