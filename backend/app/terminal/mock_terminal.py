from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import posixpath
import re
import shlex
from typing import Callable

from app.terminal.base import TerminalSession


@dataclass
class _VfsNode:
    """In-memory virtual POSIX filesystem entry."""

    is_dir: bool
    content: str = ""
    owner: str = "admin"
    group: str = "admin"
    mode: str = ""
    mtime: str = "Nov 30 00:00"

    def __post_init__(self) -> None:
        if not self.mode:
            self.mode = "drwxr-xr-x" if self.is_dir else "-rw-r--r--"


_SUPPORTED_COMMANDS: tuple[str, ...] = (
    "cat",
    "cd",
    "clear",
    "date",
    "df",
    "echo",
    "env",
    "exit",
    "free",
    "grep",
    "head",
    "help",
    "history",
    "hostname",
    "id",
    "ls",
    "mkdir",
    "ps",
    "pwd",
    "rm",
    "ss",
    "stty",
    "tail",
    "touch",
    "uname",
    "uptime",
    "wc",
    "whoami",
)


def _build_initial_fs() -> dict[str, _VfsNode]:
    """Create the initial simulated Linux filesystem tree."""
    return {
        "/": _VfsNode(is_dir=True, owner="root", group="root"),
        "/home": _VfsNode(is_dir=True, owner="root", group="root"),
        "/home/admin": _VfsNode(is_dir=True),
        "/home/admin/.bashrc": _VfsNode(
            is_dir=False,
            content=(
                "# ~/.bashrc: executed by bash(1) for non-login shells.\n"
                "export PS1='admin@linux-center:\\w$ '\n"
                "alias ll='ls -la'\n"
            ),
        ),
        "/home/admin/.bash_history": _VfsNode(
            is_dir=False,
            mode="-rw-------",
            content="uname -a\nls -la\nss -tulnp\n",
        ),
        "/home/admin/README.txt": _VfsNode(
            is_dir=False,
            content=(
                "Web Linux System Center v2.0 - Interactive Mock Shell\n"
                "Host: mock-linux-node (Ubuntu 24.04.1 LTS, Kernel 6.8.0-45-generic)\n"
                "Type 'help' to list built-in commands.\n"
            ),
        ),
        "/home/admin/notes.md": _VfsNode(
            is_dir=False,
            content=(
                "# Operations Checklist\n"
                "- Verify nginx.service status\n"
                "- Inspect /var/log/syslog for warnings\n"
                "- Monitor listening ports via ss -tulnp\n"
            ),
        ),
        "/etc": _VfsNode(is_dir=True, owner="root", group="root"),
        "/etc/hostname": _VfsNode(
            is_dir=False, owner="root", group="root", content="mock-linux-node\n"
        ),
        "/etc/hosts": _VfsNode(
            is_dir=False,
            owner="root",
            group="root",
            content=(
                "127.0.0.1\tlocalhost\n"
                "127.0.1.1\tmock-linux-node\n"
                "::1\t\tlocalhost ip6-localhost ip6-loopback\n"
            ),
        ),
        "/etc/os-release": _VfsNode(
            is_dir=False,
            owner="root",
            group="root",
            content=(
                'PRETTY_NAME="Ubuntu 24.04.1 LTS"\n'
                'NAME="Ubuntu"\n'
                'VERSION_ID="24.04"\n'
                'VERSION="24.04.1 LTS (Noble Numbat)"\n'
                "ID=ubuntu\n"
                "ID_LIKE=debian\n"
            ),
        ),
        "/etc/nginx": _VfsNode(is_dir=True, owner="root", group="root"),
        "/etc/nginx/nginx.conf": _VfsNode(
            is_dir=False,
            owner="root",
            group="root",
            content=(
                "user www-data;\n"
                "worker_processes auto;\n"
                "events {\n"
                "    worker_connections 1024;\n"
                "}\n"
                "http {\n"
                "    server {\n"
                "        listen 80 default_server;\n"
                "        server_name mock-linux-node;\n"
                "    }\n"
                "}\n"
            ),
        ),
        "/var": _VfsNode(is_dir=True, owner="root", group="root"),
        "/var/log": _VfsNode(is_dir=True, owner="root", group="adm"),
        "/var/log/syslog": _VfsNode(
            is_dir=False,
            owner="syslog",
            group="adm",
            mode="-rw-r-----",
            content=(
                "2026-11-30T00:01:02Z mock-linux-node systemd[1]: Started nginx.service - A high performance web server.\n"
                "2026-11-30T00:02:15Z mock-linux-node kernel: [   12.408120] eth0: Link is Up - 1Gbps/Full\n"
                "2026-11-30T00:03:40Z mock-linux-node dockerd[1204]: Container caddy-proxy health status: healthy\n"
                "2026-11-30T00:05:11Z mock-linux-node postgres[889]: database system is ready to accept connections\n"
                "2026-11-30T00:07:29Z mock-linux-node nginx[412]: GET /api/v1/health 200 OK (1.2ms)\n"
                "2026-11-30T00:09:44Z mock-linux-node sshd[950]: warning: Failed password for invalid user test from 192.168.1.44\n"
            ),
        ),
        "/var/log/auth.log": _VfsNode(
            is_dir=False,
            owner="syslog",
            group="adm",
            mode="-rw-r-----",
            content=(
                "2026-11-30T00:04:10Z mock-linux-node sshd[910]: Accepted publickey for admin from 10.0.0.15 port 50214 ssh2\n"
                "2026-11-30T00:09:44Z mock-linux-node sshd[950]: Failed password for invalid user test from 192.168.1.44 port 51204 ssh2\n"
            ),
        ),
        "/var/log/nginx": _VfsNode(is_dir=True, owner="www-data", group="adm"),
        "/var/log/nginx/access.log": _VfsNode(
            is_dir=False,
            owner="www-data",
            group="adm",
            content=(
                '127.0.0.1 - - [30/Nov/2026:00:07:29 +0000] "GET /api/v1/health HTTP/1.1" 200 15\n'
                '10.0.0.15 - - [30/Nov/2026:00:08:12 +0000] "GET /api/v1/system/overview HTTP/1.1" 200 1420\n'
            ),
        ),
        "/tmp": _VfsNode(
            is_dir=True, owner="root", group="root", mode="drwxrwxrwt"
        ),
        "/opt": _VfsNode(is_dir=True, owner="root", group="root"),
        "/opt/linux-system-center": _VfsNode(is_dir=True),
        "/opt/linux-system-center/config.env": _VfsNode(
            is_dir=False,
            content="PROVIDER_MODE=mock\nCONTROL_MODE=mock\nTERMINAL_MODE=mock\n",
        ),
    }


def _split_pipeline(command: str) -> list[str]:
    """Split a command line on unquoted pipe characters."""
    stages: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False

    for ch in command:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\" and not in_single:
            buf.append(ch)
            escaped = True
        elif ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
        elif ch == "|" and not in_single and not in_double:
            stages.append("".join(buf).strip())
            buf.clear()
        else:
            buf.append(ch)

    stages.append("".join(buf).strip())
    return [s for s in stages if s]


def _tokenize(stage: str) -> list[str]:
    """Split a command stage using POSIX shell rules with graceful fallback."""
    try:
        return shlex.split(stage)
    except ValueError:
        return stage.split()


def _to_crlf(text: str) -> str:
    """Normalize LF line endings into terminal CRLF sequences."""
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


class MockTerminalSession(TerminalSession):
    """Cross-platform simulated Linux shell with virtual FS and ANSI line editing."""

    PROMPT = "admin@linux-center:~$ "
    HOME = "/home/admin"
    USER = "admin"
    HOSTNAME = "mock-linux-node"

    def __init__(self, shell: str = "/bin/bash", cols: int = 80, rows: int = 24) -> None:
        self._shell = shell
        self._cols = cols
        self._rows = rows
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._buffer = ""
        self._cursor = 0
        self._esc_buf = ""
        self._last_was_cr = False
        self._alive = False
        self._exit_code: int | None = None
        self._closed = False
        self._cwd = self.HOME
        self._prev_cwd = self.HOME
        self._history: list[str] = []
        self._history_idx: int | None = None
        self._history_draft = ""
        self._fs: dict[str, _VfsNode] = _build_initial_fs()

    def _prompt(self) -> str:
        return f"\x1b[1;32madmin@linux-center:{self._cwd}$ \x1b[0m"

    @property
    def pid(self) -> int | None:
        return 4242 if self._alive else None

    @property
    def exit_code(self) -> int | None:
        return self._exit_code

    @property
    def is_alive(self) -> bool:
        return self._alive and not self._closed

    async def start(self) -> None:
        self._alive = True
        await self._queue.put(
            f"Linux System Center Mock Shell ({self._shell}) [{self._cols}x{self._rows}]\r\n"
            f"Type 'help' for available commands.\r\n"
            f"{self._prompt()}"
        )

    async def read(self) -> str | None:
        return await self._queue.get()

    def _reset_history_nav(self) -> None:
        self._history_idx = None
        self._history_draft = ""

    def _replace_line(self, new_buf: str, out: list[str]) -> None:
        self._buffer = new_buf
        self._cursor = len(new_buf)
        out.append(f"\r\x1b[K{self._prompt()}{self._buffer}")

    def _handle_escape(self, seq: str, out: list[str]) -> None:
        if seq in ("\x1b[A", "\x1bOA"):
            if not self._history:
                return
            if self._history_idx is None:
                self._history_draft = self._buffer
                self._history_idx = len(self._history) - 1
            elif self._history_idx > 0:
                self._history_idx -= 1
            self._replace_line(self._history[self._history_idx], out)
        elif seq in ("\x1b[B", "\x1bOB"):
            if self._history_idx is None:
                return
            if self._history_idx < len(self._history) - 1:
                self._history_idx += 1
                self._replace_line(self._history[self._history_idx], out)
            else:
                self._history_idx = None
                self._replace_line(self._history_draft, out)
        elif seq in ("\x1b[D", "\x1bOD"):
            if self._cursor > 0:
                self._cursor -= 1
                out.append("\x1b[D")
        elif seq in ("\x1b[C", "\x1bOC"):
            if self._cursor < len(self._buffer):
                self._cursor += 1
                out.append("\x1b[C")
        elif seq in ("\x1b[H", "\x1b[1~", "\x1bOH"):
            if self._cursor > 0:
                out.append(f"\x1b[{self._cursor}D")
                self._cursor = 0
        elif seq in ("\x1b[F", "\x1b[4~", "\x1bOF"):
            delta = len(self._buffer) - self._cursor
            if delta > 0:
                out.append(f"\x1b[{delta}C")
                self._cursor = len(self._buffer)
        elif seq == "\x1b[3~":
            self._reset_history_nav()
            if self._cursor < len(self._buffer):
                tail = self._buffer[self._cursor + 1 :]
                self._buffer = self._buffer[: self._cursor] + tail
                out.append(f"{tail} \x1b[{len(tail) + 1}D")

    def _resolve_path(self, raw_path: str) -> str:
        if raw_path == "~":
            expanded = self.HOME
        elif raw_path.startswith("~/"):
            expanded = f"{self.HOME}/{raw_path[2:]}"
        else:
            expanded = raw_path

        joined = (
            expanded
            if expanded.startswith("/")
            else posixpath.join(self._cwd, expanded)
        )
        normalized = posixpath.normpath(joined)
        if normalized.startswith("//"):
            normalized = "/" + normalized.lstrip("/")
        return normalized

    def _list_children(self, dir_path: str) -> list[tuple[str, _VfsNode]]:
        prefix = "/" if dir_path == "/" else f"{dir_path}/"
        items: list[tuple[str, _VfsNode]] = []
        for path, node in self._fs.items():
            if path == dir_path or not path.startswith(prefix):
                continue
            rel = path[len(prefix) :]
            if "/" not in rel:
                items.append((rel, node))
        items.sort(key=lambda item: item[0])
        return items

    def _complete_tab(self, out: list[str]) -> None:
        self._reset_history_nav()
        left = self._buffer[: self._cursor]
        right = self._buffer[self._cursor :]

        if " " not in left:
            matches = [c for c in _SUPPORTED_COMMANDS if c.startswith(left)]
            if len(matches) == 1:
                suffix = matches[0][len(left) :] + " "
                self._insert_text_at_cursor(suffix, right, out)
            elif len(matches) > 1:
                common = posixpath.commonprefix(matches)
                if len(common) > len(left):
                    self._insert_text_at_cursor(common[len(left) :], right, out)
                else:
                    self._show_completions(matches, out)
            return

        token = left.rsplit(" ", 1)[1]
        if "/" in token:
            dir_part, name_prefix = token.rsplit("/", 1)
            search_dir = "/" if dir_part == "" else self._resolve_path(dir_part)
        else:
            name_prefix = token
            search_dir = self._cwd

        dir_node = self._fs.get(search_dir)
        if dir_node is None or not dir_node.is_dir:
            return

        candidates = [
            (name, node)
            for name, node in self._list_children(search_dir)
            if name.startswith(name_prefix)
            and (name_prefix.startswith(".") or not name.startswith("."))
        ]
        if len(candidates) == 1:
            name, node = candidates[0]
            tail_char = "/" if node.is_dir else " "
            suffix = name[len(name_prefix) :] + tail_char
            self._insert_text_at_cursor(suffix, right, out)
        elif len(candidates) > 1:
            names = [
                f"{name}/" if node.is_dir else name for name, node in candidates
            ]
            common = posixpath.commonprefix([name for name, _ in candidates])
            if len(common) > len(name_prefix):
                self._insert_text_at_cursor(common[len(name_prefix) :], right, out)
            else:
                self._show_completions(names, out)

    def _insert_text_at_cursor(self, text: str, right: str, out: list[str]) -> None:
        if not text:
            return
        self._buffer = self._buffer[: self._cursor] + text + right
        self._cursor += len(text)
        if right:
            out.append(f"{text}{right}\x1b[{len(right)}D")
        else:
            out.append(text)

    def _show_completions(self, items: list[str], out: list[str]) -> None:
        tail = len(self._buffer) - self._cursor
        reposition = f"\x1b[{tail}D" if tail > 0 else ""
        out.append(
            f"\r\n{'  '.join(items)}\r\n{self._prompt()}{self._buffer}{reposition}"
        )

    def _redraw_clear(self, out: list[str]) -> None:
        tail = len(self._buffer) - self._cursor
        reposition = f"\x1b[{tail}D" if tail > 0 else ""
        out.append(f"\x1b[2J\x1b[H{self._prompt()}{self._buffer}{reposition}")

    async def write(self, data: str) -> None:
        if not self.is_alive:
            return

        out: list[str] = []
        for ch in data:
            if self._esc_buf:
                if self._esc_buf == "\x1b":
                    if ch in ("[", "O"):
                        self._esc_buf += ch
                        continue
                    if ch == "\x1b":
                        continue
                    self._esc_buf = ""
                    # Fall through to handle normal keystroke after lone ESC.
                elif self._esc_buf == "\x1bO":
                    seq = self._esc_buf + ch
                    self._esc_buf = ""
                    self._handle_escape(seq, out)
                    continue
                elif self._esc_buf.startswith("\x1b["):
                    self._esc_buf += ch
                    if 0x40 <= ord(ch) <= 0x7E:
                        seq = self._esc_buf
                        self._esc_buf = ""
                        self._handle_escape(seq, out)
                    elif len(self._esc_buf) > 16:
                        self._esc_buf = ""
                    continue

            if ch == "\x1b":
                self._esc_buf = "\x1b"
                self._last_was_cr = False
                continue

            if ch == "\n" and self._last_was_cr:
                self._last_was_cr = False
                continue
            self._last_was_cr = ch == "\r"

            if ch == "\x03":
                self._buffer = ""
                self._cursor = 0
                self._reset_history_nav()
                out.append(f"^C\r\n{self._prompt()}")
            elif ch == "\x04":
                if not self._buffer:
                    self._alive = False
                    self._exit_code = 0
                    out.append("\r\nlogout\r\n")
                    if out:
                        await self._queue.put("".join(out))
                    await self._queue.put(None)
                    return
                if self._cursor < len(self._buffer):
                    tail = self._buffer[self._cursor + 1 :]
                    self._buffer = self._buffer[: self._cursor] + tail
                    out.append(f"{tail} \x1b[{len(tail) + 1}D")
            elif ch == "\x0c":
                self._redraw_clear(out)
            elif ch == "\t":
                self._complete_tab(out)
            elif ch in ("\x7f", "\b"):
                self._reset_history_nav()
                if self._cursor > 0:
                    if self._cursor == len(self._buffer):
                        self._buffer = self._buffer[:-1]
                        self._cursor -= 1
                        out.append("\b \b")
                    else:
                        tail = self._buffer[self._cursor :]
                        self._buffer = self._buffer[: self._cursor - 1] + tail
                        self._cursor -= 1
                        out.append(f"\b{tail} \x1b[{len(tail) + 1}D")
            elif ch in ("\r", "\n"):
                cmd = self._buffer.strip()
                self._buffer = ""
                self._cursor = 0
                self._reset_history_nav()
                should_exit = self._run_command_line(cmd, out)
                if should_exit:
                    if out:
                        await self._queue.put("".join(out))
                    await self._queue.put(None)
                    return
            elif ord(ch) >= 32:
                self._reset_history_nav()
                right = self._buffer[self._cursor :]
                self._insert_text_at_cursor(ch, right, out)

        if out:
            await self._queue.put("".join(out))

    def _run_command_line(self, cmd: str, out: list[str]) -> bool:
        """Execute a command line and append formatted output. Returns True on exit."""
        if not cmd:
            out.append(f"\r\n{self._prompt()}")
            return False

        self._history.append(cmd)
        if cmd == "clear":
            out.append(f"\x1b[2J\x1b[H{self._prompt()}")
            return False
        if cmd == "exit" or cmd.startswith("exit "):
            self._alive = False
            self._exit_code = 0
            out.append("\r\nlogout\r\n")
            return True

        stages = _split_pipeline(cmd)
        pipe_data: str | None = None
        for stage in stages:
            tokens = _tokenize(stage)
            if not tokens:
                continue
            pipe_data = self._dispatch_stage(tokens, pipe_data)

        output = (pipe_data or "").rstrip("\r\n")
        if output:
            out.append(f"\r\n{_to_crlf(output)}\r\n{self._prompt()}")
        else:
            out.append(f"\r\n{self._prompt()}")
        return False

    def _dispatch_stage(self, tokens: list[str], stdin_text: str | None) -> str:
        name = tokens[0]
        args = tokens[1:]
        handlers: dict[str, Callable[[list[str], str | None], str]] = {
            "uname": self._cmd_uname,
            "whoami": lambda a, s: self.USER,
            "id": lambda a, s: (
                "uid=1000(admin) gid=1000(admin) groups=1000(admin),27(sudo),999(docker)"
            ),
            "hostname": lambda a, s: self.HOSTNAME,
            "pwd": lambda a, s: self._cwd,
            "stty": self._cmd_stty,
            "echo": self._cmd_echo,
            "cd": self._cmd_cd,
            "ls": self._cmd_ls,
            "cat": self._cmd_cat,
            "head": self._cmd_head,
            "tail": self._cmd_tail,
            "grep": self._cmd_grep,
            "wc": self._cmd_wc,
            "mkdir": self._cmd_mkdir,
            "touch": self._cmd_touch,
            "rm": self._cmd_rm,
            "date": lambda a, s: datetime.now(timezone.utc).strftime(
                "%a %b %d %H:%M:%S UTC %Y"
            ),
            "uptime": self._cmd_uptime,
            "free": self._cmd_free,
            "df": self._cmd_df,
            "ps": self._cmd_ps,
            "ss": self._cmd_ss,
            "env": self._cmd_env,
            "history": self._cmd_history,
            "help": self._cmd_help,
        }
        handler = handlers.get(name)
        if handler is None:
            return f"mock-bash: {name}: command not found"
        return handler(args, stdin_text)

    def _cmd_uname(self, args: list[str], _: str | None) -> str:
        if not args or args == ["-s"]:
            return "Linux"
        flags: set[str] = set()
        for arg in args:
            if arg.startswith("-") and len(arg) > 1:
                flags.update(arg[1:])
            else:
                return f"uname: extra operand '{arg}'"
        if "a" in flags:
            return "Linux mock-linux-node 6.8.0-45-generic x86_64 GNU/Linux"
        parts: list[str] = []
        if "s" in flags:
            parts.append("Linux")
        if "n" in flags:
            parts.append("mock-linux-node")
        if "r" in flags:
            parts.append("6.8.0-45-generic")
        if "v" in flags:
            parts.append("#45-Ubuntu SMP PREEMPT_DYNAMIC")
        if "m" in flags or "p" in flags or "i" in flags:
            parts.append("x86_64")
        if "o" in flags:
            parts.append("GNU/Linux")
        if not parts:
            unknown = sorted(flags)[0]
            return f"uname: invalid option -- '{unknown}'"
        return " ".join(parts)

    def _cmd_stty(self, args: list[str], _: str | None) -> str:
        if args == ["size"]:
            return f"{self._rows} {self._cols}"
        return f"speed 38400 baud; rows {self._rows}; columns {self._cols}; line = 0;"

    def _cmd_echo(self, args: list[str], _: str | None) -> str:
        env_map = self._env_dict()
        expanded: list[str] = []
        for arg in args:
            if arg.startswith("$") and len(arg) > 1:
                expanded.append(env_map.get(arg[1:], ""))
            else:
                expanded.append(arg)
        return " ".join(expanded)

    def _cmd_cd(self, args: list[str], _: str | None) -> str:
        if len(args) > 1:
            return "mock-bash: cd: too many arguments"
        raw = args[0] if args else self.HOME
        if raw == "-":
            target = self._prev_cwd
            self._prev_cwd, self._cwd = self._cwd, target
            return target
        target = self._resolve_path(raw)
        node = self._fs.get(target)
        if node is None:
            return f"mock-bash: cd: {raw}: No such file or directory"
        if not node.is_dir:
            return f"mock-bash: cd: {raw}: Not a directory"
        self._prev_cwd = self._cwd
        self._cwd = target
        return ""

    def _format_ls_long(self, name: str, node: _VfsNode) -> str:
        links = 2 if node.is_dir else 1
        size = 4096 if node.is_dir else len(node.content.encode("utf-8"))
        return (
            f"{node.mode} {links:>2} {node.owner:<7} {node.group:<6} "
            f"{size:>5} {node.mtime} {name}"
        )

    def _cmd_ls(self, args: list[str], _: str | None) -> str:
        long_fmt = False
        show_all = False
        targets: list[str] = []
        for arg in args:
            if arg.startswith("-") and len(arg) > 1:
                for flag in arg[1:]:
                    if flag == "l":
                        long_fmt = True
                    elif flag == "a":
                        show_all = True
                    elif flag in ("h", "1"):
                        continue
                    else:
                        return f"ls: invalid option -- '{flag}'"
            else:
                targets.append(arg)

        if not targets:
            targets = ["."]

        sections: list[str] = []
        multi = len(targets) > 1
        for raw in targets:
            path = self._resolve_path(raw)
            node = self._fs.get(path)
            if node is None:
                sections.append(f"ls: cannot access '{raw}': No such file or directory")
                continue
            if not node.is_dir:
                line = (
                    self._format_ls_long(raw, node)
                    if long_fmt
                    else posixpath.basename(path)
                )
                sections.append(line)
                continue

            entries: list[tuple[str, _VfsNode]] = []
            if show_all:
                parent_path = posixpath.dirname(path)
                entries.append((".", node))
                entries.append(("..", self._fs.get(parent_path, node)))
            for child_name, child_node in self._list_children(path):
                if not show_all and child_name.startswith("."):
                    continue
                entries.append((child_name, child_node))

            lines: list[str] = []
            if multi:
                lines.append(f"{raw}:")
            if long_fmt:
                lines.append(f"total {len(entries) * 4}")
                for entry_name, entry_node in entries:
                    lines.append(self._format_ls_long(entry_name, entry_node))
                sections.append("\n".join(lines))
            else:
                joined = "  ".join(entry_name for entry_name, _ in entries)
                if multi:
                    lines.append(joined)
                    sections.append("\n".join(lines))
                else:
                    sections.append(joined)
        return "\n".join(s for s in sections if s != "")

    def _read_file_arg(self, raw: str) -> tuple[str | None, str | None]:
        path = self._resolve_path(raw)
        node = self._fs.get(path)
        if node is None:
            return None, f"{raw}: No such file or directory"
        if node.is_dir:
            return None, f"{raw}: Is a directory"
        return node.content, None

    def _cmd_cat(self, args: list[str], stdin_text: str | None) -> str:
        number_lines = False
        files: list[str] = []
        for arg in args:
            if arg == "-n":
                number_lines = True
            else:
                files.append(arg)

        if not files:
            if stdin_text is None:
                return "cat: missing file operand"
            contents = [stdin_text]
        else:
            contents = []
            for raw in files:
                text, err = self._read_file_arg(raw)
                if err is not None:
                    contents.append(f"cat: {err}")
                else:
                    contents.append((text or "").rstrip("\n"))

        combined = "\n".join(contents)
        if not number_lines:
            return combined
        return "\n".join(
            f"{idx:>6}\t{line}"
            for idx, line in enumerate(combined.splitlines(), start=1)
        )

    def _slice_lines(
        self, args: list[str], stdin_text: str | None, *, from_tail: bool
    ) -> str:
        cmd_name = "tail" if from_tail else "head"
        count = 10
        files: list[str] = []
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "-n":
                if i + 1 >= len(args) or not args[i + 1].isdigit():
                    return f"{cmd_name}: option requires an integer argument -- 'n'"
                count = int(args[i + 1])
                i += 2
            elif arg.startswith("-n") and arg[2:].isdigit():
                count = int(arg[2:])
                i += 1
            elif arg.startswith("-") and len(arg) > 1 and arg[1:].isdigit():
                count = int(arg[1:])
                i += 1
            else:
                files.append(arg)
                i += 1

        def _take(text: str) -> str:
            lines = text.splitlines()
            if count <= 0:
                return ""
            selected = lines[-count:] if from_tail else lines[:count]
            return "\n".join(selected)

        if not files:
            if stdin_text is None:
                return f"{cmd_name}: missing file operand"
            return _take(stdin_text)

        outputs: list[str] = []
        multi = len(files) > 1
        for raw in files:
            text, err = self._read_file_arg(raw)
            if err is not None:
                outputs.append(f"{cmd_name}: {err}")
                continue
            sliced = _take(text or "")
            if multi:
                outputs.append(f"==> {raw} <==\n{sliced}")
            else:
                outputs.append(sliced)
        return "\n".join(outputs)

    def _cmd_head(self, args: list[str], stdin_text: str | None) -> str:
        return self._slice_lines(args, stdin_text, from_tail=False)

    def _cmd_tail(self, args: list[str], stdin_text: str | None) -> str:
        return self._slice_lines(args, stdin_text, from_tail=True)

    def _cmd_grep(self, args: list[str], stdin_text: str | None) -> str:
        ignore_case = False
        line_nums = False
        invert = False
        count_only = False
        positional: list[str] = []
        for arg in args:
            if arg.startswith("-") and len(arg) > 1:
                for flag in arg[1:]:
                    if flag == "i":
                        ignore_case = True
                    elif flag == "n":
                        line_nums = True
                    elif flag == "v":
                        invert = True
                    elif flag == "c":
                        count_only = True
                    else:
                        return f"grep: invalid option -- '{flag}'"
            else:
                positional.append(arg)

        if not positional:
            return "Usage: grep [OPTION]... PATTERN [FILE]..."

        pattern_str = positional[0]
        files = positional[1:]
        flags = re.IGNORECASE if ignore_case else 0
        try:
            regex = re.compile(pattern_str, flags)
        except re.error:
            regex = re.compile(re.escape(pattern_str), flags)

        def _search_lines(text: str, prefix: str = "") -> list[str]:
            matched: list[str] = []
            match_count = 0
            for idx, line in enumerate(text.splitlines(), start=1):
                hit = bool(regex.search(line))
                if invert:
                    hit = not hit
                if hit:
                    match_count += 1
                    if not count_only:
                        num_part = f"{idx}:" if line_nums else ""
                        matched.append(f"{prefix}{num_part}{line}")
            if count_only:
                return [f"{prefix}{match_count}"]
            return matched

        if not files:
            if stdin_text is None:
                return "grep: missing file operand"
            return "\n".join(_search_lines(stdin_text))

        results: list[str] = []
        multi = len(files) > 1
        for raw in files:
            text, err = self._read_file_arg(raw)
            if err is not None:
                results.append(f"grep: {err}")
                continue
            prefix = f"{raw}:" if multi else ""
            results.extend(_search_lines(text or "", prefix=prefix))
        return "\n".join(results)

    def _cmd_wc(self, args: list[str], stdin_text: str | None) -> str:
        lines_only = "-l" in args
        files = [a for a in args if not a.startswith("-")]
        if not files:
            if stdin_text is None:
                return "wc: missing file operand"
            lines = stdin_text.splitlines()
            if lines_only:
                return str(len(lines))
            return f"{len(lines):>7} {len(stdin_text.split()):>7} {len(stdin_text.encode('utf-8')):>7}"

        out_lines: list[str] = []
        for raw in files:
            text, err = self._read_file_arg(raw)
            if err is not None:
                out_lines.append(f"wc: {err}")
                continue
            body = text or ""
            lc = len(body.splitlines())
            if lines_only:
                out_lines.append(f"{lc} {raw}")
            else:
                out_lines.append(
                    f"{lc:>7} {len(body.split()):>7} {len(body.encode('utf-8')):>7} {raw}"
                )
        return "\n".join(out_lines)

    def _cmd_mkdir(self, args: list[str], _: str | None) -> str:
        parents = False
        targets: list[str] = []
        for arg in args:
            if arg == "-p":
                parents = True
            elif arg.startswith("-") and len(arg) > 1:
                for flag in arg[1:]:
                    if flag == "p":
                        parents = True
                    else:
                        return f"mkdir: invalid option -- '{flag}'"
            else:
                targets.append(arg)

        if not targets:
            return "mkdir: missing operand"

        errors: list[str] = []
        for raw in targets:
            target = self._resolve_path(raw)
            if parents:
                parts = [p for p in target.split("/") if p]
                curr = ""
                for part in parts:
                    curr = f"{curr}/{part}"
                    existing = self._fs.get(curr)
                    if existing is None:
                        self._fs[curr] = _VfsNode(is_dir=True)
                    elif not existing.is_dir:
                        errors.append(
                            f"mkdir: cannot create directory '{raw}': File exists"
                        )
                        break
            else:
                if target in self._fs:
                    errors.append(f"mkdir: cannot create directory '{raw}': File exists")
                    continue
                parent = posixpath.dirname(target)
                parent_node = self._fs.get(parent)
                if parent_node is None or not parent_node.is_dir:
                    errors.append(
                        f"mkdir: cannot create directory '{raw}': No such file or directory"
                    )
                    continue
                self._fs[target] = _VfsNode(is_dir=True)
        return "\n".join(errors)

    def _cmd_touch(self, args: list[str], _: str | None) -> str:
        targets = [a for a in args if not a.startswith("-")]
        if not targets:
            return "touch: missing file operand"
        errors: list[str] = []
        now_stamp = datetime.now(timezone.utc).strftime("%b %d %H:%M")
        for raw in targets:
            target = self._resolve_path(raw)
            parent = posixpath.dirname(target)
            parent_node = self._fs.get(parent)
            if parent_node is None or not parent_node.is_dir:
                errors.append(
                    f"touch: cannot touch '{raw}': No such file or directory"
                )
                continue
            existing = self._fs.get(target)
            if existing is not None:
                existing.mtime = now_stamp
            else:
                self._fs[target] = _VfsNode(is_dir=False, content="", mtime=now_stamp)
        return "\n".join(errors)

    def _cmd_rm(self, args: list[str], _: str | None) -> str:
        recursive = False
        force = False
        targets: list[str] = []
        for arg in args:
            if arg.startswith("-") and len(arg) > 1:
                for flag in arg[1:]:
                    if flag in ("r", "R"):
                        recursive = True
                    elif flag == "f":
                        force = True
                    else:
                        return f"rm: invalid option -- '{flag}'"
            else:
                targets.append(arg)

        if not targets:
            return "rm: missing operand"

        errors: list[str] = []
        for raw in targets:
            if posixpath.basename(raw.rstrip("/")) in (".", "..") or raw in (".", ".."):
                errors.append(
                    f"rm: refusing to remove '.' or '..' directory: skipping '{raw}'"
                )
                continue
            target = self._resolve_path(raw)
            if target == "/":
                errors.append("rm: it is dangerous to operate recursively on '/'")
                continue
            node = self._fs.get(target)
            if node is None:
                if not force:
                    errors.append(
                        f"rm: cannot remove '{raw}': No such file or directory"
                    )
                continue
            if node.is_dir and not recursive:
                errors.append(f"rm: cannot remove '{raw}': Is a directory")
                continue

            prefix = f"{target}/"
            to_delete = [
                path
                for path in self._fs
                if path == target or path.startswith(prefix)
            ]
            for path in to_delete:
                del self._fs[path]
            if self._cwd == target or self._cwd.startswith(prefix):
                self._cwd = self.HOME
        return "\n".join(errors)

    def _cmd_uptime(self, _: list[str], __: str | None) -> str:
        now_hms = datetime.now(timezone.utc).strftime("%H:%M:%S")
        return f" {now_hms} up 1 day,  0:00,  1 user,  load average: 0.42, 0.38, 0.31"

    def _cmd_free(self, args: list[str], _: str | None) -> str:
        human = any("h" in arg[1:] for arg in args if arg.startswith("-"))
        if human:
            return (
                "               total        used        free      shared  buff/cache   available\n"
                "Mem:            16Gi       6.0Gi       8.0Gi       128Mi       2.0Gi        10Gi\n"
                "Swap:          4.0Gi          0B       4.0Gi"
            )
        return (
            "               total        used        free      shared  buff/cache   available\n"
            "Mem:        16777216     6291456     8388608      131072     2097152    10485760\n"
            "Swap:        4194304           0     4194304"
        )

    def _cmd_df(self, args: list[str], _: str | None) -> str:
        human = any("h" in arg[1:] for arg in args if arg.startswith("-"))
        if human:
            return (
                "Filesystem      Size  Used Avail Use% Mounted on\n"
                "/dev/nvme0n1p2  477G  172G  281G  36% /\n"
                "/dev/sda1       1.9T  671G  1.2T  36% /mnt/data\n"
                "tmpfs           1.6G   12M  1.6G   1% /run"
            )
        return (
            "Filesystem     1K-blocks      Used Available Use% Mounted on\n"
            "/dev/nvme0n1p2 500107608 180038738 294572240  36% /\n"
            "/dev/sda1     1953514584 703265250 1250249334 36% /mnt/data\n"
            "tmpfs            1677720     12288   1665432   1% /run"
        )

    def _cmd_ps(self, args: list[str], _: str | None) -> str:
        if any(a in ("aux", "-ef", "-aux") for a in args):
            return (
                "USER         PID %CPU %MEM    VSZ   RSS TTY      STAT START   TIME COMMAND\n"
                "root           1  0.1  0.0 168420 13864 ?        Ss   00:00   0:02 /sbin/init\n"
                "www-data     412  2.4  0.3  94210 47360 ?        S    00:00   0:11 nginx: worker process\n"
                "postgres     889  4.8  1.8 412800 304680 ?       Ss   00:00   0:24 /usr/lib/postgresql/16/bin/postgres\n"
                "root        1204  1.9  1.0 982410 164060 ?       Ssl  00:00   0:18 /usr/bin/dockerd -H fd://\n"
                "admin       2048  3.1  0.5 284120 90234 ?        Sl   00:00   0:14 uvicorn app.main:app --port 8000\n"
                f"admin       4242  0.2  0.0  18420  5120 pts/0    Ss   00:00   0:00 {self._shell}"
            )
        return (
            "  PID TTY          TIME CMD\n"
            f" 4242 pts/0    00:00:00 {posixpath.basename(self._shell)}\n"
            " 4299 pts/0    00:00:00 ps"
        )

    def _cmd_ss(self, _: list[str], __: str | None) -> str:
        return (
            "Netid  State   Recv-Q Send-Q   Local Address:Port     Peer Address:Port  Process\n"
            'tcp    LISTEN  0      511            0.0.0.0:80            0.0.0.0:*      users:(("nginx",pid=412,fd=6))\n'
            'tcp    LISTEN  0      128            0.0.0.0:22            0.0.0.0:*      users:(("sshd",pid=910,fd=3))\n'
            'tcp    LISTEN  0      511            0.0.0.0:443           0.0.0.0:*      users:(("nginx",pid=412,fd=7))\n'
            'tcp    LISTEN  0      244          127.0.0.1:5432          0.0.0.0:*      users:(("postgres",pid=889,fd=5))\n'
            'tcp    LISTEN  0      511          127.0.0.1:6379          0.0.0.0:*      users:(("redis-server",pid=1310,fd=6))\n'
            'tcp    LISTEN  0      2048         127.0.0.1:8000          0.0.0.0:*      users:(("uvicorn",pid=2048,fd=8))'
        )

    def _env_dict(self) -> dict[str, str]:
        return {
            "USER": self.USER,
            "HOME": self.HOME,
            "SHELL": self._shell,
            "TERM": "xterm-256color",
            "PWD": self._cwd,
            "HOSTNAME": self.HOSTNAME,
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": "C.UTF-8",
        }

    def _cmd_env(self, _: list[str], __: str | None) -> str:
        return "\n".join(f"{k}={v}" for k, v in self._env_dict().items())

    def _cmd_history(self, _: list[str], __: str | None) -> str:
        return "\n".join(
            f"{idx:>5}  {entry}" for idx, entry in enumerate(self._history, start=1)
        )

    def _cmd_help(self, _: list[str], __: str | None) -> str:
        return (
            "Mock Linux Shell built-in commands:\n"
            "  Files:   pwd, cd, ls [-l|-a|-la], cat, head, tail, grep, wc, mkdir [-p], touch, rm [-rf]\n"
            "  System:  uname [-a|-r|-m|-s], hostname, whoami, id, date, uptime, free [-h], df [-h], ps [aux], ss [-tulnp]\n"
            "  Shell:   echo, env, history, stty size, clear, help, exit\n"
            "  Keys:    Up/Down history, Tab completion, Ctrl+C interrupt, Ctrl+D EOF, Ctrl+L clear"
        )

    async def resize(self, cols: int, rows: int) -> None:
        self._cols = cols
        self._rows = rows

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._alive = False
        if self._exit_code is None:
            self._exit_code = 0
        await self._queue.put(None)
