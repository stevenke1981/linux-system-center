from __future__ import annotations

from abc import ABC, abstractmethod
import re

from app.schemas.control import (
    ActionResult,
    ContainerInfo,
    ContainerLogsResponse,
    JournalEntry,
    ProcessInfo,
    ServiceInfo,
)

UNIT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:-]{0,127}$")
CONTAINER_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SINCE_PATTERN = re.compile(
    r"^(?:\d{1,4}\s*(?:sec|second|min|minute|hour|day|week)s?\s*ago"
    r"|\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?)$"
)
ALLOWED_PRIORITIES: frozenset[str] = frozenset(
    {
        "emerg", "alert", "crit", "err", "warning", "notice", "info", "debug",
        "0", "1", "2", "3", "4", "5", "6", "7",
    }
)


class ControlError(RuntimeError):
    """Invalid control parameter or execution error (maps to HTTP 400)."""

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail


class ControlForbiddenError(ControlError):
    """Action blocked by security policy or permissions (maps to HTTP 403)."""


class ControlNotFoundError(ControlError):
    """Target process or service was not found (maps to HTTP 404)."""


class ControlUnavailableError(ControlError):
    """Underlying Linux tool or daemon is unavailable (maps to HTTP 503)."""


def validate_unit_name(unit: str) -> str:
    cleaned = unit.strip()
    if not cleaned or ".." in cleaned or not UNIT_NAME_PATTERN.match(cleaned):
        raise ControlError(f"Invalid systemd unit name: {unit!r}")
    return cleaned


def validate_container_id(container_id: str) -> str:
    """Validate and normalize a Docker container ID or name."""
    cleaned = container_id.strip()
    if not cleaned or ".." in cleaned or not CONTAINER_ID_PATTERN.match(cleaned):
        raise ControlError(f"Invalid container identifier: {container_id!r}")
    return cleaned


def validate_journal_filters(
    *,
    unit: str | None,
    priority: str | None,
    lines: int,
    since: str | None,
) -> tuple[str | None, str | None, int, str | None]:
    if not (1 <= lines <= 500):
        raise ControlError("lines must be between 1 and 500")
    valid_unit = validate_unit_name(unit) if unit else None
    valid_priority: str | None = None
    if priority:
        p = priority.strip().lower()
        if p not in ALLOWED_PRIORITIES:
            raise ControlError(f"Unsupported journal priority: {priority!r}")
        valid_priority = p
    valid_since: str | None = None
    if since:
        s = since.strip()
        if not SINCE_PATTERN.match(s):
            raise ControlError(f"Invalid journal 'since' specification: {since!r}")
        valid_since = s
    return valid_unit, valid_priority, lines, valid_since


def check_unit_allowlist(unit: str, allowed_units: tuple[str, ...]) -> None:
    if not allowed_units:
        return
    normalized = unit if unit.endswith(".service") else f"{unit}.service"
    allowed_set = {
        u if u.endswith(".service") else f"{u}.service" for u in allowed_units
    }
    if normalized not in allowed_set:
        raise ControlForbiddenError(
            f"Service '{unit}' is not in CONTROL_ALLOWED_UNITS allowlist"
        )


class SystemControlProvider(ABC):
    @abstractmethod
    def list_processes(
        self, limit: int = 50, search: str | None = None
    ) -> list[ProcessInfo]:
        raise NotImplementedError

    @abstractmethod
    def signal_process(self, pid: int, sig_name: str) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def list_services(self, search: str | None = None) -> list[ServiceInfo]:
        raise NotImplementedError

    @abstractmethod
    def manage_service(self, unit: str, action: str) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def get_logs(
        self,
        *,
        unit: str | None = None,
        priority: str | None = None,
        lines: int = 100,
        since: str | None = None,
    ) -> list[JournalEntry]:
        raise NotImplementedError

    @abstractmethod
    def list_containers(self) -> list[ContainerInfo]:
        raise NotImplementedError

    def manage_container(self, container_id: str, action: str) -> ActionResult:
        """Start, stop, or restart a container (override in supporting providers)."""
        raise ControlUnavailableError("Container control is not supported")

    def get_container_logs(
        self, container_id: str, tail: int = 100
    ) -> ContainerLogsResponse:
        """Fetch recent container log lines (override in supporting providers)."""
        raise ControlUnavailableError("Container logs are not supported")
