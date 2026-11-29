import json
import os
import subprocess
from fastapi.testclient import TestClient

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.control.linux_control import LinuxControlProvider
from app.control.mock_control import MockControlProvider
from app.main import create_app


def _make_control_client(
    *,
    allowed_units: tuple[str, ...] = (),
    control_provider=None,
) -> TestClient:
    settings = Settings(
        provider_mode="mock",
        terminal_mode="mock",
        control_mode="mock",
        api_token="ctrl-secret",
        control_allowed_units=allowed_units,
    )
    app = create_app(
        settings=settings,
        provider=MockLinuxProvider(),
        control_provider=control_provider
        or MockControlProvider(allowed_units=allowed_units),
    )
    return TestClient(app)


def test_control_endpoints_require_bearer_auth() -> None:
    client = _make_control_client()
    assert client.get("/api/v1/control/processes").status_code == 401
    assert client.get("/api/v1/control/services").status_code == 401
    assert client.get("/api/v1/control/logs").status_code == 401
    assert client.get("/api/v1/control/containers").status_code == 401


def test_process_listing_and_protected_pid_blocking() -> None:
    client = _make_control_client()
    headers = {"Authorization": "Bearer ctrl-secret"}

    procs = client.get("/api/v1/control/processes?search=nginx", headers=headers)
    assert procs.status_code == 200
    assert any(p["name"] == "nginx" for p in procs.json())

    assert (
        client.post(
            "/api/v1/control/processes/1/signal",
            json={"signal": "SIGTERM"},
            headers=headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/control/processes/{os.getpid()}/signal",
            json={"signal": "SIGTERM"},
            headers=headers,
        ).status_code
        == 403
    )

    ok = client.post(
        "/api/v1/control/processes/412/signal",
        json={"signal": "SIGTERM"},
        headers=headers,
    )
    assert ok.status_code == 200


def test_service_flag_injection_and_allowlist_enforcement() -> None:
    client = _make_control_client(allowed_units=("nginx.service",))
    headers = {"Authorization": "Bearer ctrl-secret"}

    bad = client.post(
        "/api/v1/control/services/-help/action",
        json={"action": "restart"},
        headers=headers,
    )
    assert bad.status_code == 400

    denied = client.post(
        "/api/v1/control/services/ssh.service/action",
        json={"action": "stop"},
        headers=headers,
    )
    assert denied.status_code == 403

    allowed = client.post(
        "/api/v1/control/services/nginx.service/action",
        json={"action": "restart"},
        headers=headers,
    )
    assert allowed.status_code == 200


def test_linux_control_journal_binary_message_and_docker_missing() -> None:
    def fake_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "docker":
            raise FileNotFoundError("docker not found")
        if cmd[0] == "journalctl":
            line = json.dumps(
                {
                    "__REALTIME_TIMESTAMP": "1732840000000000",
                    "_SYSTEMD_UNIT": "nginx.service",
                    "PRIORITY": "6",
                    "MESSAGE": [72, 101, 108, 108, 111],
                }
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=line + "\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    provider = LinuxControlProvider(runner=fake_runner)
    client = _make_control_client(control_provider=provider)
    headers = {"Authorization": "Bearer ctrl-secret"}

    bad_since = client.get(
        "/api/v1/control/logs?since=1 hour ago; rm -rf /",
        headers=headers,
    )
    assert bad_since.status_code == 400

    logs = client.get(
        "/api/v1/control/logs?unit=nginx.service&priority=info&lines=10",
        headers=headers,
    )
    assert logs.status_code == 200
    assert logs.json()[0]["message"] == "Hello"

    docker_resp = client.get("/api/v1/control/containers", headers=headers)
    assert docker_resp.status_code == 503
    assert docker_resp.json()["error"]["code"] == "CONTROL_UNAVAILABLE"
