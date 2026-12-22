"""SQLite storage for permanent whole-house sensor history & device metadata."""

from __future__ import annotations

import csv
import io
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


class HomeDB:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=15000;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    custom_name TEXT,
                    floor TEXT DEFAULT '未分组',
                    room TEXT DEFAULT '',
                    model TEXT DEFAULT '',
                    device_type TEXT DEFAULT 'other',
                    has_ble_gateway INTEGER DEFAULT 0,
                    sort_order INTEGER DEFAULT 100,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    value REAL NOT NULL,
                    recorded_at TEXT NOT NULL,
                    ts INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_readings_entity_ts
                    ON readings(entity_id, ts);
                CREATE INDEX IF NOT EXISTS idx_readings_metric_ts
                    ON readings(metric, ts);
                CREATE INDEX IF NOT EXISTS idx_readings_device_ts
                    ON readings(device_id, ts);
                CREATE INDEX IF NOT EXISTS idx_readings_ts
                    ON readings(ts);

                CREATE TABLE IF NOT EXISTS switch_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_id TEXT NOT NULL,
                    device_name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    source TEXT DEFAULT 'app',
                    recorded_at TEXT NOT NULL,
                    ts INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS heater_timers (
                    device_id TEXT PRIMARY KEY,
                    off_at_ts INTEGER NOT NULL,
                    duration_minutes INTEGER NOT NULL,
                    source TEXT NOT NULL DEFAULT 'manual',
                    created_at TEXT NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT
                );

                CREATE TABLE IF NOT EXISTS heater_prefs (
                    device_id TEXT PRIMARY KEY,
                    default_off_minutes INTEGER NOT NULL DEFAULT 120,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS switch_timers (
                    entity_id TEXT PRIMARY KEY,
                    off_at_ts INTEGER NOT NULL,
                    duration_minutes INTEGER NOT NULL,
                    source TEXT NOT NULL DEFAULT 'manual',
                    created_at TEXT NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT
                );

                CREATE TABLE IF NOT EXISTS switch_prefs (
                    entity_id TEXT PRIMARY KEY,
                    default_off_minutes INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lan_client_aliases (
                    mac TEXT PRIMARY KEY,
                    alias TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def upsert_device(
        self,
        device_id: str,
        name: str,
        room: str = "",
        model: str = "",
        device_type: str = "other",
        has_ble_gateway: bool = False,
        inferred_floor: str = "未分组",
    ) -> None:
        now = now_iso()
        with self._conn() as conn:
            existing = conn.execute(
                "SELECT floor, custom_name FROM devices WHERE device_id = ?",
                (device_id,),
            ).fetchone()
            if existing:
                floor = existing["floor"]
                if (not floor or floor == "未分组") and inferred_floor != "未分组":
                    floor = inferred_floor
                conn.execute(
                    """
                    UPDATE devices
                    SET name = ?, room = ?, model = ?, device_type = ?,
                        has_ble_gateway = ?, floor = ?, updated_at = ?
                    WHERE device_id = ?
                    """,
                    (
                        name,
                        room,
                        model,
                        device_type,
                        1 if has_ble_gateway else 0,
                        floor,
                        now,
                        device_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO devices (
                        device_id, name, custom_name, floor, room, model,
                        device_type, has_ble_gateway, updated_at
                    ) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        device_id,
                        name,
                        inferred_floor,
                        room,
                        model,
                        device_type,
                        1 if has_ble_gateway else 0,
                        now,
                    ),
                )

    def update_device_meta(
        self,
        device_id: str,
        custom_name: str | None = None,
        floor: str | None = None,
        sort_order: int | None = None,
    ) -> None:
        fields = []
        values: list[Any] = []
        if custom_name is not None:
            fields.append("custom_name = ?")
            values.append(custom_name.strip() or None)
        if floor is not None:
            fields.append("floor = ?")
            values.append(floor)
        if sort_order is not None:
            fields.append("sort_order = ?")
            values.append(sort_order)
        if not fields:
            return
        fields.append("updated_at = ?")
        values.append(now_iso())
        values.append(device_id)
        with self._conn() as conn:
            conn.execute(
                f"UPDATE devices SET {', '.join(fields)} WHERE device_id = ?",
                values,
            )

    def get_all_devices(self) -> dict[str, dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM devices ORDER BY sort_order ASC, name ASC"
            ).fetchall()
        return {row["device_id"]: dict(row) for row in rows}

    def record_reading(
        self,
        entity_id: str,
        device_id: str,
        metric: str,
        value: float,
        min_interval_sec: int = 300,
        recorded_ts: int | None = None,
    ) -> bool:
        """Insert a reading if newer and value changed or >= min_interval_sec passed."""
        now_dt = datetime.now(TZ)
        if recorded_ts is not None:
            ts = int(recorded_ts)
            iso = datetime.fromtimestamp(ts, TZ).isoformat(timespec="seconds")
        else:
            ts = int(now_dt.timestamp())
            iso = now_dt.isoformat(timespec="seconds")
        with self._conn() as conn:
            last = conn.execute(
                """
                SELECT value, ts FROM readings
                WHERE entity_id = ?
                ORDER BY ts DESC LIMIT 1
                """,
                (entity_id,),
            ).fetchone()
            if last is not None:
                last_ts = int(last["ts"])
                same_val = abs(float(last["value"]) - float(value)) < 0.05
                # Never insert strictly older timestamps; allow a real value change if ts == last_ts
                if ts < last_ts:
                    return False
                if ts == last_ts and same_val:
                    return False
                too_soon = (ts - last_ts) < min_interval_sec
                if same_val and too_soon:
                    return False
            conn.execute(
                """
                INSERT INTO readings (entity_id, device_id, metric, value, recorded_at, ts)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (entity_id, device_id, metric, float(value), iso, ts),
            )
        return True

    def log_switch_event(
        self, entity_id: str, device_name: str, state: str, source: str = "app"
    ) -> None:
        now_dt = datetime.now(TZ)
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO switch_logs (entity_id, device_name, state, source, recorded_at, ts)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    entity_id,
                    device_name,
                    state,
                    source,
                    now_dt.isoformat(timespec="seconds"),
                    int(now_dt.timestamp()),
                ),
            )

    def import_ble_hourly_history(
        self,
        device_id: str,
        temp_entity_id: str,
        hum_entity_id: str,
        records: list[dict[str, Any]],
        hour_offset_sec: int = 0,
    ) -> dict[str, Any]:
        """Bulk-import onboard hourly min/max records idempotently without duplicating existing hours."""
        if not records:
            return {"inserted_rows": 0, "imported_hours": 0, "skipped_hours": 0, "invalid_records": 0}

        now_ts = int(datetime.now(TZ).timestamp())
        min_valid_ts = 1577836800  # 2020-01-01
        max_valid_ts = now_ts + 86400

        cleaned: list[dict[str, Any]] = []
        for r in records:
            adj_ts = int(r["ts"]) + int(hour_offset_sec)
            hour_ts = (adj_ts // 3600) * 3600
            min_t = float(r["min_t"])
            max_t = float(r["max_t"])
            min_h = float(r["min_h"])
            max_h = float(r["max_h"])
            if not (min_valid_ts <= hour_ts <= max_valid_ts):
                continue
            if not (-40.0 <= min_t <= 80.0 and -40.0 <= max_t <= 80.0):
                continue
            if not (0.0 <= min_h <= 100.0 and 0.0 <= max_h <= 100.0):
                continue
            if min_t > max_t:
                min_t, max_t = max_t, min_t
            if min_h > max_h:
                min_h, max_h = max_h, min_h
            cleaned.append(
                {
                    "hour_ts": hour_ts,
                    "min_t": round(min_t, 2),
                    "max_t": round(max_t, 2),
                    "min_h": round(min_h, 1),
                    "max_h": round(max_h, 1),
                }
            )

        if not cleaned:
            return {"inserted_rows": 0, "imported_hours": 0, "skipped_hours": 0, "invalid_records": len(records)}

        # Deduplicate input by hour_ts keeping latest entry
        by_hour = {c["hour_ts"]: c for c in cleaned}
        ordered = [by_hour[k] for k in sorted(by_hour.keys())]
        first_ts = ordered[0]["hour_ts"]
        last_ts = ordered[-1]["hour_ts"] + 3599

        with self._conn() as conn:
            existing_temp_hours = {
                (int(row["ts"]) // 3600) * 3600
                for row in conn.execute(
                    "SELECT ts FROM readings WHERE entity_id = ? AND ts >= ? AND ts <= ?",
                    (temp_entity_id, first_ts, last_ts),
                ).fetchall()
            }
            existing_hum_hours = {
                (int(row["ts"]) // 3600) * 3600
                for row in conn.execute(
                    "SELECT ts FROM readings WHERE entity_id = ? AND ts >= ? AND ts <= ?",
                    (hum_entity_id, first_ts, last_ts),
                ).fetchall()
            }

            to_insert: list[tuple[str, str, str, float, str, int]] = []
            imported_hours = 0
            skipped_hours = 0
            n = len(ordered)

            for i, item in enumerate(ordered):
                h_ts = item["hour_ts"]
                prev_item = ordered[i - 1] if i > 0 else item
                next_item = ordered[i + 1] if i + 1 < n else item

                ts_early = h_ts + 600   # :10
                ts_late = h_ts + 2400   # :40
                # Don't insert future timestamps beyond current moment
                if ts_early > now_ts:
                    continue
                if ts_late > now_ts:
                    ts_late = now_ts

                iso_early = datetime.fromtimestamp(ts_early, TZ).isoformat(timespec="seconds")
                iso_late = datetime.fromtimestamp(ts_late, TZ).isoformat(timespec="seconds")

                hour_added = False
                if temp_entity_id and h_ts not in existing_temp_hours:
                    prev_t = (prev_item["min_t"] + prev_item["max_t"]) / 2.0
                    next_t = (next_item["min_t"] + next_item["max_t"]) / 2.0
                    t1, t2 = (
                        (item["min_t"], item["max_t"])
                        if next_t >= prev_t
                        else (item["max_t"], item["min_t"])
                    )
                    to_insert.append((temp_entity_id, device_id, "temperature", t1, iso_early, ts_early))
                    if ts_late > ts_early:
                        to_insert.append((temp_entity_id, device_id, "temperature", t2, iso_late, ts_late))
                    hour_added = True

                if hum_entity_id and h_ts not in existing_hum_hours:
                    prev_h = (prev_item["min_h"] + prev_item["max_h"]) / 2.0
                    next_h = (next_item["min_h"] + next_item["max_h"]) / 2.0
                    h1, h2 = (
                        (item["min_h"], item["max_h"])
                        if next_h >= prev_h
                        else (item["max_h"], item["min_h"])
                    )
                    to_insert.append((hum_entity_id, device_id, "humidity", h1, iso_early, ts_early))
                    if ts_late > ts_early:
                        to_insert.append((hum_entity_id, device_id, "humidity", h2, iso_late, ts_late))
                    hour_added = True

                if hour_added:
                    imported_hours += 1
                else:
                    skipped_hours += 1

            if to_insert:
                conn.executemany(
                    """
                    INSERT INTO readings (entity_id, device_id, metric, value, recorded_at, ts)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    to_insert,
                )

        return {
            "inserted_rows": len(to_insert),
            "imported_hours": imported_hours,
            "skipped_hours": skipped_hours,
            "invalid_records": len(records) - len(cleaned),
            "earliest_at": datetime.fromtimestamp(ordered[0]["hour_ts"], TZ).isoformat(timespec="seconds"),
            "latest_at": datetime.fromtimestamp(ordered[-1]["hour_ts"], TZ).isoformat(timespec="seconds"),
        }

    def get_device_history_coverage(self) -> dict[str, dict[str, Any]]:
        """Return historical time span and exact sample counts per device_id."""
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT device_id,
                       MIN(ts) AS min_ts,
                       MAX(ts) AS max_ts,
                       MIN(recorded_at) AS first_at,
                       MAX(recorded_at) AS last_at,
                       SUM(CASE WHEN metric = 'temperature' THEN 1 ELSE 0 END) AS temp_rows,
                       SUM(CASE WHEN metric = 'humidity' THEN 1 ELSE 0 END) AS hum_rows,
                       COUNT(*) AS climate_rows,
                       COUNT(DISTINCT substr(recorded_at, 1, 10)) AS distinct_days
                FROM readings
                WHERE metric IN ('temperature', 'humidity')
                GROUP BY device_id
                """
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            span_hours = round((int(r["max_ts"]) - int(r["min_ts"])) / 3600.0, 1) if r["max_ts"] and r["min_ts"] else 0.0
            out[r["device_id"]] = {
                "device_id": r["device_id"],
                "first_at": r["first_at"],
                "last_at": r["last_at"],
                "total_temp_rows": int(r["temp_rows"] or 0),
                "total_hum_rows": int(r["hum_rows"] or 0),
                "total_climate_rows": int(r["climate_rows"] or 0),
                "distinct_days": int(r["distinct_days"] or 0),
                "span_hours": span_hours,
            }
        return out

    def get_readings_range(
        self,
        metric: str,
        start_ts: int,
        end_ts: int,
        device_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        effective_start = start_ts
        if effective_start <= 0:
            with self._conn() as conn:
                r = conn.execute("SELECT MIN(ts) AS m FROM readings WHERE metric = ?", (metric,)).fetchone()
                effective_start = int(r["m"]) if (r and r["m"] is not None) else 0
        span = max(1, end_ts - effective_start)
        # Smart downsampling bucket for smooth multi-month ECharts rendering
        if span <= 8 * 86400:
            bucket_sec = 0
        elif span <= 40 * 86400:
            bucket_sec = 3600
        else:
            bucket_sec = 7200

        if bucket_sec == 0:
            query = """
                SELECT r.entity_id, r.device_id, r.metric, r.value, r.recorded_at, r.ts,
                       COALESCE(d.custom_name, d.name, r.device_id) AS display_name,
                       COALESCE(d.floor, '未分组') AS floor
                FROM readings r
                LEFT JOIN devices d ON r.device_id = d.device_id
                WHERE r.metric = ? AND r.ts >= ? AND r.ts <= ?
            """
            params: list[Any] = [metric, start_ts, end_ts]
            if device_ids:
                placeholders = ",".join("?" for _ in device_ids)
                query += f" AND r.device_id IN ({placeholders})"
                params.extend(device_ids)
            query += " ORDER BY r.ts ASC"
            with self._conn() as conn:
                rows = conn.execute(query, params).fetchall()
            return [dict(row) for row in rows]

        query = f"""
            SELECT r.device_id,
                   r.metric,
                   ROUND(AVG(r.value), 2) AS value,
                   MIN(r.recorded_at) AS recorded_at,
                   (r.ts / {bucket_sec}) * {bucket_sec} AS ts,
                   COALESCE(d.custom_name, d.name, r.device_id) AS display_name,
                   COALESCE(d.floor, '未分组') AS floor
            FROM readings r
            LEFT JOIN devices d ON r.device_id = d.device_id
            WHERE r.metric = ? AND r.ts >= ? AND r.ts <= ?
        """
        params = [metric, start_ts, end_ts]
        if device_ids:
            placeholders = ",".join("?" for _ in device_ids)
            query += f" AND r.device_id IN ({placeholders})"
            params.extend(device_ids)
        query += f" GROUP BY r.device_id, (r.ts / {bucket_sec}) ORDER BY ts ASC"
        with self._conn() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def get_day_comparison(
        self, metric: str, date_str: str | None = None
    ) -> dict[str, Any]:
        """Return target date vs previous day readings aligned by hour/minute."""
        if date_str:
            target_day = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=TZ)
        else:
            now_dt = datetime.now(TZ)
            target_day = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)

        day_start = int(target_day.timestamp())
        day_end = int((target_day + timedelta(days=1)).timestamp()) - 1
        prev_day = target_day - timedelta(days=1)
        prev_start = int(prev_day.timestamp())
        prev_end = day_start - 1

        today_rows = self.get_readings_range(metric, day_start, day_end)
        prev_rows = self.get_readings_range(metric, prev_start, prev_end)

        return {
            "metric": metric,
            "date": target_day.strftime("%Y-%m-%d"),
            "prev_date": prev_day.strftime("%Y-%m-%d"),
            "today": today_rows,
            "yesterday": prev_rows,
        }

    def get_daily_summary(self, metric: str, days: int = 30) -> list[dict[str, Any]]:
        if days <= 0:
            start_ts = 0
        else:
            start_dt = (
                datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
                - timedelta(days=days - 1)
            )
            start_ts = int(start_dt.timestamp())
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT substr(r.recorded_at, 1, 10) AS day,
                       r.device_id,
                       COALESCE(d.custom_name, d.name, r.device_id) AS display_name,
                       COALESCE(d.floor, '未分组') AS floor,
                       ROUND(MIN(r.value), 1) AS min_val,
                       ROUND(MAX(r.value), 1) AS max_val,
                       ROUND(AVG(r.value), 1) AS avg_val,
                       COUNT(*) AS samples
                FROM readings r
                LEFT JOIN devices d ON r.device_id = d.device_id
                WHERE r.metric = ? AND r.ts >= ?
                GROUP BY day, r.device_id
                ORDER BY day DESC, floor ASC, display_name ASC
                """,
                (metric, start_ts),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_db_stats(self) -> dict[str, Any]:
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) AS c FROM readings").fetchone()["c"]
            first_row = conn.execute(
                "SELECT recorded_at FROM readings ORDER BY ts ASC LIMIT 1"
            ).fetchone()
            last_row = conn.execute(
                "SELECT recorded_at FROM readings ORDER BY ts DESC LIMIT 1"
            ).fetchone()
        return {
            "total_readings": total,
            "first_recorded_at": first_row["recorded_at"] if first_row else None,
            "last_recorded_at": last_row["recorded_at"] if last_row else None,
        }

    def export_csv(self, days: int = 30) -> str:
        start_ts = int((datetime.now(TZ) - timedelta(days=days)).timestamp())
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT r.recorded_at,
                       COALESCE(d.floor, '未分组') AS floor,
                       COALESCE(d.custom_name, d.name, r.device_id) AS device_name,
                       r.metric,
                       r.value,
                       r.entity_id
                FROM readings r
                LEFT JOIN devices d ON r.device_id = d.device_id
                WHERE r.ts >= ?
                ORDER BY r.ts DESC
                """,
                (start_ts,),
            ).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["时间", "楼层", "设备名称", "指标", "数值", "实体ID"])
        for row in rows:
            writer.writerow(
                [
                    row["recorded_at"],
                    row["floor"],
                    row["device_name"],
                    row["metric"],
                    row["value"],
                    row["entity_id"],
                ]
            )
        return buf.getvalue()

    # ───────────── heater auto-off timers & defaults ─────────────

    def get_heater_default_off_minutes(self, device_id: str | None = None) -> int:
        """Return auto-off minutes on power-on (0 = disabled, default 120 = 2h)."""
        with self._conn() as conn:
            if device_id:
                row = conn.execute(
                    "SELECT default_off_minutes FROM heater_prefs WHERE device_id = ?",
                    (device_id,),
                ).fetchone()
                if row is not None:
                    return int(row["default_off_minutes"])
            row = conn.execute(
                "SELECT default_off_minutes FROM heater_prefs WHERE device_id = '__default__'"
            ).fetchone()
            if row is not None:
                return int(row["default_off_minutes"])
        return 120

    def set_heater_default_off_minutes(self, minutes: int, device_id: str = "__default__") -> int:
        if type(minutes) is not int or not (0 <= minutes <= 1440):
            raise ValueError("默认定时须为 0 至 1440 分钟的整数")
        now = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO heater_prefs (device_id, default_off_minutes, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    default_off_minutes = excluded.default_off_minutes,
                    updated_at = excluded.updated_at
                """,
                (device_id, minutes, now),
            )
        return minutes

    def set_heater_timer(
        self,
        device_id: str,
        off_at_ts: int,
        duration_minutes: int,
        source: str = "manual",
    ) -> dict[str, Any]:
        now = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO heater_timers (
                    device_id, off_at_ts, duration_minutes, source, created_at, retry_count, last_error
                ) VALUES (?, ?, ?, ?, ?, 0, NULL)
                ON CONFLICT(device_id) DO UPDATE SET
                    off_at_ts = excluded.off_at_ts,
                    duration_minutes = excluded.duration_minutes,
                    source = excluded.source,
                    created_at = excluded.created_at,
                    retry_count = 0,
                    last_error = NULL
                """,
                (device_id, int(off_at_ts), int(duration_minutes), source, now),
            )
        return {
            "device_id": device_id,
            "off_at_ts": int(off_at_ts),
            "duration_minutes": int(duration_minutes),
            "source": source,
            "created_at": now,
            "retry_count": 0,
            "last_error": None,
        }

    def clear_heater_timer(self, device_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM heater_timers WHERE device_id = ?", (device_id,))

    def get_heater_timer(self, device_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM heater_timers WHERE device_id = ?",
                (device_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_all_heater_timers(self) -> dict[str, dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM heater_timers").fetchall()
        return {r["device_id"]: dict(r) for r in rows}

    def record_heater_timer_error(self, device_id: str, error: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE heater_timers
                SET retry_count = retry_count + 1, last_error = ?
                WHERE device_id = ?
                """,
                (str(error)[:240], device_id),
            )

    # ───────────── switch auto-off timers & defaults ─────────────

    def get_switch_default_off_minutes(self, entity_id: str | None = None) -> int:
        """Return auto-off minutes on switch turn-on (0 = disabled by default)."""
        with self._conn() as conn:
            if entity_id:
                row = conn.execute(
                    "SELECT default_off_minutes FROM switch_prefs WHERE entity_id = ?",
                    (entity_id,),
                ).fetchone()
                if row is not None:
                    return int(row["default_off_minutes"])
            row = conn.execute(
                "SELECT default_off_minutes FROM switch_prefs WHERE entity_id = '__default__'"
            ).fetchone()
            if row is not None:
                return int(row["default_off_minutes"])
        return 0

    def set_switch_default_off_minutes(self, minutes: int, entity_id: str = "__default__") -> int:
        if type(minutes) is not int or not (0 <= minutes <= 1440):
            raise ValueError("默认定时须为 0 至 1440 分钟的整数")
        now = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO switch_prefs (entity_id, default_off_minutes, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(entity_id) DO UPDATE SET
                    default_off_minutes = excluded.default_off_minutes,
                    updated_at = excluded.updated_at
                """,
                (entity_id, minutes, now),
            )
        return minutes

    def set_switch_timer(
        self,
        entity_id: str,
        off_at_ts: int,
        duration_minutes: int,
        source: str = "manual",
    ) -> dict[str, Any]:
        now = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO switch_timers (
                    entity_id, off_at_ts, duration_minutes, source, created_at, retry_count, last_error
                ) VALUES (?, ?, ?, ?, ?, 0, NULL)
                ON CONFLICT(entity_id) DO UPDATE SET
                    off_at_ts = excluded.off_at_ts,
                    duration_minutes = excluded.duration_minutes,
                    source = excluded.source,
                    created_at = excluded.created_at,
                    retry_count = 0,
                    last_error = NULL
                """,
                (entity_id, int(off_at_ts), int(duration_minutes), source, now),
            )
        return {
            "entity_id": entity_id,
            "off_at_ts": int(off_at_ts),
            "duration_minutes": int(duration_minutes),
            "source": source,
            "created_at": now,
            "retry_count": 0,
            "last_error": None,
        }

    def clear_switch_timer(self, entity_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM switch_timers WHERE entity_id = ?", (entity_id,))

    def get_switch_timer(self, entity_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM switch_timers WHERE entity_id = ?",
                (entity_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_all_switch_timers(self) -> dict[str, dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM switch_timers").fetchall()
        return {r["entity_id"]: dict(r) for r in rows}

    def record_switch_timer_error(self, entity_id: str, error: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE switch_timers
                SET retry_count = retry_count + 1, last_error = ?
                WHERE entity_id = ?
                """,
                (str(error)[:240], entity_id),
            )

    def get_lan_aliases(self) -> dict[str, str]:
        with self._conn() as conn:
            rows = conn.execute("SELECT mac, alias FROM lan_client_aliases").fetchall()
        return {r["mac"]: r["alias"] for r in rows}

    def set_lan_alias(self, mac: str, alias: str | None) -> str | None:
        norm = mac.strip().upper()
        cleaned = (alias or "").strip()
        with self._conn() as conn:
            if not cleaned:
                conn.execute("DELETE FROM lan_client_aliases WHERE mac = ?", (norm,))
                return None
            conn.execute(
                """
                INSERT INTO lan_client_aliases (mac, alias, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(mac) DO UPDATE SET
                    alias = excluded.alias,
                    updated_at = excluded.updated_at
                """,
                (norm, cleaned, now_iso()),
            )
        return cleaned
