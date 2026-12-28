"""Health check probes: HTTP, TCP, and exec command probes."""

from __future__ import annotations

import socket
import time

import httpx

from healer.backends.base import ContainerBackend
from healer.backends.simulator_backend import SimulatorBackend
from healer.config import ProbeConfig, ServiceConfig
from healer.models import ProbeResult


def run_http_probe(probe: ProbeConfig) -> ProbeResult:
    """Perform an HTTP GET health check expecting the configured status code."""
    start = time.perf_counter()
    try:
        resp = httpx.get(probe.url, timeout=probe.timeout_seconds, follow_redirects=False)
        latency_ms = (time.perf_counter() - start) * 1000.0
        ok = resp.status_code == probe.expected_status
        msg = f"HTTP {resp.status_code}" if ok else f"Expected HTTP {probe.expected_status}, got HTTP {resp.status_code}"
        return ProbeResult(
            ok=ok,
            probe_type="http",
            latency_ms=latency_ms,
            status_code=resp.status_code,
            message=msg,
        )
    except httpx.TimeoutException:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return ProbeResult(
            ok=False,
            probe_type="http",
            latency_ms=latency_ms,
            message=f"HTTP probe timed out after {probe.timeout_seconds}s",
        )
    except httpx.HTTPError as exc:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return ProbeResult(
            ok=False,
            probe_type="http",
            latency_ms=latency_ms,
            message=f"HTTP connection error: {exc}",
        )


def run_tcp_probe(probe: ProbeConfig) -> ProbeResult:
    """Perform a TCP socket connectivity probe."""
    start = time.perf_counter()
    try:
        with socket.create_connection((probe.host, probe.port), timeout=probe.timeout_seconds):
            latency_ms = (time.perf_counter() - start) * 1000.0
            return ProbeResult(
                ok=True,
                probe_type="tcp",
                latency_ms=latency_ms,
                message=f"TCP {probe.host}:{probe.port} reachable",
            )
    except OSError as exc:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return ProbeResult(
            ok=False,
            probe_type="tcp",
            latency_ms=latency_ms,
            message=f"TCP {probe.host}:{probe.port} failed: {exc}",
        )


def run_exec_probe(probe: ProbeConfig, backend: ContainerBackend, container_name: str) -> ProbeResult:
    """Run a command inside the container and succeed on exit code 0."""
    start = time.perf_counter()
    ok, msg = backend.exec_check(container_name, probe.command, timeout=probe.timeout_seconds)
    latency_ms = (time.perf_counter() - start) * 1000.0
    return ProbeResult(
        ok=ok,
        probe_type="exec",
        latency_ms=latency_ms,
        message=msg,
    )


def execute_probe(service: ServiceConfig, backend: ContainerBackend) -> ProbeResult:
    """Dispatch the configured probe type, delegating to simulator when in simulator mode."""
    if isinstance(backend, SimulatorBackend):
        return backend.simulated_probe(service.container_name, service.probe.type)
    if service.probe.type == "http":
        return run_http_probe(service.probe)
    if service.probe.type == "tcp":
        return run_tcp_probe(service.probe)
    if service.probe.type == "exec":
        return run_exec_probe(service.probe, backend, service.container_name)
    return ProbeResult(ok=False, probe_type=service.probe.type, latency_ms=0.0, message=f"Unknown probe type: {service.probe.type}")
