from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from dataclasses import asdict, dataclass
import hmac
import json
import secrets
import threading
import time
from typing import Any, Callable

from fastapi import HTTPException, Request

from app.config import Settings

try:
    from redis.exceptions import RedisError as _RedisError
except ImportError:  # pragma: no cover
    class _RedisError(Exception):  # type: ignore[no-redef]
        pass


_TICKET_STORE_ERRORS: tuple[type[BaseException], ...] = (_RedisError, OSError)


class TicketStoreUnavailableError(Exception):
    """Raised when the configured ticket store backend fails or times out."""


@dataclass(frozen=True)
class TerminalTicketPayload:
    shell: str
    cols: int
    rows: int
    client_ip: str
    expires_at: float
    scope: str = "terminal"


class TicketStoreBase(ABC):
    backend_name: str = "unknown"

    @abstractmethod
    def issue(
        self,
        *,
        shell: str,
        cols: int,
        rows: int,
        client_ip: str,
        scope: str = "terminal",
    ) -> tuple[str, float]:
        raise NotImplementedError

    @abstractmethod
    def consume(self, token: str) -> TerminalTicketPayload | None:
        raise NotImplementedError


class MemoryTicketStore(TicketStoreBase):
    """Thread-safe, single-use, TTL-enforced in-memory WebSocket ticket store."""

    backend_name = "memory"

    def __init__(
        self,
        ttl_seconds: float = 30.0,
        max_pending: int = 128,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_pending = max_pending
        self._clock = clock_fn or time.monotonic
        self._lock = threading.Lock()
        self._tickets: dict[str, TerminalTicketPayload] = {}

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, v in self._tickets.items() if now > v.expires_at]
        for key in expired:
            del self._tickets[key]

    def issue(
        self,
        *,
        shell: str,
        cols: int,
        rows: int,
        client_ip: str,
        scope: str = "terminal",
    ) -> tuple[str, float]:
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            if len(self._tickets) >= self._max_pending:
                oldest_key = min(
                    self._tickets, key=lambda k: self._tickets[k].expires_at
                )
                del self._tickets[oldest_key]
            token = secrets.token_urlsafe(32)
            self._tickets[token] = TerminalTicketPayload(
                shell=shell,
                cols=cols,
                rows=rows,
                client_ip=client_ip,
                expires_at=now + self._ttl_seconds,
                scope=scope,
            )
        return token, self._ttl_seconds

    def consume(self, token: str) -> TerminalTicketPayload | None:
        if not token:
            return None
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            payload = self._tickets.pop(token, None)
            if payload is None or now > payload.expires_at:
                return None
            return payload


# Backward-compatible alias
TerminalTicketStore = MemoryTicketStore


class RedisTicketStore(TicketStoreBase):
    """
    Multi-worker / multi-node atomic single-use WebSocket ticket store backed by Redis (T-08).

    Uses Redis GETDEL (Redis >= 6.2) with a fallback atomic Lua script so each
    ticket can be consumed at most once across all workers and expires via PEXPIRE.
    """

    backend_name = "redis"
    _LUA_GETDEL = (
        "local val = redis.call('GET', KEYS[1]); "
        "if val then redis.call('DEL', KEYS[1]) end; "
        "return val"
    )

    def __init__(
        self,
        *,
        redis_client: Any = None,
        redis_url: str = "",
        ttl_seconds: float = 30.0,
        key_prefix: str = "lsc:ticket:",
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        if redis_client is None:
            if not redis_url:
                raise ValueError("redis_url is required when redis_client is not provided")
            try:
                import redis as redis_pkg
            except ImportError as exc:
                raise RuntimeError(
                    "The 'redis' package is required for RedisTicketStore"
                ) from exc
            redis_client = redis_pkg.Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_connect_timeout=3.0,
                socket_timeout=3.0,
            )
        self._client = redis_client
        self._ttl_seconds = ttl_seconds
        self._key_prefix = key_prefix
        self._clock = clock_fn or time.time

    def _key(self, token: str) -> str:
        return f"{self._key_prefix}{token}"

    def issue(
        self,
        *,
        shell: str,
        cols: int,
        rows: int,
        client_ip: str,
        scope: str = "terminal",
    ) -> tuple[str, float]:
        token = secrets.token_urlsafe(32)
        payload = TerminalTicketPayload(
            shell=shell,
            cols=cols,
            rows=rows,
            client_ip=client_ip,
            expires_at=self._clock() + self._ttl_seconds,
            scope=scope,
        )
        ttl_ms = max(100, int(self._ttl_seconds * 1000))
        self._client.set(self._key(token), json.dumps(asdict(payload)), px=ttl_ms)
        return token, self._ttl_seconds

    def consume(self, token: str) -> TerminalTicketPayload | None:
        if not token:
            return None
        key = self._key(token)
        raw: Any
        if hasattr(self._client, "getdel"):
            raw = self._client.getdel(key)
        else:
            raw = self._client.eval(self._LUA_GETDEL, 1, key)
        if not raw:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
            payload = TerminalTicketPayload(**data)
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        if self._clock() > payload.expires_at:
            return None
        return payload


async def issue_ticket_async(
    store: TicketStoreBase,
    *,
    shell: str,
    cols: int,
    rows: int,
    client_ip: str,
    scope: str = "terminal",
) -> tuple[str, float]:
    """Issue a WebSocket ticket off the event loop and wrap store backend failures."""
    try:
        if scope == "terminal":
            return await asyncio.to_thread(
                store.issue,
                shell=shell,
                cols=cols,
                rows=rows,
                client_ip=client_ip,
            )
        return await asyncio.to_thread(
            store.issue,
            shell=shell,
            cols=cols,
            rows=rows,
            client_ip=client_ip,
            scope=scope,
        )
    except _TICKET_STORE_ERRORS as exc:
        raise TicketStoreUnavailableError("Ticket store backend is unavailable") from exc


async def consume_ticket_async(
    store: TicketStoreBase,
    token: str,
) -> TerminalTicketPayload | None:
    """Consume a WebSocket ticket off the event loop and wrap store backend failures."""
    try:
        return await asyncio.to_thread(store.consume, token)
    except _TICKET_STORE_ERRORS as exc:
        raise TicketStoreUnavailableError("Ticket store backend is unavailable") from exc


def get_client_ip(request: Request) -> str:
    """Extract client IP address from request, falling back to 'unknown'."""
    return request.client.host if request.client else "unknown"


def validate_bearer_header(auth_header: str, expected_token: str) -> str | None:
    """Validate an Authorization header against expected_token; return None on success or error reason."""
    scheme, _, provided = auth_header.partition(" ")
    provided_token = provided.strip()
    if scheme.lower() != "bearer" or not provided_token:
        return "Missing Bearer token"
    # Encode to UTF-8 bytes so non-ASCII header bytes (decoded as Latin-1) never raise TypeError.
    if not hmac.compare_digest(
        provided_token.encode("utf-8"),
        expected_token.encode("utf-8"),
    ):
        return "Invalid Bearer token"
    return None


def verify_bearer_token(request: Request) -> None:
    """Validate Bearer token against configured API token and audit 401 failures."""
    settings: Settings = request.app.state.settings
    if not settings.api_token:
        raise HTTPException(
            status_code=503,
            detail="Terminal/Control API authentication token is not configured on server",
        )

    auth_header = request.headers.get("authorization", "")
    reason = validate_bearer_header(auth_header, settings.api_token)
    if reason is not None:
        if (audit_store := getattr(request.app.state, "audit_store", None)) is not None:
            audit_store.record(
                category="auth",
                action="bearer_verify",
                target=request.url.path,
                status="denied",
                client_ip=get_client_ip(request),
                detail=reason,
            )
        raise HTTPException(status_code=401, detail=reason)


def verify_optional_telemetry_auth(request: Request) -> None:
    """Require Bearer authentication for telemetry only when configured."""
    settings: Settings = request.app.state.settings
    if getattr(settings, "require_telemetry_auth", False):
        verify_bearer_token(request)


def is_origin_allowed(origin: str | None, allowed_origins: tuple[str, ...]) -> bool:
    if not origin:
        return True
    if "*" in allowed_origins:
        return True
    return origin.rstrip("/") in {o.rstrip("/") for o in allowed_origins}
