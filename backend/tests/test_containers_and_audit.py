from __future__ import annotations

import base64
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.control.base import (
    ControlError,
    ControlUnavailableError,
    SystemControlProvider,
)
from app.control.linux_control import LinuxControlProvider
from app.control.mock_control import MockControlProvider
from app.files.mock_files import MockFileProvider
from app.main import create_app
from app.schemas.control import ContainerInfo, JournalEntry, ProcessInfo, ServiceInfo
from app.security.audit import AuditLogStore


class _MinimalControlProvider(SystemControlProvider):
    def list_processes(self, limit: int = 50, search: str | None = None) -> list[ProcessInfo]:
        return []

    def signal_process(self, pid: int, sig_name: str):
        raise ControlUnavailableError("unused")

    def list_services(self, search: str | None = None) -> list[ServiceInfo]:
        return []

    def manage_service(self, unit: str, action: str):
        raise ControlUnavailableError("unused")

    def get_logs(self, *, unit=None, priority=None, lines: int = 100, since=None) -> list[JournalEntry]:
        return []

    def list_containers(self) -> list[ContainerInfo]:
        return []


def _make_client(
    *,
    settings: Settings | None = None,
    control_provider: SystemControlProvider | None = None,
    audit_store: AuditLogStore | None = None,
) -> tuple[TestClient, object]:
    resolved_settings = settings or Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        file_manager_mode="mock",
        api_token="audit-secret",
    )
    app = create_app(
        settings=resolved_settings,
        provider=MockLinuxProvider(),
        control_provider=control_provider
        or MockControlProvider(
            allow_process_kill=resolved_settings.control_allow_process_kill,
            allow_service_mutations=resolved_settings.control_allow_service_mutations,
            allowed_units=resolved_settings.control_allowed_units,
            allow_container_mutations=resolved_settings.control_allow_container_mutations,
        ),
        file_provider=MockFileProvider(
            roots=resolved_settings.file_manager_roots,
            allow_mutations=resolved_settings.control_allow_file_mutations,
        ),
        audit_store=audit_store,
    )
    return TestClient(app), app


def _headers(token: str = "audit-secret") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_base_control_provider_concrete_container_defaults() -> None:
    minimal = _MinimalControlProvider()
    with pytest.raises(ControlUnavailableError):
        minimal.manage_container("caddy-proxy", "start")
    with pytest.raises(ControlUnavailableError):
        minimal.get_container_logs("caddy-proxy", tail=10)


def test_mock_container_lifecycle_logs_and_validation() -> None:
    client, _ = _make_client()
    headers = _headers()

    stop_resp = client.post(
        "/api/v1/control/containers/caddy-proxy/action",
        json={"action": "stop"},
        headers=headers,
    )
    assert stop_resp.status_code == 200
    assert stop_resp.json()["status"] == "ok"
    assert stop_resp.json()["action"] == "stop"

    containers = client.get("/api/v1/control/containers", headers=headers).json()
    caddy = next(c for c in containers if c["name"] == "caddy-proxy")
    assert caddy["state"] == "exited"
    assert "Exited" in caddy["status"]

    start_resp = client.post(
        "/api/v1/control/containers/c8a1f29b4e10/action",
        json={"action": "start"},
        headers=headers,
    )
    assert start_resp.status_code == 200
    containers_after_start = client.get(
        "/api/v1/control/containers", headers=headers
    ).json()
    caddy_after = next(c for c in containers_after_start if c["id"] == "c8a1f29b4e10")
    assert caddy_after["state"] == "running"

    restart_resp = client.post(
        "/api/v1/control/containers/redis-cache/action",
        json={"action": "restart"},
        headers=headers,
    )
    assert restart_resp.status_code == 200
    assert restart_resp.json()["action"] == "restart"

    logs_resp = client.get(
        "/api/v1/control/containers/caddy-proxy/logs?tail=2", headers=headers
    )
    assert logs_resp.status_code == 200
    logs_body = logs_resp.json()
    assert logs_body["container_id"] == "caddy-proxy"
    assert len(logs_body["lines"]) == 2
    assert any("action 'start'" in line for line in logs_body["lines"])

    # Invalid container IDs -> 400 (HTTP single-segment) & ControlError (direct '../foo')
    for bad_id in ("-bad", "foo..bar"):
        bad_action = client.post(
            f"/api/v1/control/containers/{bad_id}/action",
            json={"action": "start"},
            headers=headers,
        )
        assert bad_action.status_code == 400
        assert bad_action.json()["error"]["code"] == "CONTROL_ERROR"

        bad_logs = client.get(
            f"/api/v1/control/containers/{bad_id}/logs", headers=headers
        )
        assert bad_logs.status_code == 400
        assert bad_logs.json()["error"]["code"] == "CONTROL_ERROR"

    mock_ctrl = MockControlProvider()
    with pytest.raises(ControlError):
        mock_ctrl.manage_container("../foo", "start")
    with pytest.raises(ControlError):
        mock_ctrl.get_container_logs("../foo")

    # Missing container -> 404
    missing_action = client.post(
        "/api/v1/control/containers/nonexistent-box/action",
        json={"action": "start"},
        headers=headers,
    )
    assert missing_action.status_code == 404
    assert missing_action.json()["error"]["code"] == "CONTROL_NOT_FOUND"

    missing_logs = client.get(
        "/api/v1/control/containers/nonexistent-box/logs", headers=headers
    )
    assert missing_logs.status_code == 404
    assert missing_logs.json()["error"]["code"] == "CONTROL_NOT_FOUND"

    # Disabled container mutations -> 403 (read/logs remain allowed)
    ro_settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        file_manager_mode="mock",
        api_token="audit-secret",
        control_allow_container_mutations=False,
    )
    ro_client, _ = _make_client(settings=ro_settings)
    forbidden = ro_client.post(
        "/api/v1/control/containers/caddy-proxy/action",
        json={"action": "stop"},
        headers=headers,
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "CONTROL_FORBIDDEN"
    assert (
        ro_client.get(
            "/api/v1/control/containers/caddy-proxy/logs", headers=headers
        ).status_code
        == 200
    )


def test_linux_control_provider_docker_commands_and_error_mappings() -> None:
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[:2] in (["docker", "start"], ["docker", "stop"], ["docker", "restart"]):
            target = cmd[2]
            if target == "missing-ct":
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="Error response from daemon: No such container: missing-ct"
                )
            if target == "denied-ct":
                return subprocess.CompletedProcess(
                    cmd,
                    1,
                    stdout="",
                    stderr="permission denied while trying to connect to the Docker daemon socket",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout=target + "\n", stderr="")

        if cmd[:2] == ["docker", "logs"]:
            target = cmd[-1]
            if target == "missing-ct":
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="Error: No such container: missing-ct"
                )
            if target == "denied-ct":
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="Got permission denied trying to read logs"
                )
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="2026-11-30T00:00:01Z stdout line 1\n",
                stderr="2026-11-30T00:00:02Z stderr line 2\n",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    linux_ctrl = LinuxControlProvider(runner=fake_runner)
    client, _ = _make_client(control_provider=linux_ctrl)
    headers = _headers()

    for action in ("start", "stop", "restart"):
        resp = client.post(
            f"/api/v1/control/containers/web-app/action",
            json={"action": action},
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json()["action"] == action

    assert ["docker", "start", "web-app"] in calls
    assert ["docker", "stop", "web-app"] in calls
    assert ["docker", "restart", "web-app"] in calls

    logs_resp = client.get(
        "/api/v1/control/containers/web-app/logs?tail=25", headers=headers
    )
    assert logs_resp.status_code == 200
    assert ["docker", "logs", "--tail", "25", "--timestamps", "web-app"] in calls
    assert logs_resp.json()["lines"] == [
        "2026-11-30T00:00:01Z stdout line 1",
        "2026-11-30T00:00:02Z stderr line 2",
    ]

    assert (
        client.post(
            "/api/v1/control/containers/missing-ct/action",
            json={"action": "start"},
            headers=headers,
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/api/v1/control/containers/missing-ct/logs", headers=headers
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/control/containers/denied-ct/action",
            json={"action": "stop"},
            headers=headers,
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/v1/control/containers/denied-ct/logs", headers=headers
        ).status_code
        == 403
    )

    with pytest.raises(ControlError):
        linux_ctrl.manage_container("../foo", "start")

    def missing_docker_runner(
        cmd: list[str], timeout: float
    ) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("docker binary not found")

    unavailable_client, _ = _make_client(
        control_provider=LinuxControlProvider(runner=missing_docker_runner)
    )
    assert (
        unavailable_client.post(
            "/api/v1/control/containers/web-app/action",
            json={"action": "start"},
            headers=headers,
        ).status_code
        == 503
    )
    assert (
        unavailable_client.get(
            "/api/v1/control/containers/web-app/logs", headers=headers
        ).status_code
        == 503
    )


def test_capabilities_endpoint_returns_accurate_runtime_policy() -> None:
    settings = Settings(
        provider_mode="mock",
        control_mode="linux",
        terminal_mode="mock",
        file_manager_mode="mock",
        api_token="audit-secret",
        control_allow_process_kill=False,
        control_allow_service_mutations=True,
        control_allowed_units=("nginx.service", "redis.service"),
        control_allow_container_mutations=False,
        control_allow_file_mutations=False,
        file_manager_roots=("/etc", "/opt"),
        terminal_default_shell="/bin/sh",
        terminal_allowed_shells=("/bin/sh", "/bin/bash"),
        terminal_max_sessions=7,
    )
    client, _ = _make_client(settings=settings)
    assert client.get("/api/v1/control/capabilities").status_code == 401

    resp = client.get("/api/v1/control/capabilities", headers=_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert data == {
        "version": "2.0.0",
        "provider_mode": "mock",
        "control_mode": "linux",
        "terminal_mode": "mock",
        "file_manager_mode": "mock",
        "ticket_store": "memory",
        "allow_process_kill": False,
        "allow_service_mutations": True,
        "allowed_units": ["nginx.service", "redis.service"],
        "allow_container_mutations": False,
        "allow_file_mutations": False,
        "file_manager_roots": ["/etc", "/opt"],
        "terminal_default_shell": "/bin/sh",
        "terminal_allowed_shells": ["/bin/sh", "/bin/bash"],
        "terminal_max_sessions": 7,
    }


def test_audit_log_records_auth_control_and_file_events_with_filtering(
    tmp_path: Path,
) -> None:
    audit_file = tmp_path / "audit.jsonl"
    settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        file_manager_mode="mock",
        api_token="audit-secret",
        control_allowed_units=("nginx.service",),
        audit_log_path=str(audit_file),
    )
    audit_store = AuditLogStore(max_entries=100, log_path=str(audit_file))
    client, _ = _make_client(settings=settings, audit_store=audit_store)
    headers = _headers()

    assert client.get("/api/v1/control/audit").status_code == 401
    assert (
        client.get(
            "/api/v1/files/roots", headers=_headers("bad-token")
        ).status_code
        == 401
    )

    assert (
        client.post(
            "/api/v1/control/services/nginx.service/action",
            json={"action": "restart"},
            headers=headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/control/services/ssh.service/action",
            json={"action": "stop"},
            headers=headers,
        ).status_code
        == 403
    )

    assert (
        client.post(
            "/api/v1/control/processes/412/signal",
            json={"signal": "SIGTERM"},
            headers=headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/control/processes/1/signal",
            json={"signal": "SIGKILL"},
            headers=headers,
        ).status_code
        == 403
    )

    assert (
        client.post(
            "/api/v1/control/containers/caddy-proxy/action",
            json={"action": "restart"},
            headers=headers,
        ).status_code
        == 200
    )

    assert (
        client.post(
            "/api/v1/files/write",
            json={"path": "/tmp/audited.txt", "content": "ok"},
            headers=headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/files/upload",
            json={
                "path": "/tmp/up.txt",
                "content_base64": base64.b64encode(b"data").decode("ascii"),
            },
            headers=headers,
        ).status_code
        == 200
    )
    assert (
        client.get("/api/v1/files/read?path=/etc/../root", headers=headers).status_code
        == 403
    )
    assert (
        client.delete("/api/v1/files?path=/etc", headers=headers).status_code
        == 403
    )

    all_events = client.get("/api/v1/control/audit?limit=50", headers=headers).json()
    assert len(all_events) >= 10
    # Newest-first ordering: last file delete denial should come before first auth denial
    actions = [(e["category"], e["action"], e["status"]) for e in all_events]
    assert ("file", "delete", "denied") == actions[0]

    auth_events = client.get(
        "/api/v1/control/audit?category=auth", headers=headers
    ).json()
    assert len(auth_events) == 2
    assert all(
        e["category"] == "auth"
        and e["action"] == "bearer_verify"
        and e["status"] == "denied"
        for e in auth_events
    )

    svc_events = client.get(
        "/api/v1/control/audit?category=service", headers=headers
    ).json()
    assert {(e["target"], e["status"]) for e in svc_events} == {
        ("nginx.service", "ok"),
        ("ssh.service", "denied"),
    }

    proc_events = client.get(
        "/api/v1/control/audit?category=process", headers=headers
    ).json()
    assert {(e["target"], e["status"]) for e in proc_events} == {
        ("412", "ok"),
        ("1", "denied"),
    }

    ct_events = client.get(
        "/api/v1/control/audit?category=container", headers=headers
    ).json()
    assert ct_events[0]["target"] == "caddy-proxy"
    assert ct_events[0]["status"] == "ok"

    file_events = client.get(
        "/api/v1/control/audit?category=file", headers=headers
    ).json()
    assert {e["action"] for e in file_events} >= {"write", "upload", "delete"}

    limited = client.get("/api/v1/control/audit?limit=2", headers=headers).json()
    assert len(limited) == 2
    assert audit_file.is_file()
    assert len(audit_file.read_text(encoding="utf-8").splitlines()) == len(all_events)
