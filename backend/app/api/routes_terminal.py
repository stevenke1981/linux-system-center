from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.config import Settings
from app.schemas.terminal import (
    TerminalSessionSummary,
    TerminalTicketRequest,
    TerminalTicketResponse,
)
from app.security.audit import record_audit_async
from app.security.auth import (
    TicketStoreBase,
    get_client_ip,
    issue_ticket_async,
    verify_bearer_token,
)
from app.terminal.manager import TerminalSessionManager

router = APIRouter(
    prefix="/api/v1/terminal",
    tags=["terminal"],
    dependencies=[Depends(verify_bearer_token)],
)


@router.post("/tickets", response_model=TerminalTicketResponse)
async def create_terminal_ticket(
    body: TerminalTicketRequest,
    request: Request,
) -> TerminalTicketResponse:
    settings: Settings = request.app.state.settings
    store: TicketStoreBase = request.app.state.terminal_tickets

    requested_shell = (body.shell or settings.terminal_default_shell).strip()
    if requested_shell not in settings.terminal_allowed_shells:
        raise HTTPException(
            status_code=400,
            detail=f"Shell '{requested_shell}' is not in allowed shells list",
        )

    client_ip = get_client_ip(request)
    ticket, ttl = await issue_ticket_async(
        store,
        shell=requested_shell,
        cols=body.cols,
        rows=body.rows,
        client_ip=client_ip,
        scope="terminal",
    )
    return TerminalTicketResponse(
        ticket=ticket,
        expires_in=ttl,
        ws_path=f"/ws/v1/terminal?ticket={ticket}",
    )


@router.get("/sessions", response_model=list[TerminalSessionSummary])
async def list_terminal_sessions(request: Request) -> list[TerminalSessionSummary]:
    manager: TerminalSessionManager = request.app.state.terminal_manager
    return await manager.list_sessions()


@router.delete("/sessions/{session_id}")
async def terminate_terminal_session(
    session_id: str,
    request: Request,
) -> dict[str, str]:
    manager: TerminalSessionManager = request.app.state.terminal_manager
    closed = await manager.close_session(session_id, reason="terminated_by_admin")
    if not closed:
        raise HTTPException(status_code=404, detail="Terminal session not found")
    await record_audit_async(
        request.app.state,
        category="terminal",
        action="terminate",
        target=session_id,
        status="ok",
        client_ip=get_client_ip(request),
        detail="terminated_by_admin",
    )
    return {"status": "terminated", "session_id": session_id}
