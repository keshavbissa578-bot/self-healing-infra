"""Root-cause diagnostics: exit code decoding and log signature analysis."""

from __future__ import annotations

import re
from typing import Optional

from healer.models import AlertSeverity, ContainerStatusInfo, DiagnosisResult, ProbeResult

EXIT_CODE_GUIDE: dict[int, tuple[str, str, str]] = {
    0: ("clean_exit", "Container stopped cleanly (exit code 0).", "Check if the container was stopped manually or finished a one-shot task."),
    1: ("app_crash", "Application exited with general error (exit code 1).", "Inspect the stack trace or configuration error in the tail logs."),
    2: ("misuse_or_config", "Command or configuration error (exit code 2).", "Verify entrypoint arguments, environment variables, and CLI flags."),
    126: ("permission_denied", "Command found but not executable (exit code 126).", "Check file permissions (chmod +x) inside the container image."),
    127: ("command_not_found", "Command or binary missing (exit code 127).", "Verify the Dockerfile CMD/ENTRYPOINT path and installed packages."),
    137: ("oom_killed", "Process killed by SIGKILL (exit code 137).", "Likely Out-Of-Memory (OOMKilled) or forced kill. Check memory limits and leaks."),
    139: ("segfault", "Segmentation fault / native memory error (exit code 139).", "Check native C extensions, runtime version, or corrupted binaries."),
    143: ("sigterm", "Process terminated via SIGTERM (exit code 143).", "Graceful shutdown requested by orchestrator, user, or deployment rollout."),
}

LOG_SIGNATURES: list[tuple[re.Pattern[str], str, str, str]] = [
    (re.compile(r"out\s*of\s*memory|memoryerror|oom[-_\s]*kill|cannot allocate memory", re.I),
     "oom_killed", "Memory exhaustion detected in logs.", "Increase container memory limit or investigate memory leak."),
    (re.compile(r"connection\s*refused|econnrefused|failed to connect|could not connect", re.I),
     "dependency_down", "Upstream dependency connection refused.", "Check database/cache container health, DNS name, and network connectivity."),
    (re.compile(r"timed?\s*out|deadline exceeded|readtimeout", re.I),
     "timeout", "Request or dependency timeout detected.", "Check slow queries, thread starvation, CPU saturation, or network latency."),
    (re.compile(r"permission\s*denied|eperm|eacces", re.I),
     "permission_denied", "Filesystem or OS permission error detected.", "Verify container user UID/GID and mounted volume permissions."),
    (re.compile(r"address already in use|eaddrinuse", re.I),
     "port_conflict", "Network port conflict detected.", "Ensure no duplicate process or container is bound to the same port."),
    (re.compile(r"missing.*env|keyerror|environment variable.*not set|configerror", re.I),
     "config_error", "Missing or invalid configuration detected.", "Check .env and docker-compose environment variable definitions."),
    (re.compile(r"traceback \(most recent call last\)|unhandled exception|fatal error|panic:", re.I),
     "unhandled_exception", "Unhandled application exception found in logs.", "Fix the failing code path shown in the log snippet before retrying endlessly."),
]


def explain_exit_code(exit_code: Optional[int], oom_killed: bool = False) -> tuple[str, str, str]:
    """Return (failure_type, summary, hint) for a Linux container exit code."""
    if oom_killed:
        return (
            "oom_killed",
            f"Container was OOM-killed by Linux kernel (exit code {exit_code if exit_code is not None else 137}).",
            "Increase container memory limit, add profiling, or inspect memory spikes before the crash.",
        )
    if exit_code is None:
        return ("unknown_exit", "Container is not running (exit code unavailable).", "Inspect container daemon events and logs.")
    if exit_code in EXIT_CODE_GUIDE:
        return EXIT_CODE_GUIDE[exit_code]
    return (
        "app_crash",
        f"Container exited unexpectedly with exit code {exit_code}.",
        "Inspect container logs for the exact failure cause.",
    )


def _match_latest_log_signature(log_snippet: str) -> Optional[tuple[str, str, str]]:
    """Scan log lines from newest to oldest so recent failures win over stale history."""
    if not log_snippet:
        return None
    for line in reversed(log_snippet.splitlines()):
        for pattern, sig_type, sig_summary, sig_hint in LOG_SIGNATURES:
            if pattern.search(line):
                return sig_type, sig_summary, sig_hint
    return None


def diagnose_failure(
    container_info: ContainerStatusInfo,
    probe_result: Optional[ProbeResult] = None,
    log_snippet: str = "",
) -> DiagnosisResult:
    """Classify the probable root cause from container state, exit code, probe, and logs."""
    # 1. Missing container
    if not container_info.exists:
        return DiagnosisResult(
            failure_type="container_missing",
            summary=f"Container '{container_info.name}' was not found.",
            hint="Verify docker-compose service name or recreate the container with `docker compose up -d`.",
            severity=AlertSeverity.CRITICAL,
        )

    # 2. Container stopped / crashed
    if not container_info.running:
        failure_type, summary, hint = explain_exit_code(container_info.exit_code, container_info.oom_killed)
        latest_sig = _match_latest_log_signature(log_snippet)
        if latest_sig is not None:
            sig_type, sig_summary, sig_hint = latest_sig
            # Prefer explicit OOMKilled flag over generic exception log matches
            if not container_info.oom_killed and failure_type in {"app_crash", "unknown_exit"}:
                failure_type = sig_type
                summary = f"{summary} {sig_summary}"
                hint = sig_hint
            return DiagnosisResult(
                failure_type=failure_type,
                summary=summary,
                hint=hint,
                severity=AlertSeverity.CRITICAL,
                matched_signature=sig_type,
            )
        severity = AlertSeverity.WARNING if container_info.exit_code in {0, 143} else AlertSeverity.CRITICAL
        return DiagnosisResult(failure_type=failure_type, summary=summary, hint=hint, severity=severity)

    # 3. Container running, but health probe failed
    if probe_result is not None and not probe_result.ok:
        msg = probe_result.message or "Health check failed"
        latest_sig = _match_latest_log_signature(f"{log_snippet}\n{msg}")
        if latest_sig is not None:
            sig_type, sig_summary, sig_hint = latest_sig
            return DiagnosisResult(
                failure_type=sig_type,
                summary=f"Health probe failed while container is running: {msg} ({sig_summary})",
                hint=sig_hint,
                severity=AlertSeverity.WARNING,
                matched_signature=sig_type,
            )
        if probe_result.status_code is not None and probe_result.status_code >= 500:
            return DiagnosisResult(
                failure_type="http_5xx",
                summary=f"Service returned HTTP {probe_result.status_code} on health endpoint.",
                hint="App is alive but unhealthy. Check internal errors or upstream dependencies.",
                severity=AlertSeverity.WARNING,
            )
        return DiagnosisResult(
            failure_type="probe_failed",
            summary=f"Health probe failed: {msg}",
            hint="App process may be hung, deadlocked, or listening on the wrong port.",
            severity=AlertSeverity.WARNING,
        )

    return DiagnosisResult(
        failure_type="unknown",
        summary="Unknown failure condition detected.",
        hint="Check container logs and monitor diagnostics.",
        severity=AlertSeverity.WARNING,
    )
