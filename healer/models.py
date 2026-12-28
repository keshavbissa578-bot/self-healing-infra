"""Domain models and enums for the self-healing infrastructure."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


class ServiceState(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNHEALTHY = "UNHEALTHY"
    RECOVERING = "RECOVERING"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"
    RESOLVED = "RESOLVED"


class IncidentStatus(str, Enum):
    OPEN = "OPEN"
    RECOVERING = "RECOVERING"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"


@dataclass
class ContainerStatusInfo:
    name: str
    exists: bool
    status: str  # running, exited, restarting, paused, dead, missing
    running: bool
    exit_code: Optional[int] = None
    oom_killed: bool = False
    restart_count: int = 0
    started_at: Optional[str] = None
    error: Optional[str] = None
    memory_percent: Optional[float] = None
    cpu_percent: Optional[float] = None


@dataclass
class ProbeResult:
    ok: bool
    probe_type: str
    latency_ms: float
    status_code: Optional[int] = None
    message: str = ""
    checked_at: str = field(default_factory=utc_now_iso)


@dataclass
class DiagnosisResult:
    failure_type: str
    summary: str
    hint: str
    severity: AlertSeverity = AlertSeverity.WARNING
    matched_signature: Optional[str] = None


@dataclass
class AlertEvent:
    service_name: str
    severity: AlertSeverity
    event_type: str  # state_change, flapping, circuit_open, resource_warning, recovery_success, recovery_failed
    title: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_iso)


@dataclass
class ServiceSnapshot:
    name: str
    container_name: str
    description: str
    criticality: str
    probe_type: str
    state: ServiceState
    container_status: str
    running: bool
    exit_code: Optional[int]
    oom_killed: bool
    consecutive_failures: int
    failure_retries_threshold: int
    recovery_attempts: int
    max_restart_attempts: int
    flapping_count: int
    is_flapping: bool
    last_check_at: Optional[str]
    last_latency_ms: Optional[float]
    last_message: str
    last_diagnosis: Optional[str]
    next_retry_at: Optional[float]
    circuit_opened_at: Optional[float]
    active_incident_id: Optional[int]
    memory_percent: Optional[float]
    cpu_percent: Optional[float]
    uptime_percent: float
    total_restarts_by_healer: int
    last_recovery_action: Optional[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "container_name": self.container_name,
            "description": self.description,
            "criticality": self.criticality,
            "probe_type": self.probe_type,
            "state": self.state.value,
            "container_status": self.container_status,
            "running": self.running,
            "exit_code": self.exit_code,
            "oom_killed": self.oom_killed,
            "consecutive_failures": self.consecutive_failures,
            "failure_retries_threshold": self.failure_retries_threshold,
            "recovery_attempts": self.recovery_attempts,
            "max_restart_attempts": self.max_restart_attempts,
            "flapping_count": self.flapping_count,
            "is_flapping": self.is_flapping,
            "last_check_at": self.last_check_at,
            "last_latency_ms": round(self.last_latency_ms, 2) if self.last_latency_ms is not None else None,
            "last_message": self.last_message,
            "last_diagnosis": self.last_diagnosis,
            "next_retry_at": self.next_retry_at,
            "circuit_opened_at": self.circuit_opened_at,
            "active_incident_id": self.active_incident_id,
            "memory_percent": round(self.memory_percent, 1) if self.memory_percent is not None else None,
            "cpu_percent": round(self.cpu_percent, 1) if self.cpu_percent is not None else None,
            "uptime_percent": round(self.uptime_percent, 2),
            "total_restarts_by_healer": self.total_restarts_by_healer,
            "last_recovery_action": self.last_recovery_action,
        }
