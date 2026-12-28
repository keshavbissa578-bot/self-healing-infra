"""Real Docker Engine backend using the official Docker SDK for Python."""

from __future__ import annotations

import logging
from typing import Optional, Tuple

from healer.backends.base import ContainerBackend
from healer.models import ContainerStatusInfo

logger = logging.getLogger(__name__)


def _calculate_cpu_percent(stats: dict) -> Optional[float]:
    try:
        cpu_stats = stats.get("cpu_stats", {}) or {}
        precpu_stats = stats.get("precpu_stats", {}) or {}
        cpu_delta = cpu_stats["cpu_usage"]["total_usage"] - precpu_stats["cpu_usage"]["total_usage"]
        system_delta = cpu_stats.get("system_cpu_usage", 0) - precpu_stats.get("system_cpu_usage", 0)
        online_cpus = cpu_stats.get("online_cpus") or len(cpu_stats["cpu_usage"].get("percpu_usage") or [1])
        if system_delta > 0 and cpu_delta >= 0:
            return (cpu_delta / system_delta) * online_cpus * 100.0
    except (KeyError, TypeError, ZeroDivisionError):
        return None
    return None


def _calculate_memory_percent(stats: dict) -> Optional[float]:
    try:
        mem_stats = stats.get("memory_stats", {}) or {}
        usage = float(mem_stats.get("usage", 0))
        limit = float(mem_stats.get("limit", 0))
        cache = float((mem_stats.get("stats") or {}).get("cache", 0))
        if limit > 0:
            adjusted = max(0.0, usage - cache)
            return (adjusted / limit) * 100.0
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    return None


class DockerBackend(ContainerBackend):
    """Talks to the local/mounted Docker daemon via docker.from_env()."""

    def __init__(self) -> None:
        try:
            import docker  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "The 'docker' Python package is required for docker mode. Run: pip install docker"
            ) from exc
        self._docker_mod = docker
        self.client = docker.from_env()

    def _get_container(self, container_name: str):
        return self.client.containers.get(container_name)

    def get_status(self, container_name: str, include_stats: bool = True) -> ContainerStatusInfo:
        try:
            container = self._get_container(container_name)
            container.reload()
            attrs = container.attrs or {}
            state = attrs.get("State", {}) or {}
            status = str(state.get("Status", container.status or "unknown")).lower()
            running = bool(state.get("Running", status == "running"))
            exit_code = state.get("ExitCode")
            if exit_code is not None:
                exit_code = int(exit_code)
            oom_killed = bool(state.get("OOMKilled", False))
            restart_count = int(attrs.get("RestartCount", 0) or 0)
            started_at = state.get("StartedAt")

            cpu_percent = None
            memory_percent = None
            if include_stats and running:
                try:
                    stats = container.stats(stream=False)
                    cpu_percent = _calculate_cpu_percent(stats)
                    memory_percent = _calculate_memory_percent(stats)
                except Exception as exc:  # pragma: no cover - stats best effort
                    logger.debug("Could not read stats for %s: %s", container_name, exc)

            return ContainerStatusInfo(
                name=container_name,
                exists=True,
                status=status,
                running=running,
                exit_code=exit_code,
                oom_killed=oom_killed,
                restart_count=restart_count,
                started_at=started_at,
                memory_percent=memory_percent,
                cpu_percent=cpu_percent,
            )
        except self._docker_mod.errors.NotFound:
            return ContainerStatusInfo(
                name=container_name,
                exists=False,
                status="missing",
                running=False,
                error=f"Container '{container_name}' not found",
            )
        except Exception as exc:
            logger.warning("Docker inspection failed for %s: %s", container_name, exc)
            return ContainerStatusInfo(
                name=container_name,
                exists=False,
                status="error",
                running=False,
                error=str(exc),
            )

    def get_logs(self, container_name: str, tail: int = 30) -> str:
        try:
            container = self._get_container(container_name)
            raw = container.logs(tail=tail, timestamps=True)
            return raw.decode("utf-8", errors="replace").strip()
        except Exception as exc:
            return f"[unable to fetch logs: {exc}]"

    def restart(self, container_name: str, timeout: int = 10) -> Tuple[bool, str]:
        try:
            container = self._get_container(container_name)
            container.reload()
            if container.status == "running":
                container.restart(timeout=timeout)
            else:
                container.start()
            container.reload()
            return True, f"Container '{container_name}' restarted (status={container.status})."
        except self._docker_mod.errors.NotFound:
            return False, f"Container '{container_name}' not found; cannot restart."
        except Exception as exc:
            return False, f"Failed to restart '{container_name}': {exc}"

    def exec_check(self, container_name: str, command: str, timeout: float = 5.0) -> Tuple[bool, str]:
        try:
            container = self._get_container(container_name)
            result = container.exec_run(command, demux=False)
            output = (result.output or b"").decode("utf-8", errors="replace").strip()
            return result.exit_code == 0, output or f"exit_code={result.exit_code}"
        except Exception as exc:
            return False, str(exc)
