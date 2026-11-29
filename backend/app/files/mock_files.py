from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import posixpath
from pathlib import PurePosixPath
import re
import threading

from app.files.base import (
    FileForbiddenError,
    FileManagerError,
    FileManagerProvider,
    FileNotFoundManagerError,
    FileTooLargeError,
)
from app.schemas.control import ActionResult
from app.schemas.files import DirectoryListing, FileContentResponse, FileEntry


@dataclass
class _MockNode:
    is_dir: bool
    is_symlink: bool = False
    content: bytes = b""
    mode: str = "-rw-r--r--"
    modified_at: datetime = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _normalize_posix(raw_path: str) -> str:
    collapsed = re.sub(r"/+", "/", raw_path.strip())
    norm = posixpath.normpath(collapsed)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


class MockFileProvider(FileManagerProvider):
    """Thread-safe stateful in-memory POSIX virtual filesystem for previews and tests."""

    def __init__(
        self,
        roots: tuple[str, ...] | list[str] = ("/etc", "/var/log", "/opt", "/tmp"),
        *,
        allow_mutations: bool = True,
        max_edit_bytes: int = 1_048_576,
        max_transfer_bytes: int = 10_485_760,
    ) -> None:
        self._lock = threading.Lock()
        self._allow_mutations = allow_mutations
        self._max_edit_bytes = max(1, int(max_edit_bytes))
        self._max_transfer_bytes = max(1, int(max_transfer_bytes))

        normalized_roots: list[str] = []
        seen: set[str] = set()
        for raw_root in roots:
            cleaned = raw_root.strip()
            if not cleaned or "\x00" in cleaned:
                continue
            if ".." in PurePosixPath(cleaned).parts or ".." in cleaned.replace("\\", "/").split("/"):
                continue
            if not cleaned.startswith("/"):
                continue
            norm = _normalize_posix(cleaned)
            if norm not in seen:
                seen.add(norm)
                normalized_roots.append(norm)
        self._roots: list[str] = normalized_roots

        self._nodes: dict[str, _MockNode] = {}
        self._seed_filesystem()

    @property
    def roots(self) -> list[str]:
        return list(self._roots)

    def _ensure_dir_locked(self, dir_path: str, now: datetime) -> None:
        norm = _normalize_posix(dir_path)
        if norm == "/":
            if "/" not in self._nodes:
                self._nodes["/"] = _MockNode(
                    is_dir=True, mode="drwxr-xr-x", modified_at=now
                )
            return
        parts = [p for p in norm.split("/") if p]
        current = ""
        if "/" not in self._nodes:
            self._nodes["/"] = _MockNode(
                is_dir=True, mode="drwxr-xr-x", modified_at=now
            )
        for part in parts:
            current = f"{current}/{part}"
            if current not in self._nodes:
                self._nodes[current] = _MockNode(
                    is_dir=True, mode="drwxr-xr-x", modified_at=now
                )

    def _seed_file_locked(
        self,
        path: str,
        content: str | bytes,
        now: datetime,
        *,
        mode: str = "-rw-r--r--",
    ) -> None:
        norm = _normalize_posix(path)
        parent = posixpath.dirname(norm)
        self._ensure_dir_locked(parent, now)
        raw = content.encode("utf-8") if isinstance(content, str) else content
        self._nodes[norm] = _MockNode(
            is_dir=False,
            content=raw,
            mode=mode,
            modified_at=now,
        )

    def _seed_filesystem(self) -> None:
        now = datetime.now(timezone.utc)
        with self._lock:
            self._seed_file_locked(
                "/etc/os-release",
                'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nNAME="Ubuntu"\nVERSION_ID="24.04"\nID=ubuntu\n',
                now,
            )
            self._seed_file_locked("/etc/hostname", "mock-linux-node\n", now)
            self._seed_file_locked(
                "/etc/hosts",
                "127.0.0.1 localhost\n127.0.1.1 mock-linux-node\n::1 localhost ip6-localhost\n",
                now,
            )
            self._seed_file_locked(
                "/etc/nginx/nginx.conf",
                "user www-data;\nworker_processes auto;\nevents {\n    worker_connections 1024;\n}\nhttp {\n    include /etc/nginx/sites-enabled/*.conf;\n}\n",
                now,
            )
            self._seed_file_locked(
                "/etc/nginx/sites-enabled/default.conf",
                "server {\n    listen 80 default_server;\n    server_name _;\n    location / {\n        proxy_pass http://127.0.0.1:8000;\n    }\n}\n",
                now,
            )
            self._seed_file_locked(
                "/var/log/syslog",
                "Nov 30 00:00:01 mock-linux-node systemd[1]: Started Linux System Center.\n"
                "Nov 30 00:05:12 mock-linux-node nginx[412]: Server listening on 0.0.0.0:80.\n",
                now,
                mode="-rw-r-----",
            )
            self._seed_file_locked(
                "/var/log/nginx/access.log",
                '127.0.0.1 - - [30/Nov/2026:00:10:00 +0000] "GET /api/v1/health HTTP/1.1" 200 128\n',
                now,
                mode="-rw-r-----",
            )
            self._seed_file_locked(
                "/var/log/linux-system-center.log",
                "[INFO] Telemetry background poller active (interval=1.0s)\n"
                "[INFO] Sandboxed File Manager initialized\n",
                now,
            )
            self._seed_file_locked(
                "/opt/linux-system-center/README.txt",
                "Web Linux System Center v2.0\nSandboxed File Manager Virtual Root\n",
                now,
            )
            self._seed_file_locked(
                "/tmp/healthcheck.tmp",
                "status=ok\nchecked_by=systemd-timer\n",
                now,
            )
            self._seed_file_locked(
                "/home/admin/README.txt",
                "Admin Workspace Notes\nUse systemctl status linux-system-center to inspect service health.\n",
                now,
            )
            self._seed_file_locked(
                "/home/admin/.bashrc",
                "export PS1='\\u@\\h:\\w\\$ '\nalias ll='ls -la'\n",
                now,
            )
            for root in self._roots:
                self._ensure_dir_locked(root, now)

    def _is_within_roots(self, norm_path: str) -> bool:
        for root in self._roots:
            if root == "/":
                return True
            if norm_path == root or norm_path.startswith(root + "/"):
                return True
        return False

    def _normalize_and_jail(self, raw_path: str) -> str:
        if not raw_path or not raw_path.strip():
            raise FileForbiddenError("Path must not be empty")
        if "\x00" in raw_path:
            raise FileForbiddenError("NUL byte is not permitted in path")

        cleaned = raw_path.strip()
        if ".." in PurePosixPath(cleaned).parts or ".." in cleaned.replace("\\", "/").split("/"):
            raise FileForbiddenError("Parent directory traversal ('..') is not permitted")

        if not cleaned.startswith("/"):
            raise FileForbiddenError("Path is outside allowed FILE_MANAGER_ROOTS")

        if not self._roots:
            raise FileForbiddenError("No FILE_MANAGER_ROOTS are configured")

        norm = _normalize_posix(cleaned)
        if not self._is_within_roots(norm):
            raise FileForbiddenError("Path is outside allowed FILE_MANAGER_ROOTS")
        return norm

    def _require_mutations(self) -> None:
        if not self._allow_mutations:
            raise FileForbiddenError("File mutations are disabled by policy")

    def list_dir(self, path: str | None = None) -> DirectoryListing:
        if path is not None and "\x00" in path:
            raise FileForbiddenError("NUL byte is not permitted in path")

        with self._lock:
            if path is None or not path.strip():
                if not self._roots:
                    raise FileForbiddenError("No FILE_MANAGER_ROOTS are configured")
                target = next(
                    (
                        r
                        for r in self._roots
                        if r in self._nodes and self._nodes[r].is_dir
                    ),
                    self._roots[0],
                )
            else:
                target = self._normalize_and_jail(path)

            node = self._nodes.get(target)
            if node is None:
                raise FileNotFoundManagerError(f"Directory not found: {target}")
            if not node.is_dir:
                raise FileManagerError(f"Path is not a directory: {target}")

            entries: list[FileEntry] = []
            prefix = "/" if target == "/" else f"{target}/"
            for child_path, child_node in self._nodes.items():
                if child_path == target or not child_path.startswith(prefix):
                    continue
                rel = child_path[len(prefix) :]
                if "/" in rel or not rel:
                    continue
                entries.append(
                    FileEntry(
                        name=rel,
                        path=child_path,
                        is_dir=child_node.is_dir,
                        is_symlink=child_node.is_symlink,
                        size=0 if child_node.is_dir else len(child_node.content),
                        mode=child_node.mode,
                        modified_at=child_node.modified_at,
                    )
                )

        entries.sort(key=lambda e: (not e.is_dir, e.name.lower(), e.name))
        cand_parent = posixpath.dirname(target)
        parent = (
            cand_parent
            if cand_parent != target and self._is_within_roots(cand_parent)
            else None
        )
        return DirectoryListing(
            path=target,
            parent=parent,
            roots=self.roots,
            entries=entries,
        )

    def read_file(self, path: str) -> FileContentResponse:
        target = self._normalize_and_jail(path)
        with self._lock:
            node = self._nodes.get(target)
            if node is None:
                raise FileNotFoundManagerError(f"File not found: {target}")
            if node.is_dir:
                raise FileManagerError(f"Cannot read directory as file: {target}")
            raw = node.content

        if len(raw) > self._max_edit_bytes:
            raise FileTooLargeError(
                f"File exceeds max edit size of {self._max_edit_bytes} bytes"
            )
        if b"\x00" in raw[:8192]:
            raise FileManagerError("Binary files cannot be opened in text editor")

        content = raw.decode("utf-8", errors="replace")
        return FileContentResponse(
            path=target,
            name=posixpath.basename(target),
            size=len(raw),
            encoding="utf-8",
            content=content,
            truncated=False,
            read_only=not self._allow_mutations,
        )

    def write_file(self, path: str, content: str) -> ActionResult:
        self._require_mutations()
        target = self._normalize_and_jail(path)
        if target in self._roots:
            raise FileForbiddenError("Cannot overwrite a configured root directory")

        data = content.encode("utf-8")
        if len(data) > self._max_edit_bytes:
            raise FileTooLargeError(
                f"Content exceeds max edit size of {self._max_edit_bytes} bytes"
            )

        with self._lock:
            parent = posixpath.dirname(target)
            parent_node = self._nodes.get(parent)
            if parent_node is None:
                raise FileNotFoundManagerError(
                    f"Parent directory does not exist: {parent}"
                )
            if not parent_node.is_dir:
                raise FileManagerError(f"Parent path is not a directory: {parent}")
            existing = self._nodes.get(target)
            if existing is not None and existing.is_dir:
                raise FileManagerError(f"Target is a directory: {target}")

            self._nodes[target] = _MockNode(
                is_dir=False,
                content=data,
                mode=existing.mode if existing else "-rw-r--r--",
                modified_at=datetime.now(timezone.utc),
            )

        return ActionResult(
            status="ok",
            target=target,
            action="write",
            detail=f"[mock] Wrote {len(data)} bytes",
        )

    def mkdir(self, path: str) -> ActionResult:
        self._require_mutations()
        target = self._normalize_and_jail(path)
        if target in self._roots:
            raise FileForbiddenError("Cannot create or modify a configured root directory")

        with self._lock:
            parent = posixpath.dirname(target)
            parent_node = self._nodes.get(parent)
            if parent_node is None:
                raise FileNotFoundManagerError(
                    f"Parent directory does not exist: {parent}"
                )
            if not parent_node.is_dir:
                raise FileManagerError(f"Parent path is not a directory: {parent}")
            if target in self._nodes:
                raise FileManagerError(f"Path already exists: {target}")

            self._nodes[target] = _MockNode(
                is_dir=True,
                content=b"",
                mode="drwxr-xr-x",
                modified_at=datetime.now(timezone.utc),
            )

        return ActionResult(
            status="ok",
            target=target,
            action="mkdir",
            detail="[mock] Directory created",
        )

    def rename(self, source: str, destination: str) -> ActionResult:
        self._require_mutations()
        src = self._normalize_and_jail(source)
        dst = self._normalize_and_jail(destination)
        if src in self._roots or dst in self._roots:
            raise FileForbiddenError(
                "Cannot rename or overwrite a configured root directory"
            )

        with self._lock:
            src_node = self._nodes.get(src)
            if src_node is None:
                raise FileNotFoundManagerError(f"Source path not found: {src}")

            dst_parent = posixpath.dirname(dst)
            dst_parent_node = self._nodes.get(dst_parent)
            if dst_parent_node is None:
                raise FileNotFoundManagerError(
                    f"Destination parent directory not found: {dst_parent}"
                )
            if not dst_parent_node.is_dir:
                raise FileManagerError(
                    f"Destination parent is not a directory: {dst_parent}"
                )

            if src == dst:
                return ActionResult(
                    status="ok",
                    target=dst,
                    action="rename",
                    detail=f"[mock] Renamed {src} to {dst}",
                )

            if src_node.is_dir and dst.startswith(src + "/"):
                raise FileManagerError("Cannot move a directory into itself")

            dst_node = self._nodes.get(dst)
            if dst_node is not None:
                if dst_node.is_dir and not src_node.is_dir:
                    raise FileManagerError(
                        f"Cannot replace directory '{dst}' with a file"
                    )
                if src_node.is_dir:
                    raise FileManagerError(
                        f"Destination directory already exists: {dst}"
                    )

            now = datetime.now(timezone.utc)
            if src_node.is_dir:
                prefix = src + "/"
                to_move = [
                    k for k in list(self._nodes.keys()) if k == src or k.startswith(prefix)
                ]
                for old_key in to_move:
                    node = self._nodes.pop(old_key)
                    new_key = dst if old_key == src else dst + old_key[len(src) :]
                    if old_key == src:
                        node.modified_at = now
                    self._nodes[new_key] = node
            else:
                node = self._nodes.pop(src)
                node.modified_at = now
                self._nodes[dst] = node

        return ActionResult(
            status="ok",
            target=dst,
            action="rename",
            detail=f"[mock] Renamed {src} to {dst}",
        )

    def delete(self, path: str) -> ActionResult:
        self._require_mutations()
        target = self._normalize_and_jail(path)
        if target in self._roots:
            raise FileForbiddenError("Cannot delete a configured root directory")

        with self._lock:
            node = self._nodes.get(target)
            if node is None:
                raise FileNotFoundManagerError(f"Path not found: {target}")
            if node.is_dir:
                prefix = target + "/"
                to_delete = [
                    k
                    for k in list(self._nodes.keys())
                    if k == target or k.startswith(prefix)
                ]
                for key in to_delete:
                    del self._nodes[key]
            else:
                del self._nodes[target]

        return ActionResult(
            status="ok",
            target=target,
            action="delete",
            detail="[mock] Deleted",
        )

    def download_file(self, path: str) -> tuple[str, bytes]:
        target = self._normalize_and_jail(path)
        with self._lock:
            node = self._nodes.get(target)
            if node is None:
                raise FileNotFoundManagerError(f"File not found: {target}")
            if node.is_dir:
                raise FileManagerError(f"Cannot download non-file path: {target}")
            data = node.content

        if len(data) > self._max_transfer_bytes:
            raise FileTooLargeError(
                f"File exceeds max transfer size of {self._max_transfer_bytes} bytes"
            )
        return posixpath.basename(target), data

    def upload_file(
        self, path: str, data: bytes, overwrite: bool = False
    ) -> ActionResult:
        self._require_mutations()
        target = self._normalize_and_jail(path)
        if target in self._roots:
            raise FileForbiddenError("Cannot overwrite a configured root directory")
        if len(data) > self._max_transfer_bytes:
            raise FileTooLargeError(
                f"Upload exceeds max transfer size of {self._max_transfer_bytes} bytes"
            )

        with self._lock:
            parent = posixpath.dirname(target)
            parent_node = self._nodes.get(parent)
            if parent_node is None:
                raise FileNotFoundManagerError(
                    f"Parent directory does not exist: {parent}"
                )
            if not parent_node.is_dir:
                raise FileManagerError(f"Parent path is not a directory: {parent}")
            existing = self._nodes.get(target)
            if existing is not None:
                if existing.is_dir:
                    raise FileManagerError(f"Target is a directory: {target}")
                if not overwrite:
                    raise FileManagerError(f"File already exists: {target}")

            self._nodes[target] = _MockNode(
                is_dir=False,
                content=data,
                mode=existing.mode if existing else "-rw-r--r--",
                modified_at=datetime.now(timezone.utc),
            )

        return ActionResult(
            status="ok",
            target=target,
            action="upload",
            detail=f"[mock] Uploaded {len(data)} bytes",
        )
