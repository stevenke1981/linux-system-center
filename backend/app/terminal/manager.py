from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from typing import Callable
import uuid

from app.config import Settings
from app.schemas.terminal import TerminalSessionSummary
from app.security.audit import AuditLogStore
from app.terminal.base import TerminalQuotaExceededError, TerminalSession
from app.terminal.linux_pty import LinuxPtySession
from app.terminal.mock_terminal import MockTerminalSession

audit_logger = logging.getLogger("linux_center.terminal.audit")


@dataclass
class ManagedTerminal:
    session_id: str
    session: TerminalSession
    shell: str
    cols: int
    rows: int
    client_ip: str
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_activity_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    close_reason: str | None = None


SessionFactory = Callable[[str, int, int], TerminalSession]


class TerminalSessionManager:
    """Manages active terminal sessions, concurrency quotas, and audit logs."""

    def __init__(
        self,
        settings: Settings,
        session_factory: SessionFactory | None = None,
        audit_store: AuditLogStore | None = None,
    ) -> None:
        self._settings = settings
        self._factory = session_factory or self._default_factory
        self._audit_store = audit_store
        self._lock = asyncio.Lock()
        self._sessions: dict[str, ManagedTerminal] = {}

    def _default_factory(self, shell: str, cols: int, rows: int) -> TerminalSession:
        if self._settings.terminal_mode == "mock":
            return MockTerminalSession(shell=shell, cols=cols, rows=rows)
        return LinuxPtySession(shell=shell, cols=cols, rows=rows)

    async def _record_audit(
        self,
        *,
        action: str,
        target: str,
        status: str = "ok",
        client_ip: str = "unknown",
        detail: str | None = None,
    ) -> None:
        if self._audit_store is None:
            return
        if hasattr(self._audit_store, "record_async"):
            await self._audit_store.record_async(
                category="terminal",
                action=action,
                target=target,
                status=status,
                client_ip=client_ip,
                detail=detail,
            )
            return
        await asyncio.to_thread(
            self._audit_store.record,
            category="terminal",
            action=action,
            target=target,
            status=status,
            client_ip=client_ip,
            detail=detail,
        )

    @property
    def active_count(self) -> int:
        return len(self._sessions)

    async def create_session(
        self, *, shell: str, cols: int, rows: int, client_ip: str
    ) -> ManagedTerminal:
        rejected_detail: str | None = None
        async with self._lock:
            if len(self._sessions) >= self._settings.terminal_max_sessions:
                active = len(self._sessions)
                audit_logger.warning(
                    "session_rejected_quota client_ip=%s active=%d max=%d",
                    client_ip,
                    active,
                    self._settings.terminal_max_sessions,
                )
                rejected_detail = (
                    f"active={active} max={self._settings.terminal_max_sessions}"
                )
            else:
                session_id = uuid.uuid4().hex
                session = self._factory(shell, cols, rows)
                managed = ManagedTerminal(
                    session_id=session_id,
                    session=session,
                    shell=shell,
                    cols=cols,
                    rows=rows,
                    client_ip=client_ip,
                )
                self._sessions[session_id] = managed

        if rejected_detail is not None:
            await self._record_audit(
                action="session_rejected_quota",
                target=shell,
                status="denied",
                client_ip=client_ip,
                detail=rejected_detail,
            )
            raise TerminalQuotaExceededError("Maximum concurrent terminal sessions reached")

        try:
            await session.start()
        except Exception:
            async with self._lock:
                self._sessions.pop(session_id, None)
            raise

        audit_logger.info(
            "session_created session_id=%s client_ip=%s shell=%s pid=%s",
            session_id,
            client_ip,
            shell,
            session.pid,
        )
        await self._record_audit(
            action="session_created",
            target=session_id,
            status="ok",
            client_ip=client_ip,
            detail=f"shell={shell} pid={session.pid}",
        )
        return managed

    async def touch_activity(self, session_id: str) -> None:
        async with self._lock:
            managed = self._sessions.get(session_id)
            if managed is not None:
                managed.last_activity_at = datetime.now(timezone.utc)

    async def resize_session(self, session_id: str, cols: int, rows: int) -> None:
        async with self._lock:
            managed = self._sessions.get(session_id)
            if managed is None:
                return
            managed.cols = cols
            managed.rows = rows
            managed.last_activity_at = datetime.now(timezone.utc)
        await managed.session.resize(cols, rows)

    async def list_sessions(self) -> list[TerminalSessionSummary]:
        async with self._lock:
            items = list(self._sessions.values())
        return [
            TerminalSessionSummary(
                session_id=m.session_id,
                shell=m.shell,
                cols=m.cols,
                rows=m.rows,
                client_ip=m.client_ip,
                pid=m.session.pid,
                created_at=m.created_at,
                last_activity_at=m.last_activity_at,
            )
            for m in items
        ]

    async def close_session(self, session_id: str, reason: str = "closed") -> bool:
        async with self._lock:
            managed = self._sessions.pop(session_id, None)
            if managed is not None and managed.close_reason is None:
                managed.close_reason = reason
        if managed is None:
            return False

        await managed.session.close()
        final_reason = managed.close_reason or reason
        duration = (datetime.now(timezone.utc) - managed.created_at).total_seconds()
        audit_logger.info(
            "session_closed session_id=%s client_ip=%s reason=%s duration_sec=%.2f",
            session_id,
            managed.client_ip,
            final_reason,
            duration,
        )
        await self._record_audit(
            action="session_closed",
            target=session_id,
            status="ok",
            client_ip=managed.client_ip,
            detail=f"reason={final_reason} duration_sec={duration:.2f}",
        )
        return True

    async def close_all(self, reason: str = "server_shutdown") -> None:
        async with self._lock:
            session_ids = list(self._sessions.keys())
        for session_id in session_ids:
            await self.close_session(session_id, reason=reason)
