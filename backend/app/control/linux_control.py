from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import PurePosixPath
import signal
import subprocess
from typing import Callable, NoReturn

from app.control.base import (
    ControlError,
    ControlForbiddenError,
    ControlNotFoundError,
    ControlUnavailableError,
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

CommandRunner = Callable[[list[str], float], subprocess.CompletedProcess[str]]
KillFn = Callable[[int, int], None]

_SIGNAL_MAP: dict[str, int] = {
    "SIGTERM": signal.SIGTERM,
    "SIGKILL": getattr(signal, "SIGKILL", signal.SIGTERM),
    "SIGHUP": getattr(signal, "SIGHUP", signal.SIGTERM),
}

_PRIORITY_NAMES: dict[str, str] = {
    "0": "emerg",
    "1": "alert",
    "2": "crit",
    "3": "err",
    "4": "warning",
    "5": "notice",
    "6": "info",
    "7": "debug",
}


def _default_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=False,
        check=False,
    )


def _decode_journal_message(raw: object) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        try:
            return bytes(int(b) & 0xFF for b in raw).decode("utf-8", errors="replace")
        except (TypeError, ValueError):
            return str(raw)
    return "" if raw is None else str(raw)


def _format_journal_ts(raw_us: object) -> str:
    try:
        dt = datetime.fromtimestamp(int(str(raw_us)) / 1_000_000, tz=timezone.utc)
        return dt.isoformat()
    except (TypeError, ValueError, OSError):
        return datetime.now(timezone.utc).isoformat()


def _raise_docker_error(
    action_label: str,
    clean_id: str,
    res: subprocess.CompletedProcess[str],
    *,
    fallback_exc: type[ControlError],
) -> NoReturn:
    stderr = res.stderr.strip() or res.stdout.strip()
    lowered = stderr.lower()
    if "no such container" in lowered or "not found" in lowered:
        raise ControlNotFoundError(f"Container '{clean_id}' not found", stderr)
    if "permission denied" in lowered:
        raise ControlForbiddenError(
            f"Insufficient permissions for {action_label} on container '{clean_id}'",
            stderr,
        )
    raise fallback_exc(f"{action_label} failed for '{clean_id}'", stderr)


class LinuxControlProvider(SystemControlProvider):
    """Native Linux system control via subprocess argument arrays (shell=False)."""

    def __init__(
        self,
        *,
        allow_process_kill: bool = True,
        allow_service_mutations: bool = True,
        allowed_units: tuple[str, ...] = (),
        allow_container_mutations: bool = True,
        timeout_seconds: float = 5.0,
        runner: CommandRunner | None = None,
        kill_fn: KillFn | None = None,
    ) -> None:
        self._allow_process_kill = allow_process_kill
        self._allow_service_mutations = allow_service_mutations
        self._allowed_units = allowed_units
        self._allow_container_mutations = allow_container_mutations
        self._timeout = timeout_seconds
        self._runner = runner or _default_runner
        self._kill = kill_fn or os.kill

    def _run_cmd(self, cmd: list[str], tool_label: str) -> subprocess.CompletedProcess[str]:
        try:
            return self._runner(cmd, self._timeout)
        except FileNotFoundError as exc:
            raise ControlUnavailableError(
                f"{tool_label} is not installed on this host", str(exc)
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ControlUnavailableError(
                f"{tool_label} command timed out after {self._timeout}s"
            ) from exc
        except OSError as exc:
            raise ControlUnavailableError(
                f"Failed to execute {tool_label}", str(exc)
            ) from exc

    def list_processes(
        self, limit: int = 50, search: str | None = None
    ) -> list[ProcessInfo]:
        limit = max(1, min(500, limit))
        res = self._run_cmd(
            [
                "ps",
                "-eo",
                "pid=,ppid=,user:32=,stat=,pcpu=,rss=,args=",
                "--sort=-pcpu",
            ],
            "ps",
        )
        if res.returncode != 0:
            raise ControlUnavailableError("ps failed", res.stderr.strip())

        needle = search.strip().lower() if search else None
        results: list[ProcessInfo] = []
        for line in res.stdout.splitlines():
            parts = line.strip().split(None, 6)
            if len(parts) < 7:
                continue
            try:
                pid = int(parts[0])
                ppid = int(parts[1])
                user = parts[2]
                state = parts[3]
                cpu_pct = max(0.0, float(parts[4]))
                rss_bytes = max(0, int(parts[5]) * 1024)
                cmdline = parts[6].strip()
            except ValueError:
                continue

            first_token = cmdline.split()[0] if cmdline else "unknown"
            name = PurePosixPath(first_token.strip("[]")).name or first_token

            if (
                needle
                and needle not in name.lower()
                and needle not in cmdline.lower()
                and needle not in user.lower()
            ):
                continue

            results.append(
                ProcessInfo(
                    pid=pid,
                    ppid=ppid,
                    user=user,
                    name=name,
                    state=state,
                    cpu_percent=round(cpu_pct, 2),
                    memory_bytes=rss_bytes,
                    cmdline=cmdline,
                )
            )
            if len(results) >= limit:
                break
        return results

    def signal_process(self, pid: int, sig_name: str) -> ActionResult:
        if not self._allow_process_kill:
            raise ControlForbiddenError("Process signal control is disabled by policy")
        if pid <= 1 or pid == os.getpid():
            raise ControlForbiddenError(
                f"Refusing to signal protected system/self PID {pid}"
            )
        if sig_name not in _SIGNAL_MAP:
            raise ControlError(f"Unsupported signal: {sig_name}")

        try:
            self._kill(pid, _SIGNAL_MAP[sig_name])
        except ProcessLookupError as exc:
            raise ControlNotFoundError(f"Process {pid} not found") from exc
        except PermissionError as exc:
            raise ControlForbiddenError(
                f"Insufficient permissions to signal PID {pid}"
            ) from exc

        return ActionResult(
            status="ok",
            target=str(pid),
            action=sig_name,
            detail=f"Sent {sig_name} to PID {pid}",
        )

    def list_services(self, search: str | None = None) -> list[ServiceInfo]:
        res = self._run_cmd(
            [
                "systemctl",
                "list-units",
                "--type=service",
                "--all",
                "--no-pager",
                "--no-legend",
                "--plain",
            ],
            "systemctl",
        )
        if res.returncode != 0:
            raise ControlUnavailableError("systemctl failed", res.stderr.strip())

        needle = search.strip().lower() if search else None
        services: list[ServiceInfo] = []
        for line in res.stdout.splitlines():
            parts = line.strip().split(None, 4)
            if len(parts) < 4:
                continue
            unit, load_state, active_state, sub_state = parts[:4]
            description = parts[4] if len(parts) > 4 else ""
            if needle and needle not in unit.lower() and needle not in description.lower():
                continue
            services.append(
                ServiceInfo(
                    unit=unit,
                    load_state=load_state,
                    active_state=active_state,
                    sub_state=sub_state,
                    description=description,
                )
            )
        return services

    def manage_service(self, unit: str, action: str) -> ActionResult:
        if not self._allow_service_mutations:
            raise ControlForbiddenError("Service mutations are disabled by policy")
        if action not in {"start", "stop", "restart", "reload"}:
            raise ControlError(f"Unsupported service action: {action}")

        clean_unit = validate_unit_name(unit)
        check_unit_allowlist(clean_unit, self._allowed_units)

        res = self._run_cmd(["systemctl", action, "--", clean_unit], "systemctl")
        if res.returncode != 0:
            stderr = res.stderr.strip()
            if "not found" in stderr.lower() or "not loaded" in stderr.lower():
                raise ControlNotFoundError(f"Service '{clean_unit}' not found", stderr)
            if "access denied" in stderr.lower() or "interactive authentication" in stderr.lower():
                raise ControlForbiddenError(
                    f"Insufficient permissions to {action} '{clean_unit}'", stderr
                )
            raise ControlError(f"systemctl {action} failed for '{clean_unit}'", stderr)

        return ActionResult(
            status="ok",
            target=clean_unit,
            action=action,
            detail=f"Executed systemctl {action} {clean_unit}",
        )

    def get_logs(
        self,
        *,
        unit: str | None = None,
        priority: str | None = None,
        lines: int = 100,
        since: str | None = None,
    ) -> list[JournalEntry]:
        clean_unit, clean_priority, clean_lines, clean_since = validate_journal_filters(
            unit=unit, priority=priority, lines=lines, since=since
        )
        cmd = ["journalctl", "--no-pager", "-o", "json", "-n", str(clean_lines)]
        if clean_unit:
            cmd.extend(["-u", clean_unit])
        if clean_priority:
            cmd.extend(["-p", clean_priority])
        if clean_since:
            cmd.append(f"--since={clean_since}")

        res = self._run_cmd(cmd, "journalctl")
        if res.returncode != 0:
            raise ControlUnavailableError("journalctl failed", res.stderr.strip())

        entries: list[JournalEntry] = []
        for raw_line in res.stdout.splitlines():
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            prio_code = str(obj.get("PRIORITY", "6"))
            entries.append(
                JournalEntry(
                    timestamp=_format_journal_ts(obj.get("__REALTIME_TIMESTAMP")),
                    unit=str(
                        obj.get("_SYSTEMD_UNIT")
                        or obj.get("SYSLOG_IDENTIFIER")
                        or "kernel"
                    ),
                    priority=_PRIORITY_NAMES.get(prio_code, prio_code),
                    message=_decode_journal_message(obj.get("MESSAGE")),
                )
            )
        return entries

    def list_containers(self) -> list[ContainerInfo]:
        res = self._run_cmd(
            ["docker", "ps", "-a", "--format", "{{json .}}"],
            "docker",
        )
        if res.returncode != 0:
            raise ControlUnavailableError(
                "Docker daemon unavailable", res.stderr.strip()
            )

        containers: list[ContainerInfo] = []
        for line in res.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            containers.append(
                ContainerInfo(
                    id=str(item.get("ID", "")),
                    name=str(item.get("Names", "")),
                    image=str(item.get("Image", "")),
                    status=str(item.get("Status", "")),
                    state=str(item.get("State", "")),
                    ports=str(item.get("Ports", "")),
                )
            )
        return containers

    def manage_container(self, container_id: str, action: str) -> ActionResult:
        """Start, stop, or restart a Docker container without invoking a shell."""
        if not self._allow_container_mutations:
            raise ControlForbiddenError("Container mutations are disabled by policy")
        if action not in {"start", "stop", "restart"}:
            raise ControlError(f"Unsupported container action: {action}")

        clean_id = validate_container_id(container_id)
        res = self._run_cmd(["docker", action, clean_id], "docker")
        if res.returncode != 0:
            _raise_docker_error(f"docker {action}", clean_id, res, fallback_exc=ControlError)

        return ActionResult(
            status="ok",
            target=clean_id,
            action=action,
            detail=f"Executed docker {action} {clean_id}",
        )

    def get_container_logs(
        self, container_id: str, tail: int = 100
    ) -> ContainerLogsResponse:
        """Fetch recent stdout/stderr log lines from a Docker container."""
        tail = max(1, min(500, tail))
        clean_id = validate_container_id(container_id)
        res = self._run_cmd(
            ["docker", "logs", "--tail", str(tail), "--timestamps", clean_id],
            "docker",
        )
        if res.returncode != 0:
            _raise_docker_error(
                "docker logs", clean_id, res, fallback_exc=ControlUnavailableError
            )

        lines = [
            line
            for stream in (res.stdout, res.stderr)
            for line in stream.splitlines()
            if line.strip()
        ]
        return ContainerLogsResponse(container_id=clean_id, lines=lines)
