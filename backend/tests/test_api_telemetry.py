import time
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import pytest

from app.collectors.base import TelemetryProvider
from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.main import create_app
from app.schemas.telemetry import SystemOverview


class FailingProvider(TelemetryProvider):
    provider_name = "failing"

    def get_overview(self) -> SystemOverview:
        raise OSError("Permission denied reading /proc/meminfo")

    def get_disks(self, include_virtual: bool = False):
        raise RuntimeError("Disk probe failed")

    def get_network(self):
        raise OSError("Network probe failed")


def _client_mock() -> TestClient:
    app = create_app(settings=Settings(provider_mode="mock"), provider=MockLinuxProvider())
    return TestClient(app)


def test_health_and_overview_contract() -> None:
    client = _client_mock()
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["provider"] == "mock"

    resp = client.get("/api/v1/system/overview")
    assert resp.status_code == 200
    parsed = SystemOverview.model_validate(resp.json())
    assert 0.0 <= parsed.cpu.usage_percent <= 100.0
    assert 0.0 <= parsed.memory.usage_percent <= 100.0


def test_disks_endpoint_virtual_flag() -> None:
    client = _client_mock()
    default_disks = client.get("/api/v1/system/disks").json()
    assert all(d["fstype"] != "tmpfs" for d in default_disks)

    all_disks = client.get("/api/v1/system/disks?include_virtual=true").json()
    assert any(d["fstype"] == "tmpfs" for d in all_disks)


def test_websocket_telemetry_stream_and_validation() -> None:
    client = _client_mock()
    start = time.monotonic()
    with client.websocket_connect("/ws/v1/telemetry?interval=1") as ws:
        msg1 = SystemOverview.model_validate(ws.receive_json())
        msg2 = SystemOverview.model_validate(ws.receive_json())
    elapsed = time.monotonic() - start
    assert elapsed < 2.5
    assert msg1.host.hostname == "mock-linux-node"
    assert msg2.host.hostname == "mock-linux-node"

    for bad_interval in ("0.1", "999", "abc", "nan"):
        with client.websocket_connect(f"/ws/v1/telemetry?interval={bad_interval}") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == 1008


def test_collector_failure_returns_503_without_traceback() -> None:
    app = create_app(settings=Settings(provider_mode="mock"), provider=FailingProvider())
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.get("/api/v1/system/overview")
    assert resp.status_code == 503
    body = resp.json()
    assert body["error"]["code"] == "COLLECTOR_UNAVAILABLE"
    assert "Traceback" not in resp.text

    resp_disks = client.get("/api/v1/system/disks")
    assert resp_disks.status_code == 503
    assert resp_disks.json()["error"]["code"] == "COLLECTOR_UNAVAILABLE"
