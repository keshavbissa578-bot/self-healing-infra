"""In-process simulator backend so the full system runs immediately without Docker."""

from __future__ import annotations

import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Optional, Tuple

from healer.backends.base import ContainerBackend
from healer.models import ContainerStatusInfo, ProbeResult, utc_now_iso


@dataclass
class SimulatedContainer:
    name: str
    status: str = "running"
    running: bool = True
    exit_code: int = 0
    oom_killed: bool = False
    restart_count: int = 0
    started_at: str = field(default_factory=utc_now_iso)
    # Fault injection modes: none | unhealthy_500 | hang | persistent_crash | memory_spike
    fault_mode: str = "none"
    base_cpu: float = 12.0
    base_memory: float = 34.0
    logs: Deque[str] = field(default_factory=lambda: deque(maxlen=100))

    def log(self, message: str) -> None:
        self.logs.append(f"{utc_now_iso()} | {message}")


class SimulatorBackend(ContainerBackend):
    """Simulates realistic container crashes, OOMKills, HTTP 500s, hangs, and recovery."""

    def __init__(self, container_names: Optional[list[str]] = None) -> None:
        self._lock = threading.Lock()
        self._containers: dict[str, SimulatedContainer] = {}
        for idx, name in enumerate(container_names or []):
            sim = SimulatedContainer(
                name=name,
                base_cpu=10.0 + idx * 4.5,
                base_memory=28.0 + idx * 9.0,
            )
            sim.log(f"[INFO] Container '{name}' started cleanly (PID 1)")
            sim.log(f"[INFO] Health endpoint ready and serving traffic")
            self._containers[name] = sim

    def ensure_container(self, container_name: str) -> SimulatedContainer:
        with self._lock:
            if container_name not in self._containers:
                sim = SimulatedContainer(name=container_name)
                sim.log(f"[INFO] Container '{container_name}' initialized in simulator")
                self._containers[container_name] = sim
            return self._containers[container_name]

    def inject_fault(self, container_name: str, fault: str) -> Tuple[bool, str]:
        """Inject a failure mode: crash, oom, segfault, unhealthy, hang, memory_spike, persistent_crash, recover."""
        sim = self.ensure_container(container_name)
        with self._lock:
            fault = fault.lower().strip()
            if fault == "crash":
                sim.running = False
                sim.status = "exited"
                sim.exit_code = 1
                sim.oom_killed = False
                sim.fault_mode = "none"
                sim.log("[ERROR] Traceback (most recent call last): unhandled exception in main loop")
                sim.log("[FATAL] Process exited with status code 1")
                return True, f"Injected app crash (exit code 1) into '{container_name}'."
            if fault == "oom":
                sim.running = False
                sim.status = "exited"
                sim.exit_code = 137
                sim.oom_killed = True
                sim.fault_mode = "none"
                sim.log("[ERROR] Memory allocation spike exceeded 512MiB cgroup limit")
                sim.log("[FATAL] Out of memory: Killed process 1 (SIGKILL, exit code 137)")
                return True, f"Injected OOMKilled crash (exit code 137) into '{container_name}'."
            if fault == "segfault":
                sim.running = False
                sim.status = "exited"
                sim.exit_code = 139
                sim.oom_killed = False
                sim.fault_mode = "none"
                sim.log("[FATAL] Segmentation fault (core dumped) - exit code 139")
                return True, f"Injected segmentation fault (exit code 139) into '{container_name}'."
            if fault == "persistent_crash":
                sim.running = False
                sim.status = "exited"
                sim.exit_code = 1
                sim.oom_killed = False
                sim.fault_mode = "persistent_crash"
                sim.log("[ERROR] ConfigError: Missing required env var DATABASE_URL")
                sim.log("[FATAL] Process exited with status code 1 (will fail on restart until fixed)")
                return True, f"Injected persistent config crash into '{container_name}' (triggers circuit breaker)."
            if fault == "unhealthy":
                sim.running = True
                sim.status = "running"
                sim.fault_mode = "unhealthy_500"
                sim.log("[WARN] Upstream dependency connection refused; /health returning 500")
                return True, f"Injected HTTP 500 unhealthy state into '{container_name}'."
            if fault == "hang":
                sim.running = True
                sim.status = "running"
                sim.fault_mode = "hang"
                sim.log("[WARN] Event loop blocked on slow lock; requests timing out")
                return True, f"Injected hung/timeout state into '{container_name}'."
            if fault == "memory_spike":
                sim.running = True
                sim.status = "running"
                sim.fault_mode = "memory_spike"
                sim.log("[WARN] Memory pressure climbed above 89% of container limit")
                return True, f"Injected high memory pressure warning into '{container_name}'."
            if fault == "recover":
                sim.running = True
                sim.status = "running"
                sim.exit_code = 0
                sim.oom_killed = False
                sim.fault_mode = "none"
                sim.log("[INFO] Fault cleared manually; service healthy")
                return True, f"Cleared faults on '{container_name}'."
            return False, f"Unknown fault '{fault}'."

    def simulated_probe(self, container_name: str, probe_type: str) -> ProbeResult:
        """Return a realistic probe result based on simulated container state."""
        sim = self.ensure_container(container_name)
        with self._lock:
            if not sim.running:
                return ProbeResult(
                    ok=False,
                    probe_type=probe_type,
                    latency_ms=0.5,
                    message=f"Container is not running (status={sim.status}, exit_code={sim.exit_code})",
                )
            if sim.fault_mode == "unhealthy_500":
                return ProbeResult(
                    ok=False,
                    probe_type=probe_type,
                    latency_ms=round(random.uniform(18.0, 55.0), 2),
                    status_code=500 if probe_type == "http" else None,
                    message="HTTP 500: dependency connection refused" if probe_type == "http" else "TCP check failed: connection refused",
                )
            if sim.fault_mode == "hang":
                return ProbeResult(
                    ok=False,
                    probe_type=probe_type,
                    latency_ms=2000.0,
                    message=f"{probe_type.upper()} probe timed out after 2.0s",
                )
            latency = round(random.uniform(4.0, 28.0), 2)
            return ProbeResult(
                ok=True,
                probe_type=probe_type,
                latency_ms=latency,
                status_code=200 if probe_type == "http" else None,
                message="OK (HTTP 200)" if probe_type == "http" else f"TCP port open ({latency:.1f}ms)",
            )

    def get_status(self, container_name: str, include_stats: bool = True) -> ContainerStatusInfo:
        sim = self.ensure_container(container_name)
        with self._lock:
            cpu = None
            mem = None
            if include_stats and sim.running:
                cpu = min(99.0, max(1.0, sim.base_cpu + random.uniform(-3.0, 5.0)))
                mem = min(99.0, max(5.0, sim.base_memory + random.uniform(-2.0, 3.0)))
                if sim.fault_mode == "memory_spike":
                    mem = random.uniform(86.0, 94.0)
                elif sim.fault_mode == "hang":
                    cpu = random.uniform(91.0, 98.5)
            return ContainerStatusInfo(
                name=sim.name,
                exists=True,
                status=sim.status,
                running=sim.running,
                exit_code=sim.exit_code,
                oom_killed=sim.oom_killed,
                restart_count=sim.restart_count,
                started_at=sim.started_at,
                cpu_percent=cpu,
                memory_percent=mem,
            )

    def get_logs(self, container_name: str, tail: int = 30) -> str:
        sim = self.ensure_container(container_name)
        with self._lock:
            lines = list(sim.logs)[-tail:]
            return "\n".join(lines)

    def restart(self, container_name: str, timeout: int = 10) -> Tuple[bool, str]:
        sim = self.ensure_container(container_name)
        time.sleep(0.05)  # brief realistic pause
        with self._lock:
            sim.restart_count += 1
            sim.started_at = utc_now_iso()
            if sim.fault_mode == "persistent_crash":
                sim.running = False
                sim.status = "exited"
                sim.exit_code = 1
                sim.log(f"[INFO] Restart attempt #{sim.restart_count} initiated...")
                sim.log("[ERROR] ConfigError: Missing required env var DATABASE_URL")
                sim.log("[FATAL] Startup failed immediately with exit code 1")
                return False, f"Simulated restart #{sim.restart_count} failed: persistent ConfigError (exit code 1)."

            sim.running = True
            sim.status = "running"
            sim.exit_code = 0
            sim.oom_killed = False
            sim.fault_mode = "none"
            sim.log(f"[INFO] Container restarted by healer (restart #{sim.restart_count})")
            sim.log("[INFO] Startup checks passed; accepting traffic")
            return True, f"Simulated container '{container_name}' restarted cleanly (restart #{sim.restart_count})."

    def exec_check(self, container_name: str, command: str, timeout: float = 5.0) -> Tuple[bool, str]:
        result = self.simulated_probe(container_name, "exec")
        return result.ok, result.message
