"""Abstract container backend interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Tuple

from healer.models import ContainerStatusInfo


class ContainerBackend(ABC):
    """Abstraction layer so the engine works against Docker or the local simulator."""

    @abstractmethod
    def get_status(self, container_name: str, include_stats: bool = True) -> ContainerStatusInfo:
        """Inspect container lifecycle status, exit code, OOM flag, and optional stats."""

    @abstractmethod
    def get_logs(self, container_name: str, tail: int = 30) -> str:
        """Return the last N lines of container stdout/stderr logs."""

    @abstractmethod
    def restart(self, container_name: str, timeout: int = 10) -> Tuple[bool, str]:
        """Restart the container and return (success, detail_message)."""

    @abstractmethod
    def exec_check(self, container_name: str, command: str, timeout: float = 5.0) -> Tuple[bool, str]:
        """Execute a health-check command inside the container."""
