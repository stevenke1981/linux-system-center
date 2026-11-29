from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, Depends, Query, Request

from app.config import Settings
from app.control.base import (
    ControlError,
    ControlForbiddenError,
    SystemControlProvider,
)
from app.schemas.control import (
    ActionResult,
    AuditEvent,
    CapabilitiesResponse,
    ContainerActionRequest,
    ContainerInfo,
    ContainerLogsResponse,
    JournalEntry,
    ProcessInfo,
    ProcessSignalRequest,
    ServiceActionRequest,
    ServiceInfo,
)
from app.security.audit import AuditLogStore
from app.security.auth import get_client_ip, verify_bearer_token

router = APIRouter(
    prefix="/api/v1/control",
    tags=["control"],
    dependencies=[Depends(verify_bearer_token)],
)


def get_control(request: Request) -> SystemControlProvider:
    return request.app.state.control_provider


def _record_audit(
    request: Request,
    *,
    category: str,
    action: str,
    target: str,
    status: str,
    detail: str | None = None,
) -> None:
    """Record an audit event when an AuditLogStore is attached to app state."""
    audit_store: AuditLogStore | None = getattr(request.app.state, "audit_store", None)
    if audit_store is None:
        return
    audit_store.record(
        category=category,
        action=action,
        target=target,
        status=status,
        client_ip=get_client_ip(request),
        detail=detail,
    )


def _execute_audited_action(
    request: Request,
    *,
    category: str,
    action: str,
    target: str,
    fn: Callable[[], ActionResult],
) -> ActionResult:
    """Execute a control mutation and record both success and failure audits."""
    try:
        result = fn()
    except ControlForbiddenError as exc:
        _record_audit(
            request,
            category=category,
            action=action,
            target=target,
            status="denied",
            detail=exc.message,
        )
        raise
    except ControlError as exc:
        _record_audit(
            request,
            category=category,
            action=action,
            target=target,
            status="error",
            detail=exc.message,
        )
        raise

    _record_audit(
        request,
        category=category,
        action=action,
        target=target,
        status=result.status,
        detail=result.detail,
    )
    return result


@router.get("/processes", response_model=list[ProcessInfo])
def list_processes(
    limit: int = Query(default=50, ge=1, le=500),
    search: str | None = Query(default=None),
    control: SystemControlProvider = Depends(get_control),
) -> list[ProcessInfo]:
    return control.list_processes(limit=limit, search=search)


@router.post("/processes/{pid}/signal", response_model=ActionResult)
def signal_process(
    pid: int,
    body: ProcessSignalRequest,
    request: Request,
    control: SystemControlProvider = Depends(get_control),
) -> ActionResult:
    return _execute_audited_action(
        request,
        category="process",
        action=body.signal,
        target=str(pid),
        fn=lambda: control.signal_process(pid=pid, sig_name=body.signal),
    )


@router.get("/services", response_model=list[ServiceInfo])
def list_services(
    search: str | None = Query(default=None),
    control: SystemControlProvider = Depends(get_control),
) -> list[ServiceInfo]:
    return control.list_services(search=search)


@router.post("/services/{unit}/action", response_model=ActionResult)
def manage_service(
    unit: str,
    body: ServiceActionRequest,
    request: Request,
    control: SystemControlProvider = Depends(get_control),
) -> ActionResult:
    return _execute_audited_action(
        request,
        category="service",
        action=body.action,
        target=unit,
        fn=lambda: control.manage_service(unit=unit, action=body.action),
    )


@router.get("/logs", response_model=list[JournalEntry])
def get_logs(
    unit: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    lines: int = Query(default=100, ge=1, le=500),
    since: str | None = Query(default=None),
    control: SystemControlProvider = Depends(get_control),
) -> list[JournalEntry]:
    return control.get_logs(unit=unit, priority=priority, lines=lines, since=since)


@router.get("/containers", response_model=list[ContainerInfo])
def list_containers(
    control: SystemControlProvider = Depends(get_control),
) -> list[ContainerInfo]:
    return control.list_containers()


@router.post("/containers/{container_id}/action", response_model=ActionResult)
def manage_container(
    container_id: str,
    body: ContainerActionRequest,
    request: Request,
    control: SystemControlProvider = Depends(get_control),
) -> ActionResult:
    return _execute_audited_action(
        request,
        category="container",
        action=body.action,
        target=container_id,
        fn=lambda: control.manage_container(
            container_id=container_id, action=body.action
        ),
    )


@router.get("/containers/{container_id}/logs", response_model=ContainerLogsResponse)
def get_container_logs(
    container_id: str,
    tail: int = Query(default=100, ge=1, le=500),
    control: SystemControlProvider = Depends(get_control),
) -> ContainerLogsResponse:
    return control.get_container_logs(container_id=container_id, tail=tail)


@router.get("/audit", response_model=list[AuditEvent])
def list_audit_events(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    category: str | None = Query(default=None),
) -> list[AuditEvent]:
    """Return recent security and control audit events newest-first."""
    audit_store: AuditLogStore | None = getattr(request.app.state, "audit_store", None)
    if audit_store is None:
        return []
    return audit_store.list_events(limit=limit, category=category)


@router.get("/capabilities", response_model=CapabilitiesResponse)
def get_capabilities(request: Request) -> CapabilitiesResponse:
    """Expose effective server runtime modes and policy capabilities."""
    settings: Settings = request.app.state.settings
    ticket_store = getattr(request.app.state, "terminal_tickets", None)
    return CapabilitiesResponse(
        version=request.app.version,
        provider_mode=settings.provider_mode,
        control_mode=settings.control_mode,
        terminal_mode=settings.terminal_mode,
        file_manager_mode=settings.file_manager_mode,
        ticket_store=getattr(ticket_store, "backend_name", "memory"),
        allow_process_kill=settings.control_allow_process_kill,
        allow_service_mutations=settings.control_allow_service_mutations,
        allowed_units=list(settings.control_allowed_units),
        allow_container_mutations=settings.control_allow_container_mutations,
        allow_file_mutations=settings.control_allow_file_mutations,
        file_manager_roots=list(settings.file_manager_roots),
        terminal_default_shell=settings.terminal_default_shell,
        terminal_allowed_shells=list(settings.terminal_allowed_shells),
        terminal_max_sessions=settings.terminal_max_sessions,
    )
