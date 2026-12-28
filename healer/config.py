"""YAML configuration loader with environment variable interpolation."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

_ENV_PATTERN = re.compile(r"\$\{([^}:]+)(?::-([^}]*))?\}")


def _interpolate_env(value: Any) -> Any:
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default_val = match.group(2) if match.group(2) is not None else ""
            return os.environ.get(var_name, default_val)

        return _ENV_PATTERN.sub(_replace, value)
    if isinstance(value, dict):
        return {k: _interpolate_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate_env(item) for item in value]
    return value


@dataclass
class ProbeConfig:
    type: str = "http"  # http | tcp | exec
    url: str = ""
    expected_status: int = 200
    host: str = "localhost"
    port: int = 80
    command: str = ""
    timeout_seconds: float = 3.0


@dataclass
class ServiceConfig:
    name: str
    container_name: str
    probe: ProbeConfig
    description: str = ""
    interval_seconds: float = 5.0
    retries: int = 2
    start_period_seconds: float = 8.0
    restart_enabled: bool = True
    max_restart_attempts: int = 4
    criticality: str = "medium"


@dataclass
class SmtpConfig:
    enabled: bool = False
    host: str = ""
    port: int = 587
    username: str = ""
    password: str = ""
    from_addr: str = ""
    to_addr: str = ""
    use_tls: bool = True


@dataclass
class AlertingConfig:
    console: bool = True
    webhook_url: str = ""
    webhook_timeout_seconds: float = 5.0
    webhook_format: str = "generic"  # generic | slack | discord
    cooldown_seconds: float = 30.0
    smtp: SmtpConfig = field(default_factory=SmtpConfig)


@dataclass
class RecoveryConfig:
    max_restart_attempts: int = 4
    base_backoff_seconds: float = 3.0
    max_backoff_seconds: float = 30.0
    backoff_multiplier: float = 2.0
    flapping_max_failures: int = 3
    flapping_window_seconds: float = 120.0
    circuit_breaker_reset_seconds: float = 180.0


@dataclass
class MonitorConfig:
    default_interval_seconds: float = 5.0
    default_timeout_seconds: float = 3.0
    default_retries: int = 2
    default_start_period_seconds: float = 8.0
    default_cooldown_seconds: float = 20.0
    log_tail_lines: int = 30
    enable_resource_checks: bool = True
    memory_warn_percent: float = 80.0
    cpu_warn_percent: float = 90.0
    report_output_dir: str = "reports"
    auto_report_interval_seconds: float = 0.0


@dataclass
class AppConfig:
    mode: str = "docker"  # docker | simulator
    database_path: str = "data/incidents.db"
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    alerting: AlertingConfig = field(default_factory=AlertingConfig)
    recovery: RecoveryConfig = field(default_factory=RecoveryConfig)
    services: list[ServiceConfig] = field(default_factory=list)
    config_path: Optional[str] = None


def load_config(path: str | Path) -> AppConfig:
    """Load and validate configuration from a YAML file."""
    config_file = Path(path)
    if not config_file.exists():
        raise FileNotFoundError(f"Config file not found: {config_file}")

    raw = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    data = _interpolate_env(raw)

    mode = str(data.get("mode", "docker")).lower()
    if mode not in {"docker", "simulator"}:
        raise ValueError(f"Unsupported mode '{mode}'. Use 'docker' or 'simulator'.")

    db_data = data.get("database", {}) or {}
    mon_data = data.get("monitor", {}) or {}
    monitor = MonitorConfig(
        default_interval_seconds=float(mon_data.get("default_interval_seconds", 5.0)),
        default_timeout_seconds=float(mon_data.get("default_timeout_seconds", 3.0)),
        default_retries=int(mon_data.get("default_retries", 2)),
        default_start_period_seconds=float(mon_data.get("default_start_period_seconds", 8.0)),
        default_cooldown_seconds=float(mon_data.get("default_cooldown_seconds", 20.0)),
        log_tail_lines=int(mon_data.get("log_tail_lines", 30)),
        enable_resource_checks=bool(mon_data.get("enable_resource_checks", True)),
        memory_warn_percent=float(mon_data.get("memory_warn_percent", 80.0)),
        cpu_warn_percent=float(mon_data.get("cpu_warn_percent", 90.0)),
        report_output_dir=str(mon_data.get("report_output_dir", "reports")),
        auto_report_interval_seconds=float(mon_data.get("auto_report_interval_seconds", 0.0)),
    )

    rec_data = data.get("recovery", {}) or {}
    recovery = RecoveryConfig(
        max_restart_attempts=int(rec_data.get("max_restart_attempts", 4)),
        base_backoff_seconds=float(rec_data.get("base_backoff_seconds", 3.0)),
        max_backoff_seconds=float(rec_data.get("max_backoff_seconds", 30.0)),
        backoff_multiplier=float(rec_data.get("backoff_multiplier", 2.0)),
        flapping_max_failures=int(rec_data.get("flapping_max_failures", 3)),
        flapping_window_seconds=float(rec_data.get("flapping_window_seconds", 120.0)),
        circuit_breaker_reset_seconds=float(rec_data.get("circuit_breaker_reset_seconds", 180.0)),
    )

    alert_data = data.get("alerting", {}) or {}
    smtp_data = alert_data.get("smtp", {}) or {}
    alerting = AlertingConfig(
        console=bool(alert_data.get("console", True)),
        webhook_url=str(alert_data.get("webhook_url", "") or "").strip(),
        webhook_timeout_seconds=float(alert_data.get("webhook_timeout_seconds", 5.0)),
        webhook_format=str(alert_data.get("webhook_format", "generic")).lower(),
        cooldown_seconds=float(alert_data.get("cooldown_seconds", 30.0)),
        smtp=SmtpConfig(
            enabled=bool(smtp_data.get("enabled", False)),
            host=str(smtp_data.get("host", "") or ""),
            port=int(smtp_data.get("port", 587)),
            username=str(smtp_data.get("username", "") or ""),
            password=str(smtp_data.get("password", "") or ""),
            from_addr=str(smtp_data.get("from_addr", "") or ""),
            to_addr=str(smtp_data.get("to_addr", "") or ""),
            use_tls=bool(smtp_data.get("use_tls", True)),
        ),
    )

    services: list[ServiceConfig] = []
    for svc in data.get("services", []) or []:
        probe_data = svc.get("probe", {}) or {}
        probe_type = str(probe_data.get("type", "http")).lower()
        if probe_type not in {"http", "tcp", "exec"}:
            raise ValueError(f"Unsupported probe type '{probe_type}' for service '{svc.get('name')}'")
        probe = ProbeConfig(
            type=probe_type,
            url=str(probe_data.get("url", "")),
            expected_status=int(probe_data.get("expected_status", 200)),
            host=str(probe_data.get("host", "localhost")),
            port=int(probe_data.get("port", 80)),
            command=str(probe_data.get("command", "")),
            timeout_seconds=float(probe_data.get("timeout_seconds", monitor.default_timeout_seconds)),
        )
        services.append(
            ServiceConfig(
                name=str(svc["name"]),
                container_name=str(svc.get("container_name", svc["name"])),
                description=str(svc.get("description", "")),
                probe=probe,
                interval_seconds=float(svc.get("interval_seconds", monitor.default_interval_seconds)),
                retries=int(svc.get("retries", monitor.default_retries)),
                start_period_seconds=float(svc.get("start_period_seconds", monitor.default_start_period_seconds)),
                restart_enabled=bool(svc.get("restart_enabled", True)),
                max_restart_attempts=int(svc.get("max_restart_attempts", recovery.max_restart_attempts)),
                criticality=str(svc.get("criticality", "medium")).lower(),
            )
        )

    return AppConfig(
        mode=mode,
        database_path=str(db_data.get("path", "data/incidents.db")),
        monitor=monitor,
        alerting=alerting,
        recovery=recovery,
        services=services,
        config_path=str(config_file),
    )
