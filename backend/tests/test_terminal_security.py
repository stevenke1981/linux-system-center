from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import pytest

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.main import create_app
from app.security.auth import TerminalTicketStore


def _make_app(
    *,
    api_token: str = "super-secret-token",
    clock_box: list[float] | None = None,
    ttl: float = 30.0,
) -> TestClient:
    settings = Settings(
        provider_mode="mock",
        terminal_mode="mock",
        api_token=api_token,
        allowed_origins=("http://localhost:8000",),
        terminal_allowed_shells=("/bin/bash", "/bin/sh"),
        terminal_ticket_ttl_seconds=ttl,
    )
    store = TerminalTicketStore(
        ttl_seconds=ttl,
        clock_fn=(lambda: clock_box[0]) if clock_box is not None else None,
    )
    app = create_app(
        settings=settings,
        provider=MockLinuxProvider(),
        ticket_store=store,
    )
    return TestClient(app)


def test_ticket_requires_valid_bearer_token_and_server_config() -> None:
    unconfigured = _make_app(api_token="")
    assert unconfigured.post("/api/v1/terminal/tickets", json={}).status_code == 503

    client = _make_app()
    assert client.post("/api/v1/terminal/tickets", json={}).status_code == 401
    assert (
        client.post(
            "/api/v1/terminal/tickets",
            json={},
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )

    ok = client.post(
        "/api/v1/terminal/tickets",
        json={"shell": "/bin/sh", "cols": 100, "rows": 30},
        headers={"Authorization": "Bearer super-secret-token"},
    )
    assert ok.status_code == 200
    assert ok.json()["ticket"]


def test_shell_whitelist_rejects_disallowed_executable() -> None:
    client = _make_app()
    resp = client.post(
        "/api/v1/terminal/tickets",
        json={"shell": "/usr/bin/python3"},
        headers={"Authorization": "Bearer super-secret-token"},
    )
    assert resp.status_code == 400


def test_ticket_is_single_use_and_respects_ttl() -> None:
    now = [1000.0]
    client = _make_app(clock_box=now, ttl=10.0)
    headers = {"Authorization": "Bearer super-secret-token"}

    ticket1 = client.post("/api/v1/terminal/tickets", json={}, headers=headers).json()["ticket"]
    with client.websocket_connect(f"/ws/v1/terminal?ticket={ticket1}") as ws:
        assert ws.receive_json()["type"] == "ready"

    with client.websocket_connect(f"/ws/v1/terminal?ticket={ticket1}") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008

    ticket2 = client.post("/api/v1/terminal/tickets", json={}, headers=headers).json()["ticket"]
    now[0] += 11.0
    with client.websocket_connect(f"/ws/v1/terminal?ticket={ticket2}") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008


def test_origin_check_blocks_cross_site_websocket() -> None:
    client = _make_app()
    ticket = client.post(
        "/api/v1/terminal/tickets",
        json={},
        headers={"Authorization": "Bearer super-secret-token"},
    ).json()["ticket"]

    with client.websocket_connect(
        f"/ws/v1/terminal?ticket={ticket}",
        headers={"Origin": "https://evil.example.com"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008
