from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import stat
import tempfile

from app.files.base import (
    FileForbiddenError,
    FileManagerError,
    FileManagerProvider,
    FileNotFoundManagerError,
    FileTooLargeError,
)
from app.schemas.control import ActionResult
from app.schemas.files import DirectoryListing, FileContentResponse, FileEntry


class LinuxFileProvider(FileManagerProvider):
    """Sandboxed host filesystem provider restricted to configured root directories."""

    def __init__(
        self,
        roots: tuple[str, ...] | list[str],
        *,
        allow_mutations: bool = True,
        max_edit_bytes: int = 1_048_576,
        max_transfer_bytes: int = 10_485_760,
    ) -> None:
        self._allow_mutations = allow_mutations
        self._max_edit_bytes = max(1, int(max_edit_bytes))
        self._max_transfer_bytes = max(1, int(max_transfer_bytes))

        resolved_roots: list[Path] = []
        raw_roots: list[Path] = []
        seen: set[Path] = set()
        for raw_root in roots:
            cleaned = raw_root.strip()
            if not cleaned or "\x00" in cleaned:
                continue
            resolved = Path(cleaned).resolve(strict=False)
            raw_abs = Path(os.path.abspath(cleaned))
            if resolved not in seen:
                seen.add(resolved)
                resolved_roots.append(resolved)
            if raw_abs not in raw_roots:
                raw_roots.append(raw_abs)

        self._roots: list[Path] = resolved_roots
        self._raw_roots: list[Path] = raw_roots

    @property
    def roots(self) -> list[str]:
        return [str(r) for r in self._roots]

    def _is_within_roots(self, path: Path) -> bool:
        for root in self._roots:
            if path == root or path.is_relative_to(root):
                return True
        return False

    def _resolve_jailed(self, raw_path: str) -> tuple[Path, Path]:
        if not raw_path or not raw_path.strip():
            raise FileForbiddenError("Path must not be empty")
        if "\x00" in raw_path:
            raise FileForbiddenError("NUL byte is not permitted in path")

        cleaned = raw_path.strip()
        candidate = Path(cleaned)
        if ".." in candidate.parts or ".." in cleaned.replace("\\", "/").split("/"):
            raise FileForbiddenError("Parent directory traversal ('..') is not permitted")

        if not self._roots:
            raise FileForbiddenError("No FILE_MANAGER_ROOTS are configured")

        resolved = candidate.resolve(strict=False)
        if not self._is_within_roots(resolved):
            raise FileForbiddenError("Path is outside allowed FILE_MANAGER_ROOTS")

        abs_candidate = Path(os.path.abspath(cleaned))
        is_direct_root = resolved in self._roots and (
            abs_candidate in self._raw_roots or abs_candidate in self._roots
        )
        if not is_direct_root:
            parent_resolved = candidate.parent.resolve(strict=False)
            if not self._is_within_roots(parent_resolved):
                raise FileForbiddenError("Path is outside allowed FILE_MANAGER_ROOTS")

        return resolved, candidate

    def _require_mutations(self) -> None:
        if not self._allow_mutations:
            raise FileForbiddenError("File mutations are disabled by policy")

    def _atomic_write_bytes(self, target: Path, data: bytes) -> None:
        parent = target.parent
        if not parent.exists():
            raise FileNotFoundManagerError(f"Parent directory does not exist: {parent}")
        if not parent.is_dir():
            raise FileManagerError(f"Parent path is not a directory: {parent}")
        if target.exists() and target.is_dir():
            raise FileManagerError(f"Target is a directory: {target}")

        existing_mode: int | None = None
        if target.exists():
            try:
                existing_mode = stat.S_IMODE(target.stat().st_mode)
            except OSError:
                existing_mode = None

        fd, tmp_path_str = tempfile.mkstemp(prefix=".lsc-tmp-", dir=str(parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
            if existing_mode is not None:
                try:
                    os.chmod(tmp_path_str, existing_mode)
                except OSError:
                    pass
            os.replace(tmp_path_str, target)
        except PermissionError as exc:
            self._unlink_quiet(tmp_path_str)
            raise FileForbiddenError(f"Permission denied writing '{target}'", str(exc)) from exc
        except OSError as exc:
            self._unlink_quiet(tmp_path_str)
            raise FileManagerError(f"Failed to write file '{target}'", str(exc)) from exc
        except BaseException:
            self._unlink_quiet(tmp_path_str)
            raise

    @staticmethod
    def _unlink_quiet(path_str: str) -> None:
        try:
            os.unlink(path_str)
        except OSError:
            pass

    def list_dir(self, path: str | None = None) -> DirectoryListing:
        if path is not None and "\x00" in path:
            raise FileForbiddenError("NUL byte is not permitted in path")

        if path is None or not path.strip():
            if not self._roots:
                raise FileForbiddenError("No FILE_MANAGER_ROOTS are configured")
            resolved = next(
                (r for r in self._roots if r.is_dir()),
                next((r for r in self._roots if r.exists()), self._roots[0]),
            )
        else:
            resolved, _ = self._resolve_jailed(path)

        if not resolved.exists():
            raise FileNotFoundManagerError(f"Directory not found: {resolved}")
        if not resolved.is_dir():
            raise FileManagerError(f"Path is not a directory: {resolved}")

        entries: list[FileEntry] = []
        try:
            with os.scandir(resolved) as scan_iter:
                for entry in scan_iter:
                    is_symlink = entry.is_symlink()
                    try:
                        is_dir = entry.is_dir(follow_symlinks=True)
                    except OSError:
                        is_dir = False

                    try:
                        st = os.lstat(entry.path)
                        size = 0 if is_dir else max(0, int(st.st_size))
                        mode = stat.filemode(st.st_mode)
                        modified_at = datetime.fromtimestamp(
                            st.st_mtime, tz=timezone.utc
                        )
                    except OSError:
                        size = 0
                        mode = "----------"
                        modified_at = datetime.now(timezone.utc)

                    entries.append(
                        FileEntry(
                            name=entry.name,
                            path=str(resolved / entry.name),
                            is_dir=is_dir,
                            is_symlink=is_symlink,
                            size=size,
                            mode=mode,
                            modified_at=modified_at,
                        )
                    )
        except PermissionError as exc:
            raise FileForbiddenError(
                f"Permission denied listing directory '{resolved}'", str(exc)
            ) from exc
        except OSError as exc:
            raise FileManagerError(
                f"Failed to list directory '{resolved}'", str(exc)
            ) from exc

        entries.sort(key=lambda e: (not e.is_dir, e.name.lower(), e.name))

        cand_parent = resolved.parent
        parent_str: str | None = (
            str(cand_parent)
            if cand_parent != resolved and self._is_within_roots(cand_parent)
            else None
        )
        return DirectoryListing(
            path=str(resolved),
            parent=parent_str,
            roots=self.roots,
            entries=entries,
        )

    def read_file(self, path: str) -> FileContentResponse:
        resolved, _ = self._resolve_jailed(path)
        if not resolved.exists():
            raise FileNotFoundManagerError(f"File not found: {path}")
        if resolved.is_dir():
            raise FileManagerError(f"Cannot read directory as file: {path}")
        if not resolved.is_file():
            raise FileManagerError(f"Path is not a regular file: {path}")

        try:
            size = resolved.stat().st_size
            if size > self._max_edit_bytes:
                raise FileTooLargeError(
                    f"File exceeds max edit size of {self._max_edit_bytes} bytes"
                )
            raw = resolved.read_bytes()
        except FileTooLargeError:
            raise
        except FileNotFoundError as exc:
            raise FileNotFoundManagerError(f"File not found: {path}", str(exc)) from exc
        except PermissionError as exc:
            raise FileForbiddenError(
                f"Permission denied reading '{path}'", str(exc)
            ) from exc
        except OSError as exc:
            raise FileManagerError(f"Failed to read file '{path}'", str(exc)) from exc

        if len(raw) > self._max_edit_bytes:
            raise FileTooLargeError(
                f"File exceeds max edit size of {self._max_edit_bytes} bytes"
            )
        if b"\x00" in raw[:8192]:
            raise FileManagerError("Binary files cannot be opened in text editor")

        content = raw.decode("utf-8", errors="replace")
        return FileContentResponse(
            path=str(resolved),
            name=resolved.name,
            size=len(raw),
            encoding="utf-8",
            content=content,
            truncated=False,
            read_only=not self._allow_mutations,
        )

    def write_file(self, path: str, content: str) -> ActionResult:
        self._require_mutations()
        resolved, _ = self._resolve_jailed(path)
        if resolved in self._roots:
            raise FileForbiddenError("Cannot overwrite a configured root directory")

        data = content.encode("utf-8")
        if len(data) > self._max_edit_bytes:
            raise FileTooLargeError(
                f"Content exceeds max edit size of {self._max_edit_bytes} bytes"
            )

        self._atomic_write_bytes(resolved, data)
        return ActionResult(
            status="ok",
            target=str(resolved),
            action="write",
            detail=f"Wrote {len(data)} bytes",
        )

    def mkdir(self, path: str) -> ActionResult:
        self._require_mutations()
        resolved, _ = self._resolve_jailed(path)
        if resolved in self._roots:
            raise FileForbiddenError("Cannot create or modify a configured root directory")

        if not resolved.parent.exists():
            raise FileNotFoundManagerError(
                f"Parent directory does not exist: {resolved.parent}"
            )
        if not resolved.parent.is_dir():
            raise FileManagerError(
                f"Parent path is not a directory: {resolved.parent}"
            )
        if resolved.exists():
            raise FileManagerError(f"Path already exists: {resolved}")

        try:
            resolved.mkdir(parents=False, exist_ok=False)
        except FileExistsError as exc:
            raise FileManagerError(f"Path already exists: {resolved}", str(exc)) from exc
        except FileNotFoundError as exc:
            raise FileNotFoundManagerError(
                f"Parent directory does not exist: {resolved.parent}", str(exc)
            ) from exc
        except PermissionError as exc:
            raise FileForbiddenError(
                f"Permission denied creating '{resolved}'", str(exc)
            ) from exc
        except OSError as exc:
            raise FileManagerError(
                f"Failed to create directory '{resolved}'", str(exc)
            ) from exc

        return ActionResult(
            status="ok",
            target=str(resolved),
            action="mkdir",
            detail="Directory created",
        )

    def rename(self, source: str, destination: str) -> ActionResult:
        self._require_mutations()
        src_resolved, src_candidate = self._resolve_jailed(source)
        dst_resolved, _ = self._resolve_jailed(destination)

        if src_resolved in self._roots or dst_resolved in self._roots:
            raise FileForbiddenError(
                "Cannot rename or overwrite a configured root directory"
            )

        src_is_symlink = src_candidate.is_symlink()
        if not src_is_symlink and not src_resolved.exists():
            raise FileNotFoundManagerError(f"Source path not found: {source}")

        if not dst_resolved.parent.exists():
            raise FileNotFoundManagerError(
                f"Destination parent directory not found: {dst_resolved.parent}"
            )
        if not dst_resolved.parent.is_dir():
            raise FileManagerError(
                f"Destination parent is not a directory: {dst_resolved.parent}"
            )

        src_is_dir = (not src_is_symlink) and src_resolved.is_dir()
        if src_is_dir and dst_resolved.is_relative_to(src_resolved) and dst_resolved != src_resolved:
            raise FileManagerError("Cannot move a directory into itself")

        if dst_resolved.exists():
            if dst_resolved.is_dir() and not src_is_dir:
                raise FileManagerError(
                    f"Cannot replace directory '{destination}' with a file"
                )
            if src_is_dir and dst_resolved != src_resolved:
                raise FileManagerError(
                    f"Destination directory already exists: {destination}"
                )

        src_path = src_candidate if src_is_symlink else src_resolved
        try:
            os.replace(src_path, dst_resolved)
        except FileNotFoundError as exc:
            raise FileNotFoundManagerError(
                f"Source path not found: {source}", str(exc)
            ) from exc
        except PermissionError as exc:
            raise FileForbiddenError(
                f"Permission denied renaming '{source}'", str(exc)
            ) from exc
        except OSError as exc:
            raise FileManagerError(
                f"Failed to rename '{source}' to '{destination}'", str(exc)
            ) from exc

        return ActionResult(
            status="ok",
            target=str(dst_resolved),
            action="rename",
            detail=f"Renamed {src_path} to {dst_resolved}",
        )

    def delete(self, path: str) -> ActionResult:
        self._require_mutations()
        resolved, candidate = self._resolve_jailed(path)
        if resolved in self._roots:
            raise FileForbiddenError("Cannot delete a configured root directory")

        try:
            if candidate.is_symlink():
                # Unlink symlink itself without traversing into target directory.
                candidate.unlink()
            elif not resolved.exists():
                raise FileNotFoundManagerError(f"Path not found: {path}")
            elif resolved.is_dir():
                shutil.rmtree(resolved)
            else:
                resolved.unlink()
        except FileNotFoundManagerError:
            raise
        except FileNotFoundError as exc:
            raise FileNotFoundManagerError(f"Path not found: {path}", str(exc)) from exc
        except PermissionError as exc:
            raise FileForbiddenError(
                f"Permission denied deleting '{path}'", str(exc)
            ) from exc
        except OSError as exc:
            raise FileManagerError(f"Failed to delete '{path}'", str(exc)) from exc

        return ActionResult(
            status="ok",
            target=str(resolved),
            action="delete",
            detail="Deleted",
        )

    def download_file(self, path: str) -> tuple[str, bytes]:
        resolved, _ = self._resolve_jailed(path)
        if not resolved.exists():
            raise FileNotFoundManagerError(f"File not found: {path}")
        if resolved.is_dir() or not resolved.is_file():
            raise FileManagerError(f"Cannot download non-file path: {path}")

        try:
            size = resolved.stat().st_size
            if size > self._max_transfer_bytes:
                raise FileTooLargeError(
                    f"File exceeds max transfer size of {self._max_transfer_bytes} bytes"
                )
            data = resolved.read_bytes()
        except FileTooLargeError:
            raise
        except FileNotFoundError as exc:
            raise FileNotFoundManagerError(f"File not found: {path}", str(exc)) from exc
        except PermissionError as exc:
            raise FileForbiddenError(
                f"Permission denied downloading '{path}'", str(exc)
            ) from exc
        except OSError as exc:
            raise FileManagerError(
                f"Failed to read file '{path}' for download", str(exc)
            ) from exc

        if len(data) > self._max_transfer_bytes:
            raise FileTooLargeError(
                f"File exceeds max transfer size of {self._max_transfer_bytes} bytes"
            )
        return resolved.name, data

    def upload_file(
        self, path: str, data: bytes, overwrite: bool = False
    ) -> ActionResult:
        self._require_mutations()
        resolved, _ = self._resolve_jailed(path)
        if resolved in self._roots:
            raise FileForbiddenError("Cannot overwrite a configured root directory")

        if len(data) > self._max_transfer_bytes:
            raise FileTooLargeError(
                f"Upload exceeds max transfer size of {self._max_transfer_bytes} bytes"
            )

        if resolved.exists():
            if resolved.is_dir():
                raise FileManagerError(f"Target is a directory: {path}")
            if not overwrite:
                raise FileManagerError(f"File already exists: {path}")

        self._atomic_write_bytes(resolved, data)
        return ActionResult(
            status="ok",
            target=str(resolved),
            action="upload",
            detail=f"Uploaded {len(data)} bytes",
        )
