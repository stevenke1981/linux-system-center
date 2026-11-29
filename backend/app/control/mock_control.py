from __future__ import annotations

from datetime import datetime, timezone
import os
import threading

from app.control.base import (
    ControlError,
    ControlForbiddenError,
    ControlNotFoundError,
    SystemControlProvider,
    check_unit_allowlist,
    validate_container_id,
    validate_journal_filters,
    validate_unit_name,
)
from app.schemas.control import (
    ActionResult,
    ContainerInfo,
    ContainerLogsResponse,
    JournalEntry,
    ProcessInfo,
    ServiceInfo,
)


class MockControlProvider(SystemControlProvider):
    """Stateful in-memory Linux control provider for tests and local previews."""

    def __init__(
        self,
        *,
        allow_process_kill: bool = True,
        allow_service_mutations: bool = True,
        allowed_units: tuple[str, ...] = (),
        allow_container_mutations: bool = True,
    ) -> None:
        self._lock = threading.Lock()
        self._allow_process_kill = allow_process_kill
        self._allow_service_mutations = allow_service_mutations
        self._allowed_units = allowed_units
        self._allow_container_mutations = allow_container_mutations
        self._processes: dict[int, ProcessInfo] = {
            1: ProcessInfo(
                pid=1, ppid=0, user="root", name="systemd", state="Ss",
                cpu_percent=0.1, memory_bytes=14_200_000, cmdline="/sbin/init",
            ),
            412: ProcessInfo(
                pid=412, ppid=1, user="www-data", name="nginx", state="S",
                cpu_percent=2.4, memory_bytes=48_500_000, cmdline="nginx: worker process",
            ),
            889: ProcessInfo(
                pid=889, ppid=1, user="postgres", name="postgres", state="Ss",
                cpu_percent=4.8, memory_bytes=312_000_000, cmdline="/usr/lib/postgresql/16/bin/postgres",
            ),
            1204: ProcessInfo(
                pid=1204, ppid=1, user="root", name="dockerd", state="Ssl",
                cpu_percent=1.9, memory_bytes=168_000_000, cmdline="/usr/bin/dockerd -H fd://",
            ),
            2048: ProcessInfo(
                pid=2048, ppid=1, user="admin", name="uvicorn", state="Sl",
                cpu_percent=3.1, memory_bytes=92_400_000, cmdline="uvicorn app.main:app --port 8000",
            ),
        }
        self._services: dict[str, ServiceInfo] = {
            "nginx.service": ServiceInfo(
                unit="nginx.service", load_state="loaded",
                active_state="active", sub_state="running",
                description="A high performance web server and reverse proxy",
            ),
            "ssh.service": ServiceInfo(
                unit="ssh.service", load_state="loaded",
                active_state="active", sub_state="running",
                description="OpenBSD Secure Shell server",
            ),
            "docker.service": ServiceInfo(
                unit="docker.service", load_state="loaded",
                active_state="active", sub_state="running",
                description="Docker Application Container Engine",
            ),
            "postgresql.service": ServiceInfo(
                unit="postgresql.service", load_state="loaded",
                active_state="active", sub_state="running",
                description="PostgreSQL RDBMS",
            ),
        }
        self._logs: list[JournalEntry] = [
            JournalEntry(
                timestamp=datetime.now(timezone.utc).isoformat(),
                unit="nginx.service",
                priority="info",
                message="GET /api/v1/health 200 OK (1.2ms)",
            ),
            JournalEntry(
                timestamp=datetime.now(timezone.utc).isoformat(),
                unit="ssh.service",
                priority="warning",
                message="Failed password for invalid user test from 192.168.1.44 port 51204 ssh2",
            ),
            JournalEntry(
                timestamp=datetime.now(timezone.utc).isoformat(),
                unit="docker.service",
                priority="info",
                message="Container caddy-proxy health status: healthy",
            ),
        ]
        self._containers: list[ContainerInfo] = [
            ContainerInfo(
                id="c8a1f29b4e10",
                name="caddy-proxy",
                image="caddy:2.8-alpine",
                status="Up 4 days (healthy)",
                state="running",
                ports="0.0.0.0:80->80/tcp, 0.0.0.0:443->443/tcp",
            ),
            ContainerInfo(
                id="91d44ab0c312",
                name="redis-cache",
                image="redis:7-alpine",
                status="Up 4 days",
                state="running",
                ports="127.0.0.1:6379->6379/tcp",
            ),
        ]
        caddy_logs = [
            f"{datetime.now(timezone.utc).isoformat()} INFO caddy.tls.obtain certificate obtained successfully identifier=system.local",
            f"{datetime.now(timezone.utc).isoformat()} INFO caddy.http.log.access GET /api/v1/health 200 1.1ms",
            f"{datetime.now(timezone.utc).isoformat()} INFO caddy.admin admin endpoint listening on localhost:2019",
        ]
        redis_logs = [
            f"{datetime.now(timezone.utc).isoformat()} 1:C * oO0OoO0OoO0Oo Redis is starting oO0OoO0OoO0Oo",
            f"{datetime.now(timezone.utc).isoformat()} 1:M * Ready to accept connections tcp",
            f"{datetime.now(timezone.utc).isoformat()} 1:M * 100 changes in 300 seconds. Saving...",
        ]
        self._container_logs: dict[str, list[str]] = {
            "c8a1f29b4e10": caddy_logs,
            "caddy-proxy": caddy_logs,
            "91d44ab0c312": redis_logs,
            "redis-cache": redis_logs,
        }

    def list_processes(
        self, limit: int = 50, search: str | None = None
    ) -> list[ProcessInfo]:
        limit = max(1, min(500, limit))
        needle = search.strip().lower() if search else None
        with self._lock:
            items = list(self._processes.values())
        if needle:
            items = [
                p for p in items
                if needle in p.name.lower() or needle in p.cmdline.lower() or needle in p.user.lower()
            ]
        items.sort(key=lambda p: p.cpu_percent, reverse=True)
        return items[:limit]

    def signal_process(self, pid: int, sig_name: str) -> ActionResult:
        if not self._allow_process_kill:
            raise ControlForbiddenError("Process signal control is disabled by policy")
        if pid <= 1 or pid == os.getpid():
            raise ControlForbiddenError(
                f"Refusing to signal protected system/self PID {pid}"
            )
        if sig_name not in {"SIGTERM", "SIGKILL", "SIGHUP"}:
            raise ControlError(f"Unsupported signal: {sig_name}")

        with self._lock:
            if pid not in self._processes:
                raise ControlNotFoundError(f"Process {pid} not found")
            if sig_name in {"SIGTERM", "SIGKILL"}:
                del self._processes[pid]

        return ActionResult(
            status="ok",
            target=str(pid),
            action=sig_name,
            detail=f"[mock] Sent {sig_name} to PID {pid}",
        )

    def list_services(self, search: str | None = None) -> list[ServiceInfo]:
        needle = search.strip().lower() if search else None
        with self._lock:
            items = list(self._services.values())
        if needle:
            items = [
                s for s in items
                if needle in s.unit.lower() or needle in s.description.lower()
            ]
        return items

    def manage_service(self, unit: str, action: str) -> ActionResult:
        if not self._allow_service_mutations:
            raise ControlForbiddenError("Service mutations are disabled by policy")
        if action not in {"start", "stop", "restart", "reload"}:
            raise ControlError(f"Unsupported service action: {action}")

        clean_unit = validate_unit_name(unit)
        normalized = (
            clean_unit if clean_unit.endswith(".service") else f"{clean_unit}.service"
        )
        check_unit_allowlist(normalized, self._allowed_units)

        with self._lock:
            svc = self._services.get(normalized)
            if svc is None:
                raise ControlNotFoundError(f"Service '{normalized}' not found")
            if action == "stop":
                self._services[normalized] = svc.model_copy(
                    update={"active_state": "inactive", "sub_state": "dead"}
                )
            else:
                self._services[normalized] = svc.model_copy(
                    update={"active_state": "active", "sub_state": "running"}
                )
            self._logs.append(
                JournalEntry(
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    unit=normalized,
                    priority="info",
                    message=f"[mock] Service action '{action}' completed",
                )
            )

        return ActionResult(
            status="ok",
            target=normalized,
            action=action,
            detail=f"[mock] Executed systemctl {action} {normalized}",
        )

    def get_logs(
        self,
        *,
        unit: str | None = None,
        priority: str | None = None,
        lines: int = 100,
        since: str | None = None,
    ) -> list[JournalEntry]:
        clean_unit, clean_priority, clean_lines, _ = validate_journal_filters(
            unit=unit, priority=priority, lines=lines, since=since
        )
        with self._lock:
            entries = list(self._logs)
        if clean_unit:
            entries = [e for e in entries if clean_unit in e.unit]
        if clean_priority:
            entries = [e for e in entries if e.priority == clean_priority]
        return entries[-clean_lines:]

    def list_containers(self) -> list[ContainerInfo]:
        with self._lock:
            return list(self._containers)

    def _find_container_locked(self, clean_id: str) -> tuple[int, ContainerInfo]:
        for idx, container in enumerate(self._containers):
            if container.id == clean_id or container.name == clean_id:
                return idx, container
        raise ControlNotFoundError(f"Container '{clean_id}' not found")

    def _container_log_list_locked(self, container: ContainerInfo) -> list[str]:
        logs = self._container_logs.get(container.id)
        if logs is None:
            logs = self._container_logs.get(container.name)
        if logs is None:
            logs = []
        self._container_logs[container.id] = logs
        self._container_logs[container.name] = logs
        return logs

    def manage_container(self, container_id: str, action: str) -> ActionResult:
        """Start, stop, or restart a mock container and record log entries."""
        if not self._allow_container_mutations:
            raise ControlForbiddenError("Container mutations are disabled by policy")
        if action not in {"start", "stop", "restart"}:
            raise ControlError(f"Unsupported container action: {action}")

        clean_id = validate_container_id(container_id)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            idx, container = self._find_container_locked(clean_id)
            if action == "stop":
                new_state = "exited"
                new_status = "Exited (0) just now"
            else:
                new_state = "running"
                new_status = "Up just now"

            self._containers[idx] = container.model_copy(
                update={"state": new_state, "status": new_status}
            )
            self._container_log_list_locked(container).append(
                f"{now_iso} [mock] Container '{container.name}' ({container.id}) action '{action}' -> {new_state}"
            )
            self._logs.append(
                JournalEntry(
                    timestamp=now_iso,
                    unit="docker.service",
                    priority="info",
                    message=f"[mock] Container '{container.name}' ({container.id}) action '{action}' completed",
                )
            )

        return ActionResult(
            status="ok",
            target=clean_id,
            action=action,
            detail=f"[mock] Executed docker {action} {container.name}",
        )

    def get_container_logs(
        self, container_id: str, tail: int = 100
    ) -> ContainerLogsResponse:
        """Return the trailing mock log lines for a container matched by ID or name."""
        tail = max(1, min(500, tail))
        clean_id = validate_container_id(container_id)
        with self._lock:
            _, container = self._find_container_locked(clean_id)
            lines = list(self._container_log_list_locked(container)[-tail:])
        return ContainerLogsResponse(container_id=clean_id, lines=lines)
