from __future__ import annotations

import asyncio
import codecs
import errno
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from typing import Any

from app.terminal.base import TerminalSession, TerminalUnavailableError

try:
    import fcntl
    import pty
    import termios
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]


def _build_sanitized_env() -> dict[str, str]:
    """Build a minimal environment for child shells without leaking server secrets."""
    return {
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "PATH": os.getenv(
            "PATH",
            "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        ),
        "HOME": os.getenv("HOME", "/tmp"),
        "USER": os.getenv("USER", "linux"),
        "LANG": os.getenv("LANG", "C.UTF-8"),
        "LC_ALL": os.getenv("LC_ALL", "C.UTF-8"),
    }


def _attach_controlling_tty() -> None:
    """Run in child after setsid() and dup2(slave_fd, 0) to attach controlling TTY."""
    if fcntl is not None and termios is not None:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class LinuxPtySession(TerminalSession):
    """Native Linux PTY session with lossless backpressure, resize, and safe teardown."""

    def __init__(self, shell: str = "/bin/bash", cols: int = 80, rows: int = 24) -> None:
        if sys.platform == "win32" or pty is None or fcntl is None or termios is None:
            raise TerminalUnavailableError("Native PTY is only supported on POSIX/Linux")
        self._shell = shell
        self._cols = cols
        self._rows = rows
        self._master_fd: int | None = None
        self._proc: subprocess.Popen[Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=256)
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._reader_registered = False
        self._eof_sent = False
        self._closed = False
        self._close_completed = False
        self._fd_lock = threading.Lock()
        self._write_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def exit_code(self) -> int | None:
        if self._proc is None:
            return None
        return self._proc.poll()

    @property
    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and not self._closed

    def _set_winsize_fd(self, fd: int, cols: int, rows: int) -> None:
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)

    def _push_eof(self) -> None:
        if self._eof_sent:
            return
        self._eof_sent = True
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            self._queue.put_nowait(None)

    def _unregister_reader(self) -> None:
        if self._reader_registered and self._loop is not None and self._master_fd is not None:
            try:
                self._loop.remove_reader(self._master_fd)
            except (ValueError, RuntimeError):
                pass
            self._reader_registered = False

    def _register_reader(self) -> None:
        if (
            not self._reader_registered
            and not self._closed
            and not self._eof_sent
            and self._loop is not None
            and self._master_fd is not None
        ):
            self._loop.add_reader(self._master_fd, self._on_master_readable)
            self._reader_registered = True

    def _on_master_readable(self) -> None:
        if self._master_fd is None or self._closed:
            self._unregister_reader()
            return
        if self._queue.full():
            # Pause reading BEFORE os.read() so kernel PTY buffer retains bytes without loss.
            self._unregister_reader()
            return
        try:
            data = os.read(self._master_fd, 4096)
        except BlockingIOError:
            return
        except OSError as exc:
            if exc.errno in (errno.EIO, errno.EBADF):
                self._unregister_reader()
                self._push_eof()
                return
            self._unregister_reader()
            self._push_eof()
            return

        if not data:
            self._unregister_reader()
            self._push_eof()
            return

        self._queue.put_nowait(data)
        if self._queue.full():
            self._unregister_reader()

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        master_fd, slave_fd = pty.openpty()
        try:
            self._set_winsize_fd(slave_fd, self._cols, self._rows)
            self._proc = subprocess.Popen(
                [self._shell],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
                close_fds=True,
                preexec_fn=_attach_controlling_tty,
                env=_build_sanitized_env(),
            )
        except Exception:
            os.close(master_fd)
            raise
        finally:
            os.close(slave_fd)

        os.set_blocking(master_fd, False)
        self._master_fd = master_fd
        self._register_reader()

    async def read(self) -> str | None:
        chunk = await self._queue.get()
        if not self._reader_registered and not self._eof_sent and not self._closed:
            self._register_reader()
        if chunk is None:
            tail = self._decoder.decode(b"", final=True)
            return tail if tail else None
        return self._decoder.decode(chunk, final=False)

    async def write(self, data: str) -> None:
        if self._closed or self._master_fd is None or not data:
            return
        payload = data.encode("utf-8")

        def _write_all() -> None:
            deadline = time.monotonic() + 2.0
            view = memoryview(payload)
            written = 0
            while written < len(view):
                with self._fd_lock:
                    if self._closed or self._master_fd is None:
                        return
                    fd = self._master_fd
                    try:
                        _, writable, _ = select.select([], [fd], [], 0.05)
                    except (OSError, ValueError):
                        return
                    if writable:
                        try:
                            n = os.write(fd, view[written:])
                        except BlockingIOError:
                            n = 0
                        except OSError as exc:
                            if exc.errno in (errno.EIO, errno.EBADF, errno.EPIPE):
                                return
                            raise
                        else:
                            if n <= 0:
                                return
                            written += n
                            continue
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out writing to PTY master")

        async with self._write_lock:
            await asyncio.to_thread(_write_all)

    async def resize(self, cols: int, rows: int) -> None:
        self._cols = cols
        self._rows = rows
        if self._closed or self._master_fd is None:
            return
        try:
            self._set_winsize_fd(self._master_fd, cols, rows)
        except OSError:
            return
        if self._proc is not None and self._proc.poll() is None:
            sigwinch = getattr(signal, "SIGWINCH", None)
            if sigwinch is not None and hasattr(os, "killpg"):
                try:
                    os.killpg(self._proc.pid, sigwinch)
                except OSError:
                    pass

    def _terminate_process_group(self) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is not None:
            return

        pgid = self._proc.pid
        for sig_name, timeout in (
            ("SIGHUP", 0.5),
            ("SIGTERM", 0.5),
            ("SIGKILL", 1.0),
        ):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                break
            except OSError:
                try:
                    self._proc.terminate()
                except OSError:
                    break
            try:
                self._proc.wait(timeout=timeout)
                return
            except subprocess.TimeoutExpired:
                continue

        if self._proc.poll() is None:
            try:
                self._proc.kill()
                self._proc.wait(timeout=1.0)
            except (subprocess.TimeoutExpired, OSError):
                pass

    async def close(self) -> None:
        self._closed = True
        self._unregister_reader()
        async with self._close_lock:
            if self._close_completed:
                return
            try:
                def _close_fd_locked() -> None:
                    with self._fd_lock:
                        if self._master_fd is not None:
                            fd = self._master_fd
                            self._master_fd = None
                            try:
                                os.close(fd)
                            except OSError:
                                pass

                await asyncio.to_thread(_close_fd_locked)
                await asyncio.to_thread(self._terminate_process_group)
            finally:
                self._close_completed = True
                self._push_eof()
