import time
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import pytest

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.main import create_app


def _build_client(
    *,
    max_sessions: int = 2,
    idle_timeout: float = 5.0,
    max_input_bytes: int = 256,
) -> tuple[TestClient, object]:
    settings = Settings(
        provider_mode="mock",
        terminal_mode="mock",
        api_token="test-token",
        terminal_max_sessions=max_sessions,
        terminal_idle_timeout_seconds=idle_timeout,
        terminal_max_input_bytes=max_input_bytes,
    )
    app = create_app(settings=settings, provider=MockLinuxProvider())
    return TestClient(app), app


def _issue_ticket(client: TestClient) -> str:
    resp = client.post(
        "/api/v1/terminal/tickets",
        json={"cols": 80, "rows": 24},
        headers={"Authorization": "Bearer test-token"},
    )
    assert resp.status_code == 200
    return resp.json()["ticket"]


def test_interactive_input_resize_and_exit_lifecycle() -> None:
    client, app = _build_client()
    ticket = _issue_ticket(client)

    with client.websocket_connect(f"/ws/v1/terminal?ticket={ticket}") as ws:
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["type"] == "output"

        ws.send_json({"type": "resize", "cols": 9999, "rows": 2})
        err = ws.receive_json()
        assert err["type"] == "error"
        assert err["code"] == "INVALID_RESIZE"

        ws.send_json({"type": "resize", "cols": 120, "rows": 40})
        ws.send_json({"type": "input", "data": "stty size\r"})
        collected = ""
        for _ in range(25):
            frame = ws.receive_json()
            if frame["type"] == "output":
                collected += frame["data"]
                if "40 120" in collected:
                    break
        assert "40 120" in collected

        ws.send_json({"type": "input", "data": "exit\r"})
        exit_frame = None
        for _ in range(20):
            frame = ws.receive_json()
            if frame["type"] == "exit":
                exit_frame = frame
                break
        assert exit_frame is not None
        assert exit_frame["reason"] == "process_exited"
        assert exit_frame["code"] == 0

    assert app.state.terminal_manager.active_count == 0


def test_idle_timeout_ignores_ping_and_closes_4000() -> None:
    client, app = _build_client(idle_timeout=0.35)
    ticket = _issue_ticket(client)

    with client.websocket_connect(f"/ws/v1/terminal?ticket={ticket}") as ws:
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["type"] == "output"

        time.sleep(0.15)
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"

        exit_frame = ws.receive_json()
        assert exit_frame["type"] == "exit"
        assert exit_frame["reason"] == "idle_timeout"

        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 4000

    assert app.state.terminal_manager.active_count == 0


def test_quota_limit_and_oversized_payload_protection() -> None:
    client, app = _build_client(max_sessions=1, max_input_bytes=128)
    t1 = _issue_ticket(client)
    t2 = _issue_ticket(client)

    with client.websocket_connect(f"/ws/v1/terminal?ticket={t1}") as ws1:
        assert ws1.receive_json()["type"] == "ready"
        assert ws1.receive_json()["type"] == "output"

        with client.websocket_connect(f"/ws/v1/terminal?ticket={t2}") as ws2:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws2.receive_json()
            assert exc_info.value.code == 1013

        ws1.send_json({"type": "input", "data": "A" * 300})
        err = ws1.receive_json()
        assert err["type"] == "error"
        assert err["code"] == "PAYLOAD_TOO_LARGE"
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws1.receive_json()
        assert exc_info.value.code == 1009

    assert app.state.terminal_manager.active_count == 0
