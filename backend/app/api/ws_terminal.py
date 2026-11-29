from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import time

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.config import Settings
from app.schemas.terminal import MAX_COLS, MAX_ROWS, MIN_COLS, MIN_ROWS
from app.security.audit import record_audit_async
from app.security.auth import (
    TicketStoreBase,
    TicketStoreUnavailableError,
    consume_ticket_async,
    is_origin_allowed,
)
from app.terminal.base import TerminalQuotaExceededError, TerminalUnavailableError
from app.terminal.manager import TerminalSessionManager

router = APIRouter(tags=["terminal-ws"])


@router.websocket("/ws/v1/terminal")
async def terminal_websocket(
    websocket: WebSocket,
    ticket: str = Query(default=""),
) -> None:
    settings: Settings = websocket.app.state.settings
    ticket_store: TicketStoreBase = websocket.app.state.terminal_tickets
    manager: TerminalSessionManager = websocket.app.state.terminal_manager

    origin = websocket.headers.get("origin")
    if not is_origin_allowed(origin, settings.allowed_origins):
        await websocket.accept()
        await websocket.close(code=1008, reason="Origin not allowed")
        return

    try:
        payload = await consume_ticket_async(ticket_store, ticket)
    except TicketStoreUnavailableError:
        await websocket.accept()
        await websocket.close(code=1011, reason="Ticket store unavailable")
        return

    if payload is None or payload.scope != "terminal":
        client_ip = websocket.client.host if websocket.client else "unknown"
        await record_audit_async(
            websocket.app.state,
            category="terminal",
            action="ws_ticket_rejected",
            target="/ws/v1/terminal",
            status="denied",
            client_ip=client_ip,
            detail="Invalid or expired terminal ticket",
        )
        await websocket.accept()
        await websocket.close(code=1008, reason="Invalid or expired terminal ticket")
        return

    client_ip = websocket.client.host if websocket.client else payload.client_ip
    try:
        managed = await manager.create_session(
            shell=payload.shell,
            cols=payload.cols,
            rows=payload.rows,
            client_ip=client_ip,
        )
    except TerminalQuotaExceededError:
        await websocket.accept()
        await websocket.close(code=1013, reason="Max concurrent terminal sessions reached")
        return
    except TerminalUnavailableError as exc:
        await websocket.accept()
        await websocket.close(code=1011, reason=str(exc))
        return

    close_reason = "client_disconnected"
    idle_timeout = settings.terminal_idle_timeout_seconds
    last_input_ts = time.monotonic()

    async def send_error(code: str, message: str) -> None:
        await websocket.send_json({"type": "error", "code": code, "message": message})

    async def close_idle_timeout() -> None:
        nonlocal close_reason
        close_reason = "idle_timeout"
        with suppress(Exception):
            await websocket.send_json(
                {"type": "exit", "code": None, "reason": "idle_timeout"}
            )
            await websocket.close(code=4000, reason="Session idle timeout")

    async def pty_to_ws() -> None:
        nonlocal close_reason
        try:
            while True:
                chunk = await managed.session.read()
                if chunk is None:
                    final_reason = managed.close_reason or "process_exited"
                    close_reason = final_reason
                    with suppress(Exception):
                        await websocket.send_json(
                            {
                                "type": "exit",
                                "code": managed.session.exit_code,
                                "reason": final_reason,
                            }
                        )
                        await websocket.close(code=1000, reason=final_reason)
                    return
                await websocket.send_json({"type": "output", "data": chunk})
        except WebSocketDisconnect:
            close_reason = "client_disconnected"
        except (TimeoutError, OSError, RuntimeError):
            close_reason = "io_error"
            with suppress(Exception):
                await websocket.close(code=1011, reason="Terminal I/O error")

    async def ws_to_pty() -> None:
        nonlocal close_reason, last_input_ts
        while True:
            remaining = idle_timeout - (time.monotonic() - last_input_ts)
            if remaining <= 0:
                await close_idle_timeout()
                return

            try:
                raw_text = await asyncio.wait_for(
                    websocket.receive_text(), timeout=remaining
                )
            except asyncio.TimeoutError:
                await close_idle_timeout()
                return
            except WebSocketDisconnect:
                close_reason = "client_disconnected"
                return
            except (OSError, RuntimeError):
                close_reason = "io_error"
                with suppress(Exception):
                    await websocket.close(code=1011, reason="Terminal I/O error")
                return

            if len(raw_text.encode("utf-8")) > settings.terminal_max_input_bytes:
                close_reason = "payload_too_large"
                with suppress(Exception):
                    await send_error(
                        "PAYLOAD_TOO_LARGE",
                        "Input frame exceeds maximum allowed size",
                    )
                    await websocket.close(code=1009, reason="Payload too large")
                return

            try:
                msg = json.loads(raw_text)
            except json.JSONDecodeError:
                with suppress(WebSocketDisconnect, OSError, RuntimeError):
                    await send_error("INVALID_JSON", "Message must be valid JSON")
                continue

            if not isinstance(msg, dict):
                with suppress(WebSocketDisconnect, OSError, RuntimeError):
                    await send_error("INVALID_FRAME", "Message must be a JSON object")
                continue

            msg_type = msg.get("type")
            try:
                if msg_type == "ping":
                    await websocket.send_json({"type": "pong"})
                elif msg_type == "input":
                    data = msg.get("data")
                    if not isinstance(data, str):
                        await send_error("INVALID_INPUT", "Field 'data' must be a string")
                        continue
                    last_input_ts = time.monotonic()
                    await manager.touch_activity(managed.session_id)
                    await managed.session.write(data)
                elif msg_type == "resize":
                    cols = msg.get("cols")
                    rows = msg.get("rows")
                    if (
                        isinstance(cols, bool)
                        or isinstance(rows, bool)
                        or not isinstance(cols, int)
                        or not isinstance(rows, int)
                        or not (MIN_COLS <= cols <= MAX_COLS)
                        or not (MIN_ROWS <= rows <= MAX_ROWS)
                    ):
                        await send_error(
                            "INVALID_RESIZE",
                            (
                                f"cols must be {MIN_COLS}..{MAX_COLS} "
                                f"and rows must be {MIN_ROWS}..{MAX_ROWS}"
                            ),
                        )
                        continue
                    last_input_ts = time.monotonic()
                    await manager.resize_session(managed.session_id, cols, rows)
                else:
                    await send_error(
                        "UNKNOWN_MESSAGE_TYPE",
                        f"Unsupported message type: {msg_type}",
                    )
            except WebSocketDisconnect:
                close_reason = "client_disconnected"
                return
            except TimeoutError:
                close_reason = "pty_write_timeout"
                with suppress(Exception):
                    await send_error("PTY_WRITE_TIMEOUT", "Terminal write timed out")
                    await websocket.close(code=1011, reason="Terminal write timeout")
                return
            except (OSError, RuntimeError):
                close_reason = "io_error"
                with suppress(Exception):
                    await websocket.close(code=1011, reason="Terminal I/O error")
                return

    try:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "ready",
                "session_id": managed.session_id,
                "shell": managed.shell,
                "cols": managed.cols,
                "rows": managed.rows,
            }
        )

        read_task = asyncio.create_task(pty_to_ws())
        write_task = asyncio.create_task(ws_to_pty())
        done, pending = await asyncio.wait(
            {read_task, write_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        for task in done:
            with suppress(
                WebSocketDisconnect,
                asyncio.CancelledError,
                TimeoutError,
                OSError,
                RuntimeError,
            ):
                task.result()
    except WebSocketDisconnect:
        close_reason = "client_disconnected"
    except (TimeoutError, OSError, RuntimeError):
        close_reason = "io_error"
        with suppress(Exception):
            await websocket.close(code=1011, reason="Terminal I/O error")
    finally:
        await manager.close_session(managed.session_id, reason=close_reason)
