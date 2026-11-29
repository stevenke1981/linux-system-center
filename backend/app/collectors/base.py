from __future__ import annotations

from abc import ABC, abstractmethod
from app.schemas.telemetry import (
    DiskInfo,
    ListeningPortInfo,
    NetworkInfo,
    SystemOverview,
    TelemetryHistoryPoint,
)


class CollectorError(RuntimeError):
    """Raised when underlying system telemetry cannot be collected."""

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail


class TelemetryProvider(ABC):
    provider_name: str = "unknown"

    @abstractmethod
    def get_overview(self) -> SystemOverview:
        raise NotImplementedError

    @abstractmethod
    def get_disks(self, include_virtual: bool = False) -> list[DiskInfo]:
        raise NotImplementedError

    @abstractmethod
    def get_network(self) -> list[NetworkInfo]:
        raise NotImplementedError

    def get_ports(self) -> list[ListeningPortInfo]:
        """Return active listening sockets; concrete default returns an empty list."""
        return []

    def get_history(self, limit: int = 60) -> list[TelemetryHistoryPoint]:
        """Return recent telemetry history points; concrete default returns an empty list."""
        return []
