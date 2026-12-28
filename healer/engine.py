"""Core self-healing engine: state machine, flapping detection, backoff, circuit breaker."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Optional

from healer.alerting import AlertManager
from healer.backends.base import ContainerBackend
from healer.config import AppConfig, ServiceConfig
from healer.database import IncidentDatabase
from healer.diagnostics import diagnose_failure
from healer.models import (
    AlertEvent,
    AlertSeverity,
    ContainerStatusInfo,
    IncidentStatus,
    ProbeResult,
    ServiceSnapshot,
    ServiceState,
    utc_now_iso,
)
from healer.probes import execute_probe

logger = logging.getLogger("healer.engine")


@dataclass
class ServiceRuntime:
    config: ServiceConfig
    state: ServiceState = ServiceState.HEALTHY
    container_status: str = "unknown"
    running: bool = True
    exit_code: Optional[int] = None
    oom_killed: bool = False
    consecutive_failures: int = 0
    recovery_attempts: int = 0
    total_restarts_by_healer: int = 0
    failure_timestamps: Deque[float] = field(default_factory=deque)
    is_flapping: bool = False
    last_check_at: Optional[str] = None
    last_latency_ms: Optional[float] = None
    last_message: str = "Waiting for first health check"
    last_diagnosis: Optional[str] = None
    last_recovery_action: Optional[str] = None
    next_check_at: float = 0.0
    next_retry_at: Optional[float] = None
    grace_until: float = 0.0
    circuit_opened_at: Optional[float] = None
    active_incident_id: Optional[int] = None
    memory_percent: Optional[float] = None
    cpu_percent: Optional[float] = None


class SelfHealingEngine:
    """Orchestrates health monitoring, failure diagnosis, recovery, and alerting."""

    def __init__(
        self,
        config: AppConfig,
        backend: ContainerBackend,
        db: IncidentDatabase,
        alerter: AlertManager,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.backend = backend
        self.db = db
        self.alerter = alerter
        self._time_fn = time_fn
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.started_at: str = utc_now_iso()
        self.runtimes: dict[str, ServiceRuntime] = {
            svc.name: ServiceRuntime(config=svc) for svc in config.services
        }

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="self-healer-loop", daemon=True)
        self._thread.start()
        logger.info("Self-healing engine started in '%s' mode (%d services)", self.config.mode, len(self.runtimes))

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
        logger.info("Self-healing engine stopped.")

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            now = self._time_fn()
            for name in list(self.runtimes.keys()):
                if self._stop_event.is_set():
                    break
                rt = self.runtimes[name]
                if now >= rt.next_check_at:
                    try:
                        self.check_service(name)
                    except Exception as exc:
                        logger.exception("Unexpected error checking service '%s': %s", name, exc)
                    rt.next_check_at = self._time_fn() + rt.config.interval_seconds
            self._stop_event.wait(0.5)

    def check_all_now(self) -> list[dict]:
        """Force an immediate health check across all configured services."""
        results = []
        for name in list(self.runtimes.keys()):
            results.append(self.check_service(name).to_dict())
        return results

    def reset_circuit_breaker(self, service_name: str) -> bool:
        """Manually reset a service's circuit breaker and retry counters."""
        with self._lock:
            rt = self.runtimes.get(service_name)
            if not rt:
                return False
            rt.state = ServiceState.HEALTHY
            rt.circuit_opened_at = None
            rt.recovery_attempts = 0
            rt.consecutive_failures = 0
            rt.next_retry_at = None
            rt.failure_timestamps.clear()
            rt.is_flapping = False
            rt.last_message = "Circuit breaker manually reset; resuming checks."
            self.alerter.send(
                AlertEvent(
                    service_name=service_name,
                    severity=AlertSeverity.INFO,
                    event_type="circuit_reset",
                    title=f"Circuit breaker reset for {service_name}",
                    message="Manual reset performed; automatic monitoring and recovery resumed.",
                ),
                bypass_cooldown=True,
            )
            return True

    def _compute_backoff(self, attempt_number: int) -> float:
        rec = self.config.recovery
        delay = rec.base_backoff_seconds * (rec.backoff_multiplier ** max(0, attempt_number - 1))
        return min(delay, rec.max_backoff_seconds)

    def _update_flapping(self, rt: ServiceRuntime, now: float) -> bool:
        window = self.config.recovery.flapping_window_seconds
        while rt.failure_timestamps and (now - rt.failure_timestamps[0]) > window:
            rt.failure_timestamps.popleft()
        is_flapping = len(rt.failure_timestamps) >= self.config.recovery.flapping_max_failures
        rt.is_flapping = is_flapping
        return is_flapping

    def _check_resource_warnings(self, rt: ServiceRuntime, info: ContainerStatusInfo) -> None:
        if not self.config.monitor.enable_resource_checks or not info.running:
            return
        mem_warn = self.config.monitor.memory_warn_percent
        cpu_warn = self.config.monitor.cpu_warn_percent
        if info.memory_percent is not None and info.memory_percent >= mem_warn:
            self.alerter.send(
                AlertEvent(
                    service_name=rt.config.name,
                    severity=AlertSeverity.WARNING,
                    event_type="resource_memory_warning",
                    title=f"High memory usage on {rt.config.name}",
                    message=f"Memory usage is {info.memory_percent:.1f}% (threshold: {mem_warn:.0f}%). Risk of OOMKill (exit 137).",
                    details={"memory_percent": round(info.memory_percent, 1), "threshold": mem_warn},
                )
            )
        if info.cpu_percent is not None and info.cpu_percent >= cpu_warn:
            self.alerter.send(
                AlertEvent(
                    service_name=rt.config.name,
                    severity=AlertSeverity.WARNING,
                    event_type="resource_cpu_warning",
                    title=f"High CPU usage on {rt.config.name}",
                    message=f"CPU usage is {info.cpu_percent:.1f}% (threshold: {cpu_warn:.0f}%).",
                    details={"cpu_percent": round(info.cpu_percent, 1), "threshold": cpu_warn},
                )
            )

    def check_service(self, service_name: str) -> ServiceSnapshot:
        """Execute one full monitor -> detect -> decide -> heal step for a service."""
        with self._lock:
            rt = self.runtimes[service_name]
            now = self._time_fn()

            # Check if an open circuit breaker has waited long enough to auto-reset into half-open test
            if rt.state == ServiceState.CIRCUIT_OPEN:
                reset_after = self.config.recovery.circuit_breaker_reset_seconds
                if rt.circuit_opened_at is not None and (now - rt.circuit_opened_at) >= reset_after:
                    logger.info("Circuit breaker cooldown elapsed for '%s'; attempting probe.", service_name)
                    rt.state = ServiceState.RECOVERING
                    rt.recovery_attempts = 0
                    rt.circuit_opened_at = None
                    rt.next_retry_at = None
                else:
                    # Keep checking container status lightly without restarting
                    info = self.backend.get_status(
                        rt.config.container_name,
                        include_stats=self.config.monitor.enable_resource_checks,
                    )
                    rt.container_status = info.status
                    rt.running = info.running
                    rt.exit_code = info.exit_code
                    rt.oom_killed = info.oom_killed
                    rt.last_check_at = utc_now_iso()
                    return self._build_snapshot(rt)

            # Inspect container state first
            info = self.backend.get_status(
                rt.config.container_name,
                include_stats=self.config.monitor.enable_resource_checks,
            )
            rt.container_status = info.status
            rt.running = info.running
            rt.exit_code = info.exit_code
            rt.oom_killed = info.oom_killed
            rt.memory_percent = info.memory_percent
            rt.cpu_percent = info.cpu_percent

            # Run health probe if container is running; otherwise synthesize failed probe immediately
            if info.running:
                probe = execute_probe(rt.config, self.backend)
            else:
                reason = (
                    f"Container missing ({info.error})" if not info.exists
                    else f"Container crashed/stopped (status={info.status}, exit_code={info.exit_code}, oom_killed={info.oom_killed})"
                )
                probe = ProbeResult(ok=False, probe_type=rt.config.probe.type, latency_ms=0.0, message=reason)

            rt.last_check_at = probe.checked_at
            rt.last_latency_ms = probe.latency_ms
            rt.last_message = probe.message

            self.db.record_health_check(
                service_name=service_name,
                probe=probe,
                container_status=info.status,
                cpu_percent=info.cpu_percent,
                memory_percent=info.memory_percent,
            )

            if probe.ok:
                self._handle_healthy(rt, info)
            else:
                self._handle_failure(rt, info, probe, now)

            return self._build_snapshot(rt)

    def _handle_healthy(self, rt: ServiceRuntime, info: ContainerStatusInfo) -> None:
        was_unhealthy = rt.state in {ServiceState.UNHEALTHY, ServiceState.RECOVERING, ServiceState.CIRCUIT_OPEN} or rt.active_incident_id is not None
        rt.consecutive_failures = 0
        rt.next_retry_at = None
        rt.grace_until = 0.0
        rt.state = ServiceState.HEALTHY
        rt.recovery_attempts = 0
        rt.last_diagnosis = None

        if was_unhealthy:
            downtime = None
            if rt.active_incident_id is not None:
                downtime = self.db.resolve_incident(
                    rt.active_incident_id,
                    recovery_action=rt.last_recovery_action or "auto_recovered",
                )
                rt.active_incident_id = None

            downtime_txt = f" after {downtime:.1f}s downtime" if downtime is not None else ""
            self.alerter.send(
                AlertEvent(
                    service_name=rt.config.name,
                    severity=AlertSeverity.RESOLVED,
                    event_type="recovery_success",
                    title=f"{rt.config.name} recovered and is HEALTHY",
                    message=f"Service passed health check ({rt.last_message}){downtime_txt}.",
                    details={"downtime_seconds": round(downtime, 2) if downtime is not None else None},
                ),
                bypass_cooldown=True,
            )

        self._check_resource_warnings(rt, info)

    def _handle_failure(
        self,
        rt: ServiceRuntime,
        info: ContainerStatusInfo,
        probe: ProbeResult,
        now: float,
    ) -> None:
        # Respect startup grace period after a restart
        if now < rt.grace_until and info.running:
            rt.last_message = f"Starting up (grace period active): {probe.message}"
            return

        rt.consecutive_failures += 1
        immediate_crash = not info.running

        # For running-but-unhealthy apps, wait for configured retry threshold to avoid blip false alarms
        if not immediate_crash and rt.consecutive_failures < rt.config.retries:
            rt.state = ServiceState.DEGRADED
            rt.last_message = f"Probe failed ({rt.consecutive_failures}/{rt.config.retries}): {probe.message}"
            return

        # Failure confirmed -> diagnose root cause using exit code + tail logs
        log_snippet = self.backend.get_logs(rt.config.container_name, tail=self.config.monitor.log_tail_lines)
        diagnosis = diagnose_failure(info, probe, log_snippet)
        rt.last_diagnosis = f"{diagnosis.failure_type}: {diagnosis.summary} | Hint: {diagnosis.hint}"
        rt.failure_timestamps.append(now)
        flapping_just_detected = (not rt.is_flapping) and self._update_flapping(rt, now)
        if not flapping_just_detected:
            self._update_flapping(rt, now)

        # Open an incident if none is currently active
        if rt.active_incident_id is None:
            rt.active_incident_id = self.db.create_incident(
                service_name=rt.config.name,
                container_name=rt.config.container_name,
                failure_type=diagnosis.failure_type,
                severity=diagnosis.severity.value,
                summary=diagnosis.summary,
                diagnosis_hint=diagnosis.hint,
                exit_code=info.exit_code,
                oom_killed=info.oom_killed,
                log_snippet=log_snippet,
                is_flapping=rt.is_flapping,
            )
            self.alerter.send(
                AlertEvent(
                    service_name=rt.config.name,
                    severity=diagnosis.severity,
                    event_type="state_change_unhealthy",
                    title=f"{rt.config.name} failure detected ({diagnosis.failure_type})",
                    message=f"{diagnosis.summary} Suggested fix: {diagnosis.hint}",
                    details={
                        "exit_code": info.exit_code,
                        "oom_killed": info.oom_killed,
                        "failure_type": diagnosis.failure_type,
                        "probe_message": probe.message,
                        "incident_id": rt.active_incident_id,
                    },
                ),
                bypass_cooldown=True,
            )
        else:
            self.db.update_incident(
                rt.active_incident_id,
                is_flapping=rt.is_flapping,
                log_snippet=log_snippet,
            )

        if flapping_just_detected:
            self.alerter.send(
                AlertEvent(
                    service_name=rt.config.name,
                    severity=AlertSeverity.CRITICAL,
                    event_type="flapping",
                    title=f"Repeated failures (flapping) detected on {rt.config.name}",
                    message=(
                        f"{len(rt.failure_timestamps)} failures occurred within "
                        f"{int(self.config.recovery.flapping_window_seconds)}s window."
                    ),
                    details={"failures_in_window": len(rt.failure_timestamps)},
                ),
                bypass_cooldown=True,
            )

        rt.state = ServiceState.UNHEALTHY

        if not rt.config.restart_enabled:
            rt.last_message = f"Auto-restart disabled. {diagnosis.summary}"
            return

        # Respect exponential backoff window
        if rt.next_retry_at is not None and now < rt.next_retry_at:
            remaining = max(0.0, rt.next_retry_at - now)
            rt.state = ServiceState.RECOVERING
            rt.last_message = f"Backoff active: next restart attempt in {remaining:.1f}s ({diagnosis.failure_type})"
            return

        # Circuit breaker check
        max_attempts = rt.config.max_restart_attempts
        if rt.recovery_attempts >= max_attempts:
            rt.state = ServiceState.CIRCUIT_OPEN
            rt.circuit_opened_at = now
            rt.last_recovery_action = "circuit_breaker_open"
            self.db.update_incident(
                rt.active_incident_id,
                status=IncidentStatus.ESCALATED.value,
                recovery_action="circuit_breaker_open_escalated",
                attempt_count=rt.recovery_attempts,
            )
            self.alerter.send(
                AlertEvent(
                    service_name=rt.config.name,
                    severity=AlertSeverity.CRITICAL,
                    event_type="circuit_open",
                    title=f"CIRCUIT BREAKER OPEN for {rt.config.name}",
                    message=(
                        f"Exhausted all {max_attempts} auto-restart attempts. "
                        f"Automatic restarts paused to prevent crash loops; manual intervention required. "
                        f"Last cause: {diagnosis.summary}"
                    ),
                    details={
                        "attempts": rt.recovery_attempts,
                        "exit_code": info.exit_code,
                        "hint": diagnosis.hint,
                        "incident_id": rt.active_incident_id,
                    },
                ),
                bypass_cooldown=True,
            )
            return

        # Attempt recovery restart!
        rt.recovery_attempts += 1
        backoff = self._compute_backoff(rt.recovery_attempts)
        rt.state = ServiceState.RECOVERING
        action_label = f"restart_attempt_{rt.recovery_attempts}"
        ok, detail = self.backend.restart(rt.config.container_name)
        rt.total_restarts_by_healer += 1
        rt.last_recovery_action = action_label
        rt.next_retry_at = now + backoff
        if ok:
            rt.grace_until = now + rt.config.start_period_seconds
            rt.last_message = f"Restart #{rt.recovery_attempts} issued; verifying health (next retry backoff {backoff:.0f}s)."
        else:
            rt.last_message = f"Restart #{rt.recovery_attempts} failed: {detail} (next retry in {backoff:.0f}s)."

        self.db.record_recovery_action(
            incident_id=rt.active_incident_id,
            service_name=rt.config.name,
            action=action_label,
            attempt_number=rt.recovery_attempts,
            backoff_seconds=backoff,
            success=ok,
            detail=detail,
        )
        self.db.update_incident(
            rt.active_incident_id,
            status=IncidentStatus.RECOVERING.value,
            recovery_action=action_label,
            attempt_count=rt.recovery_attempts,
        )

        if not ok:
            self.alerter.send(
                AlertEvent(
                    service_name=rt.config.name,
                    severity=AlertSeverity.WARNING,
                    event_type="recovery_attempt_failed",
                    title=f"Restart #{rt.recovery_attempts} failed for {rt.config.name}",
                    message=f"{detail} Retrying in {backoff:.0f}s.",
                    details={"attempt": rt.recovery_attempts, "max_attempts": max_attempts, "backoff_seconds": backoff},
                ),
                bypass_cooldown=True,
            )

    def _build_snapshot(self, rt: ServiceRuntime) -> ServiceSnapshot:
        uptime = self.db.get_service_uptime_percent(rt.config.name)
        return ServiceSnapshot(
            name=rt.config.name,
            container_name=rt.config.container_name,
            description=rt.config.description,
            criticality=rt.config.criticality,
            probe_type=rt.config.probe.type,
            state=rt.state,
            container_status=rt.container_status,
            running=rt.running,
            exit_code=rt.exit_code,
            oom_killed=rt.oom_killed,
            consecutive_failures=rt.consecutive_failures,
            failure_retries_threshold=rt.config.retries,
            recovery_attempts=rt.recovery_attempts,
            max_restart_attempts=rt.config.max_restart_attempts,
            flapping_count=len(rt.failure_timestamps),
            is_flapping=rt.is_flapping,
            last_check_at=rt.last_check_at,
            last_latency_ms=rt.last_latency_ms,
            last_message=rt.last_message,
            last_diagnosis=rt.last_diagnosis,
            next_retry_at=rt.next_retry_at,
            circuit_opened_at=rt.circuit_opened_at,
            active_incident_id=rt.active_incident_id,
            memory_percent=rt.memory_percent,
            cpu_percent=rt.cpu_percent,
            uptime_percent=uptime,
            total_restarts_by_healer=rt.total_restarts_by_healer,
            last_recovery_action=rt.last_recovery_action,
        )

    def get_snapshots(self) -> list[ServiceSnapshot]:
        with self._lock:
            return [self._build_snapshot(rt) for rt in self.runtimes.values()]
