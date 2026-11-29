from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
import threading
import time

from fastapi.testclient import TestClient
import pytest
import redis.exceptions
from starlette.websockets import WebSocketDisconnect

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.main import create_app
from app.schemas.telemetry import SystemOverview
from app.security.audit import AuditLogStore
from app.security.auth import RedisTicketStore
from app.terminal.base import TerminalSession


class _BrokenRedisClient:
    def set(self, key: str, value: str, px: int) -> bool:
        raise redis.exceptions.ConnectionError("Simulated Redis connection refused")

    def getdel(self, key: str) -> str | None:
        raise redis.exceptions.TimeoutError("Simulated Redis read timeout")


class _SlowMemoryRedisClient:
    def __init__(self, delay_sec: float = 0.12) -> None:
        self._delay = delay_sec
        self._data: dict[str, str] = {}

    def set(self, key: str, value: str, px: int) -> bool:
        time.sleep(self._delay)
        self._data[key] = value
        return True

    def getdel(self, key: str) -> str | None:
        time.sleep(self._delay)
        return self._data.pop(key, None)


class _TimeoutWriteSession(TerminalSession):
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._closed = False

    @property
    def pid(self) -> int | None:
        return 4242

    @property
    def exit_code(self) -> int | None:
        return 0 if self._closed else None

    @property
    def is_alive(self) -> bool:
        return not self._closed

    async def start(self) -> None:
        await self._queue.put("mock ready\r\n")

    async def read(self) -> str | None:
        return await self._queue.get()

    async def write(self, data: str) -> None:
        raise self._exc

    async def resize(self, cols: int, rows: int) -> None:
        return None

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            await self._queue.put(None)


def test_non_ascii_bearer_token_returns_401_and_audits() -> None:
    settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        file_manager_mode="mock",
        api_token="ascii-secret-token",
    )
    app = create_app(settings=settings, provider=MockLinuxProvider())

    # Send raw non-ASCII bytes (0x80-0xFF) via ASGI scope headers, matching Latin-1 HTTP header decoding.
    async def _send_raw_non_ascii() -> tuple[int, bytes]:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/control/capabilities",
            "raw_path": b"/api/v1/control/capabilities",
            "query_string": b"",
            "headers": [(b"authorization", b"Bearer \xff\xfe\xe9secret")],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8000),
        }
        status_code = 0
        body_chunks: list[bytes] = []
        received = False

        async def receive() -> dict[str, object]:
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message: dict[str, object]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])  # type: ignore[arg-type]
            elif message["type"] == "http.response.body":
                body_chunks.append(bytes(message.get("body", b"")))  # type: ignore[arg-type]

        await app(scope, receive, send)
        return status_code, b"".join(body_chunks)

    status_code, raw_body = asyncio.run(_send_raw_non_ascii())
    assert status_code == 401
    assert b"Invalid Bearer token" in raw_body

    # Also test when server API_TOKEN itself contains non-ASCII characters
    unicode_app = create_app(
        settings=Settings(
            provider_mode="mock",
            control_mode="mock",
            terminal_mode="mock",
            api_token="tökén-中文",
        ),
        provider=MockLinuxProvider(),
    )
    client = TestClient(unicode_app)
    resp = client.get(
        "/api/v1/control/capabilities",
        headers={"Authorization": "Bearer wrong-ascii"},
    )
    assert resp.status_code == 401

    events = app.state.audit_store.list_events(limit=10, category="auth")
    assert any(
        e.action == "bearer_verify" and e.status == "denied" and e.detail == "Invalid Bearer token"
        for e in events
    )


def test_require_telemetry_auth_gates_ws_and_enforces_ticket_scope() -> None:
    settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        api_token="telemetry-ws-secret",
        require_telemetry_auth=True,
        allowed_origins=("http://localhost:8000",),
    )
    app = create_app(settings=settings, provider=MockLinuxProvider())
    client = TestClient(app)
    headers = {"Authorization": "Bearer telemetry-ws-secret"}

    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["require_telemetry_auth"] is True

    # Unauthenticated WS without Origin or with allowed Origin must be rejected (1008)
    for ws_headers in ({}, {"Origin": "http://localhost:8000"}):
        with client.websocket_connect("/ws/v1/telemetry?interval=1", headers=ws_headers) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == 1008

    # Invalid ticket must be rejected (1008)
    with client.websocket_connect("/ws/v1/telemetry?interval=1&ticket=bad-ticket") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008

    # Telemetry ticket endpoint requires Bearer token
    assert client.post("/api/v1/telemetry/tickets").status_code == 401
    ticket_resp = client.post("/api/v1/telemetry/tickets", headers=headers)
    assert ticket_resp.status_code == 200
    telemetry_ticket = ticket_resp.json()["ticket"]

    # Cross-scope isolation: telemetry ticket must NOT work on /ws/v1/terminal
    with client.websocket_connect(f"/ws/v1/terminal?ticket={telemetry_ticket}") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008

    # Cross-scope isolation: terminal ticket must NOT work on /ws/v1/telemetry
    term_ticket = client.post(
        "/api/v1/terminal/tickets", json={}, headers=headers
    ).json()["ticket"]
    with client.websocket_connect(f"/ws/v1/telemetry?interval=1&ticket={term_ticket}") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008

    # Valid telemetry ticket connects and streams, and is single-use
    ticket2 = client.post("/api/v1/telemetry/tickets", headers=headers).json()["ticket"]
    with client.websocket_connect(
        f"/ws/v1/telemetry?interval=1&ticket={ticket2}",
        headers={"Origin": "http://localhost:8000"},
    ) as ws:
        frame = SystemOverview.model_validate(ws.receive_json())
        assert frame.host.hostname == "mock-linux-node"

    with client.websocket_connect(f"/ws/v1/telemetry?interval=1&ticket={ticket2}") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008

    # Non-browser Bearer header on WS also works when valid and rejects when wrong
    with client.websocket_connect(
        "/ws/v1/telemetry?interval=1",
        headers={"Authorization": "Bearer wrong-token"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008

    with client.websocket_connect("/ws/v1/telemetry?interval=1", headers=headers) as ws:
        frame = SystemOverview.model_validate(ws.receive_json())
        assert frame.host.hostname == "mock-linux-node"


def test_redis_ticket_store_errors_return_503_or_1011_and_offload_off_loop() -> None:
    broken_store = RedisTicketStore(redis_client=_BrokenRedisClient())
    settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        api_token="redis-test-token",
        require_telemetry_auth=True,
    )
    app = create_app(
        settings=settings,
        provider=MockLinuxProvider(),
        ticket_store=broken_store,
    )
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Authorization": "Bearer redis-test-token"}

    term_ticket_resp = client.post("/api/v1/terminal/tickets", json={}, headers=headers)
    assert term_ticket_resp.status_code == 503
    assert term_ticket_resp.json()["error"]["code"] == "TICKET_STORE_UNAVAILABLE"

    telem_ticket_resp = client.post("/api/v1/telemetry/tickets", headers=headers)
    assert telem_ticket_resp.status_code == 503
    assert telem_ticket_resp.json()["error"]["code"] == "TICKET_STORE_UNAVAILABLE"

    with client.websocket_connect("/ws/v1/terminal?ticket=abc") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1011

    with client.websocket_connect("/ws/v1/telemetry?interval=1&ticket=abc") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1011

    # Verify issue_ticket_async / consume_ticket_async do not block the asyncio event loop
    from app.security.auth import consume_ticket_async, issue_ticket_async

    slow_store = RedisTicketStore(redis_client=_SlowMemoryRedisClient(delay_sec=0.15))

    async def _check_non_blocking() -> None:
        ticks = 0

        async def _ticker() -> None:
            nonlocal ticks
            for _ in range(5):
                await asyncio.sleep(0.02)
                ticks += 1

        ticker_task = asyncio.create_task(_ticker())
        token, _ = await issue_ticket_async(
            slow_store,
            shell="/bin/bash",
            cols=80,
            rows=24,
            client_ip="127.0.0.1",
        )
        await ticker_task
        assert ticks == 5
        payload = await consume_ticket_async(slow_store, token)
        assert payload is not None
        assert payload.shell == "/bin/bash"

    asyncio.run(_check_non_blocking())


def test_audit_store_record_async_runs_file_io_in_worker_thread(tmp_path: Path) -> None:
    audit_path = tmp_path / "nested" / "audit.jsonl"
    store = AuditLogStore(max_entries=50, log_path=str(audit_path))

    seen_threads: list[int] = []
    orig_record = store.record

    def _wrapped_record(**kwargs):
        seen_threads.append(threading.get_ident())
        return orig_record(**kwargs)

    store.record = _wrapped_record  # type: ignore[method-assign]

    async def _exercise() -> int:
        main_tid = threading.get_ident()
        await store.record_async(
            category="terminal",
            action="session_created",
            target="abc123",
            status="ok",
            client_ip="127.0.0.1",
        )
        return main_tid

    main_tid = asyncio.run(_exercise())
    assert seen_threads and seen_threads[0] != main_tid
    assert audit_path.is_file()
    lines = audit_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert '"session_created"' in lines[0]


def test_ws_terminal_handles_write_timeout_and_oserror_cleanly() -> None:
    for exc in (TimeoutError("PTY write timed out"), OSError("Broken pipe")):
        settings = Settings(
            provider_mode="mock",
            control_mode="mock",
            terminal_mode="mock",
            api_token="ws-err-token",
        )
        app = create_app(
            settings=settings,
            provider=MockLinuxProvider(),
            session_factory=lambda s, c, r, _e=exc: _TimeoutWriteSession(_e),
        )
        client = TestClient(app, raise_server_exceptions=False)
        headers = {"Authorization": "Bearer ws-err-token"}
        ticket = client.post("/api/v1/terminal/tickets", json={}, headers=headers).json()["ticket"]

        with client.websocket_connect(f"/ws/v1/terminal?ticket={ticket}") as ws:
            assert ws.receive_json()["type"] == "ready"
            assert ws.receive_json()["type"] == "output"
            ws.send_json({"type": "input", "data": "echo hi\r"})
            if isinstance(exc, TimeoutError):
                err = ws.receive_json()
                assert err["type"] == "error"
                assert err["code"] == "PTY_WRITE_TIMEOUT"
                with pytest.raises(WebSocketDisconnect) as exc_info:
                    ws.receive_json()
                assert exc_info.value.code == 1011
            else:
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()

        assert app.state.terminal_manager.active_count == 0


def test_linux_pty_close_handles_timeout_expired_and_pushes_eof(monkeypatch) -> None:
    import app.terminal.linux_pty as linux_pty_mod

    monkeypatch.setattr(linux_pty_mod.sys, "platform", "linux")
    monkeypatch.setattr(linux_pty_mod, "pty", object())
    monkeypatch.setattr(linux_pty_mod, "fcntl", object())
    monkeypatch.setattr(linux_pty_mod, "termios", object())

    class _StubbornProc:
        pid = 999999

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            raise subprocess.TimeoutExpired(cmd=["/bin/sh"], timeout=timeout or 1.0)

    session = linux_pty_mod.LinuxPtySession(shell="/bin/sh", cols=80, rows=24)
    session._proc = _StubbornProc()  # type: ignore[assignment]
    monkeypatch.setattr(linux_pty_mod.signal, "SIGHUP", 1, raising=False)
    monkeypatch.setattr(linux_pty_mod.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(
        linux_pty_mod.os,
        "killpg",
        lambda pgid, sig: (_ for _ in ()).throw(PermissionError("denied")),
        raising=False,
    )

    async def _run() -> str | None:
        await session.close()
        return await asyncio.wait_for(session.read(), timeout=1.0)

    assert asyncio.run(_run()) is None


def test_linux_pty_write_and_close_never_race_on_master_fd(monkeypatch) -> None:
    import app.terminal.linux_pty as linux_pty_mod

    monkeypatch.setattr(linux_pty_mod.sys, "platform", "linux")
    monkeypatch.setattr(linux_pty_mod, "pty", object())
    monkeypatch.setattr(linux_pty_mod, "fcntl", object())
    monkeypatch.setattr(linux_pty_mod, "termios", object())

    session = linux_pty_mod.LinuxPtySession(shell="/bin/sh", cols=80, rows=24)
    session._master_fd = 999

    fd_open = True
    write_while_closed = False
    in_select = threading.Event()
    proceed_select = threading.Event()

    def fake_select(r, w, x, timeout=None):
        in_select.set()
        proceed_select.wait(timeout=1.0)
        return ([], w, [])

    def fake_write(fd: int, data) -> int:
        nonlocal write_while_closed
        if not fd_open or fd != 999:
            write_while_closed = True
            raise OSError(9, "Bad file descriptor")
        return 1  # partial write so loop iterates multiple times

    def fake_close(fd: int) -> None:
        nonlocal fd_open
        fd_open = False

    monkeypatch.setattr(linux_pty_mod.select, "select", fake_select)
    monkeypatch.setattr(linux_pty_mod.os, "write", fake_write)
    monkeypatch.setattr(linux_pty_mod.os, "close", fake_close)

    async def _run() -> None:
        write_task = asyncio.create_task(session.write("hello world"))
        await asyncio.to_thread(in_select.wait, 1.0)
        close_task = asyncio.create_task(session.close())
        await asyncio.sleep(0.02)
        # While select is inside _fd_lock, close() must wait instead of closing fd prematurely.
        assert fd_open is True
        proceed_select.set()
        await asyncio.gather(write_task, close_task)

    asyncio.run(_run())
    assert fd_open is False
    assert write_while_closed is False


def test_fetch_vendor_assets_sh_enforces_pinned_sha256_hashes() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    sh_text = (repo_root / "scripts" / "fetch-vendor-assets.sh").read_text(encoding="utf-8")
    assert "\r\n" not in sh_text
    assert "fetch-vendor-assets.py" in sh_text
    for expected_hash in (
        "b38076762f7363bc9e912b68b8e034826798db5df26bb61f000ec2e7a3137bc7",
        "1f991ac3b4b283ebf96e60ae23a00a52765dd3a2e46fa6fdda9f1aab032f7495",
        "ba8e6985669488981ccf40c0cefe3aba80722cb6c92de7ad628b0bd717faf2b6",
        "bdaefa370b1bfc42ee88d46fe6072400902a4d4b2d45cd93438dda9b23c97089",
    ):
        assert expected_hash in sh_text

