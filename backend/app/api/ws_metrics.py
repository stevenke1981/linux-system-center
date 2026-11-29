from __future__ import annotations

import asyncio
import json
import math
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.collectors.base import CollectorError, TelemetryProvider
from app.security.audit import record_audit_async
from app.security.auth import (
    TicketStoreBase,
    TicketStoreUnavailableError,
    consume_ticket_async,
    is_origin_allowed,
    validate_bearer_header,
)

router = APIRouter(tags=["telemetry-ws"])


async def _authenticate_telemetry_ws(
    websocket: WebSocket,
    *,
    ticket: str,
) -> tuple[int, str] | None:
    """Validate single-use ticket or Bearer auth when require_telemetry_auth is enabled."""
    settings = websocket.app.state.settings
    client_ip = websocket.client.host if websocket.client else "unknown"
    auth_header = websocket.headers.get("authorization", "")

    if ticket:
        ticket_store: TicketStoreBase | None = getattr(
            websocket.app.state, "terminal_tickets", None
        )
        if ticket_store is None:
            return 1008, "Telemetry ticket store unavailable"
        try:
            payload = await consume_ticket_async(ticket_store, ticket)
        except TicketStoreUnavailableError:
            return 1011, "Ticket store unavailable"
        if payload is None or payload.scope != "telemetry":
            await record_audit_async(
                websocket.app.state,
                category="auth",
                action="ws_ticket_rejected",
                target="/ws/v1/telemetry",
                status="denied",
                client_ip=client_ip,
                detail="Invalid or expired telemetry ticket",
            )
            return 1008, "Invalid or expired telemetry ticket"
        return None

    if auth_header:
        if not settings.api_token:
            return 1008, "Telemetry authentication token not configured"
        reason = validate_bearer_header(auth_header, settings.api_token)
        if reason is not None:
            await record_audit_async(
                websocket.app.state,
                category="auth",
                action="ws_bearer_rejected",
                target="/ws/v1/telemetry",
                status="denied",
                client_ip=client_ip,
                detail=reason,
            )
            return 1008, reason
        return None

    await record_audit_async(
        websocket.app.state,
        category="auth",
        action="ws_auth_rejected",
        target="/ws/v1/telemetry",
        status="denied",
        client_ip=client_ip,
        detail="Missing telemetry authentication ticket",
    )
    return 1008, "Authentication required for telemetry stream"


def _parse_control_message(
    raw: str,
    *,
    min_interval: float,
    max_interval: float,
    current_interval: float,
    current_paused: bool,
) -> tuple[float, bool] | None:
    """Parse dynamic telemetry WebSocket control commands, ignoring unrecognized inputs."""
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None

    msg_type = payload.get("type")
    if msg_type == "set_interval":
        raw_val = payload.get("interval")
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float, str)):
            return None
        try:
            candidate = float(raw_val)
        except ValueError:
            return None
        if not math.isfinite(candidate) or not (min_interval <= candidate <= max_interval):
            return None
        return candidate, current_paused

    if msg_type == "pause":
        if "paused" in payload:
            raw_paused = payload.get("paused")
            if not isinstance(raw_paused, bool):
                return None
            return current_interval, raw_paused
        return current_interval, not current_paused

    return None


@router.websocket("/ws/v1/telemetry")
async def telemetry_stream(
    websocket: WebSocket,
    interval: str = Query(default="2.0"),
    ticket: str = Query(default=""),
) -> None:
    settings = websocket.app.state.settings
    provider: TelemetryProvider = websocket.app.state.provider

    origin = websocket.headers.get("origin")
    if not is_origin_allowed(origin, settings.allowed_origins):
        await websocket.accept()
        await websocket.close(code=1008, reason="Origin not allowed")
        return

    if getattr(settings, "require_telemetry_auth", False):
        auth_err = await _authenticate_telemetry_ws(websocket, ticket=ticket)
        if auth_err is not None:
            code, reason = auth_err
            await websocket.accept()
            await websocket.close(code=code, reason=reason)
            return

    try:
        parsed_interval = float(interval)
    except ValueError:
        await websocket.accept()
        await websocket.close(code=1008, reason="interval must be a valid number")
        return

    if not math.isfinite(parsed_interval) or not (
        settings.ws_min_interval <= parsed_interval <= settings.ws_max_interval
    ):
        await websocket.accept()
        await websocket.close(
            code=1008,
            reason=(
                f"interval must be between {settings.ws_min_interval} "
                f"and {settings.ws_max_interval} seconds"
            ),
        )
        return

    await websocket.accept()
    paused = False
    loop = asyncio.get_running_loop()
    try:
        while True:
            if not paused:
                overview = await asyncio.to_thread(provider.get_overview)
                await websocket.send_json(overview.model_dump(mode="json"))

            deadline = None if paused else (loop.time() + parsed_interval)
            while True:
                try:
                    if paused:
                        raw = await websocket.receive_text()
                    else:
                        assert deadline is not None
                        remaining = deadline - loop.time()
                        if remaining <= 0.0:
                            break
                        raw = await asyncio.wait_for(
                            websocket.receive_text(), timeout=remaining
                        )
                except asyncio.TimeoutError:
                    break

                parsed = _parse_control_message(
                    raw,
                    min_interval=settings.ws_min_interval,
                    max_interval=settings.ws_max_interval,
                    current_interval=parsed_interval,
                    current_paused=paused,
                )
                if parsed is None:
                    continue

                parsed_interval, paused = parsed
                if paused:
                    deadline = None
                    continue
                break
    except WebSocketDisconnect:
        return
    except (CollectorError, OSError, RuntimeError) as exc:
        detail = exc.detail if isinstance(exc, CollectorError) else str(exc)
        try:
            await websocket.send_json(
                {
                    "error": {
                        "code": "COLLECTOR_UNAVAILABLE",
                        "message": "Failed to collect telemetry",
                        "detail": detail,
                    }
                }
            )
            await websocket.close(code=1011, reason="Collector unavailable")
        except Exception:
            return
