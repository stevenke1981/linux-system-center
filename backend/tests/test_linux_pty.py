import asyncio
import os
import sys
import pytest

from app.terminal.linux_pty import LinuxPtySession


@pytest.mark.skipif(sys.platform == "win32", reason="Native PTY requires POSIX/Linux")
def test_native_linux_pty_resize_env_isolation_and_cleanup(monkeypatch) -> None:
    monkeypatch.setenv("API_TOKEN", "do-not-leak-me-12345")

    async def _run() -> None:
        session = LinuxPtySession(shell="/bin/sh", cols=80, rows=24)
        await session.start()
        assert session.pid is not None
        assert session.is_alive

        try:
            await session.resize(cols=111, rows=33)
            # Use printf split marker so PTY input echo never prematurely matches output marker
            await session.write(
                "stty size; echo TOKEN_CHECK=$API_TOKEN; printf 'DONE_%s\n' MARKER\n"
            )

            output = ""
            deadline = asyncio.get_running_loop().time() + 3.0
            while asyncio.get_running_loop().time() < deadline:
                chunk = await asyncio.wait_for(session.read(), timeout=1.5)
                if chunk is None:
                    break
                output += chunk
                if "DONE_MARKER" in output:
                    break

            assert "33 111" in output
            assert "do-not-leak-me-12345" not in output
            assert "TOKEN_CHECK=" in output
        finally:
            await session.close()

        assert not session.is_alive
        assert session.exit_code is not None
        with pytest.raises(ProcessLookupError):
            os.kill(session.pid, 0)

    asyncio.run(_run())


@pytest.mark.skipif(sys.platform == "win32", reason="Native PTY requires POSIX/Linux")
def test_native_linux_pty_high_output_backpressure_no_data_loss() -> None:
    async def _run() -> None:
        session = LinuxPtySession(shell="/bin/sh", cols=80, rows=24)
        session._queue = asyncio.Queue(maxsize=2)
        await session.start()
        try:
            await session.write("seq 1 500; printf 'BACKPRESSURE_%s\n' END\n")
            output = ""
            deadline = asyncio.get_running_loop().time() + 5.0
            while asyncio.get_running_loop().time() < deadline:
                chunk = await asyncio.wait_for(session.read(), timeout=2.0)
                if chunk is None:
                    break
                output += chunk
                if "BACKPRESSURE_END" in output:
                    break
            assert "1" in output
            assert "500" in output
            assert "BACKPRESSURE_END" in output
        finally:
            await session.close()

    asyncio.run(_run())
