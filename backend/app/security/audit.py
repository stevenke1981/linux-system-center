from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
import threading
from typing import Any
import uuid

from app.schemas.control import AuditEvent


class AuditLogStore:
    """Thread-safe ring-buffer audit log with optional JSONL file persistence."""

    def __init__(self, max_entries: int = 500, log_path: str = "") -> None:
        self._events: deque[AuditEvent] = deque(maxlen=max(0, int(max_entries)))
        self._log_path = (log_path or "").strip()
        self._lock = threading.Lock()

    def record(
        self,
        *,
        category: str,
        action: str,
        target: str,
        status: str = "ok",
        client_ip: str = "unknown",
        detail: str | None = None,
    ) -> AuditEvent:
        """Record an audit event in memory and optionally append it as a JSONL line."""
        with self._lock:
            event = AuditEvent(
                id=uuid.uuid4().hex,
                timestamp=datetime.now(timezone.utc),
                category=category,
                action=action,
                target=target,
                status=status,
                client_ip=client_ip,
                detail=detail,
            )
            self._events.append(event)
            if self._log_path:
                # Never let disk logging errors interrupt control or auth requests.
                try:
                    path = Path(self._log_path)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(event.model_dump_json() + "\n")
                except OSError:
                    pass
        return event

    async def record_async(
        self,
        *,
        category: str,
        action: str,
        target: str,
        status: str = "ok",
        client_ip: str = "unknown",
        detail: str | None = None,
    ) -> AuditEvent:
        """Record an audit event off the event loop when JSONL file persistence is active."""
        if not self._log_path:
            return self.record(
                category=category,
                action=action,
                target=target,
                status=status,
                client_ip=client_ip,
                detail=detail,
            )
        return await asyncio.to_thread(
            self.record,
            category=category,
            action=action,
            target=target,
            status=status,
            client_ip=client_ip,
            detail=detail,
        )

    def list_events(
        self,
        *,
        limit: int = 100,
        category: str | None = None,
    ) -> list[AuditEvent]:
        """Return recorded audit events newest-first, optionally filtered by category."""
        if limit <= 0:
            return []
        clean_category = category.strip() if category else None
        with self._lock:
            events = list(reversed(self._events))
        if clean_category:
            events = [event for event in events if event.category == clean_category]
        return events[:limit]


async def record_audit_async(
    app_state: Any,
    *,
    category: str,
    action: str,
    target: str,
    status: str = "ok",
    client_ip: str = "unknown",
    detail: str | None = None,
) -> AuditEvent | None:
    """Record an audit event via app.state.audit_store off the event loop when present."""
    audit_store: AuditLogStore | None = getattr(app_state, "audit_store", None)
    if audit_store is None:
        return None
    if hasattr(audit_store, "record_async"):
        return await audit_store.record_async(
            category=category,
            action=action,
            target=target,
            status=status,
            client_ip=client_ip,
            detail=detail,
        )
    return await asyncio.to_thread(
        audit_store.record,
        category=category,
        action=action,
        target=target,
        status=status,
        client_ip=client_ip,
        detail=detail,
    )
