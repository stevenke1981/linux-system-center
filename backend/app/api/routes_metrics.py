from __future__ import annotations

from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query, Request

from app.collectors.base import TelemetryProvider
from app.collectors.cached_poller import BackgroundTelemetryPoller
from app.schemas.telemetry import (
    DiskInfo,
    HealthResponse,
    ListeningPortInfo,
    NetworkInfo,
    SystemOverview,
    TelemetryHistoryPoint,
    TelemetryTicketResponse,
)
from app.security.auth import (
    TicketStoreBase,
    get_client_ip,
    issue_ticket_async,
    verify_bearer_token,
    verify_optional_telemetry_auth,
)

router = APIRouter(prefix="/api/v1", tags=["telemetry"])


def get_provider(request: Request) -> TelemetryProvider:
    return request.app.state.provider


@router.get("/health", response_model=HealthResponse)
def health_check(
    request: Request,
    provider: TelemetryProvider = Depends(get_provider),
) -> HealthResponse:
    ticket_store = request.app.state.terminal_tickets
    poller_active = (
        provider.is_running if isinstance(provider, BackgroundTelemetryPoller) else False
    )
    return HealthResponse(
        status="ok",
        provider=provider.provider_name,
        ticket_store=getattr(ticket_store, "backend_name", "memory"),
        poller_active=poller_active,
        timestamp=datetime.now(timezone.utc),
        require_telemetry_auth=getattr(
            request.app.state.settings, "require_telemetry_auth", False
        ),
    )


@router.post(
    "/telemetry/tickets",
    response_model=TelemetryTicketResponse,
    dependencies=[Depends(verify_bearer_token)],
)
async def create_telemetry_ticket(request: Request) -> TelemetryTicketResponse:
    """Issue a single-use WebSocket ticket for authenticated telemetry streaming."""
    store: TicketStoreBase = request.app.state.terminal_tickets
    ticket, ttl = await issue_ticket_async(
        store,
        shell="__telemetry__",
        cols=0,
        rows=0,
        client_ip=get_client_ip(request),
        scope="telemetry",
    )
    return TelemetryTicketResponse(
        ticket=ticket,
        expires_in=ttl,
        ws_path=f"/ws/v1/telemetry?ticket={ticket}",
    )


@router.get(
    "/system/overview",
    response_model=SystemOverview,
    dependencies=[Depends(verify_optional_telemetry_auth)],
)
def system_overview(
    provider: TelemetryProvider = Depends(get_provider),
) -> SystemOverview:
    return provider.get_overview()


@router.get(
    "/system/disks",
    response_model=list[DiskInfo],
    dependencies=[Depends(verify_optional_telemetry_auth)],
)
def system_disks(
    include_virtual: bool = Query(default=False),
    provider: TelemetryProvider = Depends(get_provider),
) -> list[DiskInfo]:
    return provider.get_disks(include_virtual=include_virtual)


@router.get(
    "/system/network",
    response_model=list[NetworkInfo],
    dependencies=[Depends(verify_optional_telemetry_auth)],
)
def system_network(
    provider: TelemetryProvider = Depends(get_provider),
) -> list[NetworkInfo]:
    return provider.get_network()


@router.get(
    "/system/history",
    response_model=list[TelemetryHistoryPoint],
    dependencies=[Depends(verify_optional_telemetry_auth)],
)
def system_history(
    limit: int = Query(default=60, ge=1, le=500),
    provider: TelemetryProvider = Depends(get_provider),
) -> list[TelemetryHistoryPoint]:
    return provider.get_history(limit=limit)


@router.get(
    "/system/ports",
    response_model=list[ListeningPortInfo],
    dependencies=[Depends(verify_optional_telemetry_auth)],
)
def system_ports(
    provider: TelemetryProvider = Depends(get_provider),
) -> list[ListeningPortInfo]:
    return provider.get_ports()
