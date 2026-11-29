from __future__ import annotations

from abc import ABC, abstractmethod


class TerminalError(RuntimeError):
    """Base error for terminal engine operations."""


class TerminalUnavailableError(TerminalError):
    """Raised when the requested terminal backend cannot run on this platform."""


class TerminalQuotaExceededError(TerminalError):
    """Raised when active terminal sessions reach configured limit."""


class TerminalSession(ABC):
    @property
    @abstractmethod
    def pid(self) -> int | None:
        raise NotImplementedError

    @property
    @abstractmethod
    def exit_code(self) -> int | None:
        raise NotImplementedError

    @property
    @abstractmethod
    def is_alive(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def start(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def read(self) -> str | None:
        """Return next UTF-8 output chunk, or None on EOF."""
        raise NotImplementedError

    @abstractmethod
    async def write(self, data: str) -> None:
        raise NotImplementedError

    @abstractmethod
    async def resize(self, cols: int, rows: int) -> None:
        raise NotImplementedError

    @abstractmethod
    async def close(self) -> None:
        raise NotImplementedError
