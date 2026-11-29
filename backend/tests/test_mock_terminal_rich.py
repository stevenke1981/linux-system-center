from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import pytest

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.main import create_app
from app.security.audit import AuditLogStore
from app.terminal.base import TerminalQuotaExceededError
from app.terminal.manager import TerminalSessionManager
from app.terminal.mock_terminal import MockTerminalSession


async def _run_cmd(session: MockTerminalSession, cmd: str) -> str:
    await session.write(cmd + "\r")
    chunk = await asyncio.wait_for(session.read(), timeout=2.0)
    assert chunk is not None
    return chunk


def test_mock_terminal_rich_commands_and_vfs_lifecycle() -> None:
    async def _exercise() -> None:
        session = MockTerminalSession(shell="/bin/bash", cols=80, rows=24)
        await session.start()
        banner = await asyncio.wait_for(session.read(), timeout=2.0)
        assert banner is not None
        assert "Mock Shell" in banner
        assert session.is_alive is True
        assert session.pid is not None

        uname_out = await _run_cmd(session, "uname -a")
        assert "Linux mock-linux-node 6.8.0-45-generic x86_64 GNU/Linux" in uname_out

        stty_initial = await _run_cmd(session, "stty size")
        assert "24 80" in stty_initial
        await session.resize(cols=132, rows=42)
        stty_resized = await _run_cmd(session, "stty size")
        assert "42 132" in stty_resized

        pwd_home = await _run_cmd(session, "pwd")
        assert "/home/admin" in pwd_home

        ls_home = await _run_cmd(session, "ls")
        assert "README.txt" in ls_home
        assert "notes.md" in ls_home
        assert ".bashrc" not in ls_home

        ls_all = await _run_cmd(session, "ls -la")
        assert ".bashrc" in ls_all
        assert ".bash_history" in ls_all

        cd_etc = await _run_cmd(session, "cd /etc")
        assert "/etc$" in cd_etc
        assert "/etc" in await _run_cmd(session, "pwd")

        cat_host = await _run_cmd(session, "cat /etc/hostname")
        assert "mock-linux-node" in cat_host

        await _run_cmd(session, "mkdir -p /tmp/demo/nested")
        await _run_cmd(session, "cd /tmp/demo/nested")
        assert "/tmp/demo/nested" in await _run_cmd(session, "pwd")

        await _run_cmd(session, "touch notes.log")
        assert "notes.log" in await _run_cmd(session, "ls")
        await _run_cmd(session, "rm notes.log")
        assert "No such file" in await _run_cmd(session, "cat notes.log")

        rm_dir_err = await _run_cmd(session, "rm /tmp/demo")
        assert "Is a directory" in rm_dir_err
        await _run_cmd(session, "rm -rf /tmp/demo")
        # Deleting cwd resets back to HOME
        assert "/home/admin" in await _run_cmd(session, "pwd")

        free_out = await _run_cmd(session, "free -h")
        assert "Mem:" in free_out and "Swap:" in free_out

        df_out = await _run_cmd(session, "df -h")
        assert "/dev/nvme0n1p2" in df_out and "/mnt/data" in df_out

        ps_short = await _run_cmd(session, "ps")
        assert "PID TTY" in ps_short and "bash" in ps_short

        ps_out = await _run_cmd(session, "ps aux")
        assert "/sbin/init" in ps_out and "uvicorn" in ps_out

        help_out = await _run_cmd(session, "help")
        assert "Mock Linux Shell built-in commands:" in help_out
        assert "stty size" in help_out

        clear_out = await _run_cmd(session, "clear")
        assert "\x1b[2J\x1b[H" in clear_out

        await session.write("exit\r")
        logout_chunk = await asyncio.wait_for(session.read(), timeout=2.0)
        eof_marker = await asyncio.wait_for(session.read(), timeout=2.0)
        assert logout_chunk is not None and "logout" in logout_chunk
        assert eof_marker is None
        assert session.is_alive is False
        assert session.exit_code == 0

    asyncio.run(_exercise())


def test_mock_terminal_history_arrows_and_ctrl_l() -> None:
    async def _exercise() -> None:
        session = MockTerminalSession(shell="/bin/bash", cols=80, rows=24)
        await session.start()
        assert await asyncio.wait_for(session.read(), timeout=2.0) is not None

        await _run_cmd(session, "uname -a")
        await _run_cmd(session, "pwd")

        # Up arrow recalls most recent command ('pwd')
        await session.write("\x1b[A")
        up1 = await asyncio.wait_for(session.read(), timeout=2.0)
        assert up1 is not None and "\r\x1b[K" in up1 and up1.endswith("pwd")

        # Second Up arrow recalls 'uname -a'
        await session.write("\x1b[A")
        up2 = await asyncio.wait_for(session.read(), timeout=2.0)
        assert up2 is not None and up2.endswith("uname -a")

        # Down arrow moves back to 'pwd', Enter executes it
        await session.write("\x1b[B")
        down1 = await asyncio.wait_for(session.read(), timeout=2.0)
        assert down1 is not None and down1.endswith("pwd")

        exec_recalled = await _run_cmd(session, "")
        assert "/home/admin" in exec_recalled

        # Ctrl+L clears screen while preserving current typed buffer
        await session.write("ec")
        _ = await asyncio.wait_for(session.read(), timeout=2.0)
        await session.write("\x0c")
        cleared = await asyncio.wait_for(session.read(), timeout=2.0)
        assert cleared is not None
        assert "\x1b[2J\x1b[H" in cleared
        assert cleared.endswith("ec")

        echo_res = await _run_cmd(session, "ho ctrl-l-ok")
        assert "ctrl-l-ok" in echo_res

        await session.close()

    asyncio.run(_exercise())


def test_terminal_session_manager_and_ws_audit_trail() -> None:
    async def _exercise_manager() -> None:
        audit_store = AuditLogStore(max_entries=50)
        settings = Settings(
            provider_mode="mock",
            terminal_mode="mock",
            control_mode="mock",
            terminal_max_sessions=1,
        )
        manager = TerminalSessionManager(settings=settings, audit_store=audit_store)

        managed = await manager.create_session(
            shell="/bin/bash", cols=80, rows=24, client_ip="10.0.0.10"
        )
        with pytest.raises(TerminalQuotaExceededError):
            await manager.create_session(
                shell="/bin/bash", cols=80, rows=24, client_ip="10.0.0.11"
            )
        closed = await manager.close_session(managed.session_id, reason="test_done")
        assert closed is True

        events = audit_store.list_events(limit=10, category="terminal")
        actions = [(e.action, e.status, e.target) for e in events]
        assert ("session_closed", "ok", managed.session_id) in actions
        assert ("session_rejected_quota", "denied", "/bin/bash") in actions
        assert ("session_created", "ok", managed.session_id) in actions

    asyncio.run(_exercise_manager())

    # End-to-end audit check via HTTP/WS routes
    settings = Settings(
        provider_mode="mock",
        terminal_mode="mock",
        control_mode="mock",
        api_token="term-audit-token",
        allowed_origins=("http://localhost:8000",),
    )
    app = create_app(settings=settings, provider=MockLinuxProvider())
    headers = {"Authorization": "Bearer term-audit-token"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws/v1/terminal?ticket=invalid-ticket") as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == 1008

        ticket = client.post(
            "/api/v1/terminal/tickets",
            json={"shell": "/bin/bash", "cols": 80, "rows": 24},
            headers=headers,
        ).json()["ticket"]

        with client.websocket_connect(
            f"/ws/v1/terminal?ticket={ticket}",
            headers={"Origin": "http://localhost:8000"},
        ) as ws:
            ready = ws.receive_json()
            session_id = ready["session_id"]
            assert (
                client.delete(
                    f"/api/v1/terminal/sessions/{session_id}", headers=headers
                ).status_code
                == 200
            )

        term_audit = client.get(
            "/api/v1/control/audit?category=terminal", headers=headers
        ).json()
        recorded_actions = {(e["action"], e["status"]) for e in term_audit}
        assert ("ws_ticket_rejected", "denied") in recorded_actions
        assert ("session_created", "ok") in recorded_actions
        assert ("terminate", "ok") in recorded_actions
        assert ("session_closed", "ok") in recorded_actions
