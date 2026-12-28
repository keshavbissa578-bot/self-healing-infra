"""SQLite persistence layer for incidents, health checks, alerts, and recovery actions."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from healer.models import AlertEvent, IncidentStatus, ProbeResult, utc_now_iso


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


class IncidentDatabase:
    """Thread-safe SQLite repository storing complete operational history."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS health_checks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service_name TEXT NOT NULL,
                    probe_type TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    status_code INTEGER,
                    latency_ms REAL,
                    container_status TEXT,
                    cpu_percent REAL,
                    memory_percent REAL,
                    message TEXT,
                    checked_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_health_service_time
                    ON health_checks(service_name, checked_at);

                CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service_name TEXT NOT NULL,
                    container_name TEXT NOT NULL,
                    failure_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL,
                    exit_code INTEGER,
                    oom_killed INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL,
                    diagnosis_hint TEXT,
                    log_snippet TEXT,
                    recovery_action TEXT,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    is_flapping INTEGER NOT NULL DEFAULT 0,
                    detected_at TEXT NOT NULL,
                    resolved_at TEXT,
                    downtime_seconds REAL
                );

                CREATE INDEX IF NOT EXISTS idx_incidents_service_status
                    ON incidents(service_name, status);

                CREATE TABLE IF NOT EXISTS recovery_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_id INTEGER,
                    service_name TEXT NOT NULL,
                    action TEXT NOT NULL,
                    attempt_number INTEGER NOT NULL,
                    backoff_seconds REAL NOT NULL,
                    success INTEGER NOT NULL,
                    detail TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (incident_id) REFERENCES incidents(id)
                );

                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service_name TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT,
                    channels_sent TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )

    def record_health_check(
        self,
        service_name: str,
        probe: ProbeResult,
        container_status: str,
        cpu_percent: Optional[float] = None,
        memory_percent: Optional[float] = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO health_checks (
                    service_name, probe_type, ok, status_code, latency_ms,
                    container_status, cpu_percent, memory_percent, message, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    service_name,
                    probe.probe_type,
                    1 if probe.ok else 0,
                    probe.status_code,
                    round(probe.latency_ms, 2),
                    container_status,
                    round(cpu_percent, 2) if cpu_percent is not None else None,
                    round(memory_percent, 2) if memory_percent is not None else None,
                    probe.message,
                    probe.checked_at,
                ),
            )

    def create_incident(
        self,
        service_name: str,
        container_name: str,
        failure_type: str,
        severity: str,
        summary: str,
        diagnosis_hint: str,
        exit_code: Optional[int] = None,
        oom_killed: bool = False,
        log_snippet: str = "",
        is_flapping: bool = False,
    ) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO incidents (
                    service_name, container_name, failure_type, severity, status,
                    exit_code, oom_killed, summary, diagnosis_hint, log_snippet,
                    is_flapping, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    service_name,
                    container_name,
                    failure_type,
                    severity,
                    IncidentStatus.OPEN.value,
                    exit_code,
                    1 if oom_killed else 0,
                    summary,
                    diagnosis_hint,
                    log_snippet[:4000],
                    1 if is_flapping else 0,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def update_incident(
        self,
        incident_id: int,
        status: Optional[str] = None,
        recovery_action: Optional[str] = None,
        attempt_count: Optional[int] = None,
        is_flapping: Optional[bool] = None,
        log_snippet: Optional[str] = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if recovery_action is not None:
            fields.append("recovery_action = ?")
            values.append(recovery_action)
        if attempt_count is not None:
            fields.append("attempt_count = ?")
            values.append(attempt_count)
        if is_flapping is not None:
            fields.append("is_flapping = ?")
            values.append(1 if is_flapping else 0)
        if log_snippet is not None:
            fields.append("log_snippet = ?")
            values.append(log_snippet[:4000])
        if not fields:
            return
        values.append(incident_id)
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE incidents SET {', '.join(fields)} WHERE id = ?", values)

    def resolve_incident(self, incident_id: int, recovery_action: str = "auto_restart_verified") -> Optional[float]:
        resolved_at = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT detected_at FROM incidents WHERE id = ?", (incident_id,)).fetchone()
            downtime = None
            if row:
                start_dt = _parse_iso(row["detected_at"])
                end_dt = _parse_iso(resolved_at)
                if start_dt and end_dt:
                    downtime = max(0.0, (end_dt - start_dt).total_seconds())
            conn.execute(
                """
                UPDATE incidents
                SET status = ?, recovery_action = ?, resolved_at = ?, downtime_seconds = ?
                WHERE id = ?
                """,
                (IncidentStatus.RESOLVED.value, recovery_action, resolved_at, downtime, incident_id),
            )
            return downtime

    def record_recovery_action(
        self,
        incident_id: Optional[int],
        service_name: str,
        action: str,
        attempt_number: int,
        backoff_seconds: float,
        success: bool,
        detail: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO recovery_actions (
                    incident_id, service_name, action, attempt_number,
                    backoff_seconds, success, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    incident_id,
                    service_name,
                    action,
                    attempt_number,
                    round(backoff_seconds, 2),
                    1 if success else 0,
                    detail,
                    utc_now_iso(),
                ),
            )

    def record_alert(self, event: AlertEvent, channels_sent: list[str]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO alerts (
                    service_name, severity, event_type, title, message,
                    details_json, channels_sent, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.service_name,
                    event.severity.value,
                    event.event_type,
                    event.title,
                    event.message,
                    json.dumps(event.details),
                    ",".join(channels_sent),
                    event.created_at,
                ),
            )

    def get_incidents(self, limit: int = 50, service_name: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if service_name:
                rows = conn.execute(
                    "SELECT * FROM incidents WHERE service_name = ? ORDER BY id DESC LIMIT ?",
                    (service_name, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM incidents ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            items = []
            for r in rows:
                d = dict(r)
                try:
                    d["details"] = json.loads(d.pop("details_json") or "{}")
                except json.JSONDecodeError:
                    d["details"] = {}
                items.append(d)
            return items

    def get_recovery_actions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM recovery_actions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def get_recent_checks(self, service_name: str, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ok, latency_ms, status_code, cpu_percent, memory_percent, checked_at
                FROM health_checks
                WHERE service_name = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (service_name, limit),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def get_service_uptime_percent(self, service_name: str) -> float:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS total, SUM(ok) AS passed FROM health_checks WHERE service_name = ?",
                (service_name,),
            ).fetchone()
            total = int(row["total"] or 0)
            if total == 0:
                return 100.0
            passed = int(row["passed"] or 0)
            return (passed / total) * 100.0

    def get_all_incidents(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM incidents ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def get_all_health_stats(self) -> dict[str, dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    service_name,
                    COUNT(*) AS total_checks,
                    SUM(ok) AS ok_checks,
                    AVG(latency_ms) AS avg_latency_ms
                FROM health_checks
                GROUP BY service_name
                """
            ).fetchall()
            out: dict[str, dict[str, Any]] = {}
            for r in rows:
                total = int(r["total_checks"] or 0)
                ok = int(r["ok_checks"] or 0)
                out[r["service_name"]] = {
                    "total_checks": total,
                    "ok_checks": ok,
                    "uptime_percent": round((ok / total) * 100.0, 2) if total else 100.0,
                    "avg_latency_ms": round(float(r["avg_latency_ms"] or 0.0), 2),
                }
            return out
