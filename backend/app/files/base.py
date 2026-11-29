from __future__ import annotations

from abc import ABC, abstractmethod

from app.schemas.control import ActionResult
from app.schemas.files import DirectoryListing, FileContentResponse


class FileManagerError(RuntimeError):
    """Invalid file manager parameter or operation error (maps to HTTP 400)."""

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail


class FileForbiddenError(FileManagerError):
    """File operation blocked by root jail or security policy (maps to HTTP 403)."""


class FileNotFoundManagerError(FileManagerError):
    """Requested file or directory was not found (maps to HTTP 404)."""


class FileTooLargeError(FileManagerError):
    """File size exceeds configured edit or transfer limit (maps to HTTP 413)."""


class FileManagerProvider(ABC):
    """Abstract sandboxed file manager backend interface."""

    @property
    @abstractmethod
    def roots(self) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    def list_dir(self, path: str | None = None) -> DirectoryListing:
        raise NotImplementedError

    @abstractmethod
    def read_file(self, path: str) -> FileContentResponse:
        raise NotImplementedError

    @abstractmethod
    def write_file(self, path: str, content: str) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def mkdir(self, path: str) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def rename(self, source: str, destination: str) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def delete(self, path: str) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def download_file(self, path: str) -> tuple[str, bytes]:
        raise NotImplementedError

    @abstractmethod
    def upload_file(
        self, path: str, data: bytes, overwrite: bool = False
    ) -> ActionResult:
        raise NotImplementedError
