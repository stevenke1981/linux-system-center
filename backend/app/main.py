from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes_control import router as control_router
from app.api.routes_files import router as files_router
from app.api.routes_metrics import router as metrics_router
from app.api.routes_terminal import router as terminal_router
from app.api.ws_metrics import router as ws_router
from app.api.ws_terminal import router as ws_terminal_router
from app.collectors.base import CollectorError, TelemetryProvider
from app.collectors.cached_poller import BackgroundTelemetryPoller
from app.collectors.linux_native import LinuxNativeProvider
from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings, load_settings
from app.control.base import (
    ControlError,
    ControlForbiddenError,
    ControlNotFoundError,
    ControlUnavailableError,
    SystemControlProvider,
)
from app.control.linux_control import LinuxControlProvider
from app.control.mock_control import MockControlProvider
from app.files.base import (
    FileForbiddenError,
    FileManagerError,
    FileManagerProvider,
    FileNotFoundManagerError,
    FileTooLargeError,
)
from app.files.linux_files import LinuxFileProvider
from app.files.mock_files import MockFileProvider
from app.security.audit import AuditLogStore
from app.security.auth import (
    MemoryTicketStore,
    RedisTicketStore,
    TicketStoreBase,
    TicketStoreUnavailableError,
)
from app.terminal.manager import SessionFactory, TerminalSessionManager


def _build_provider(settings: Settings) -> TelemetryProvider:
    if settings.provider_mode == "mock":
        inner: TelemetryProvider = MockLinuxProvider()
    else:
        inner = LinuxNativeProvider(
            proc_path=settings.host_proc_path,
            sys_path=settings.host_sys_path,
            os_release_path=settings.os_release_path,
        )
    return BackgroundTelemetryPoller(
        inner,
        poll_interval=settings.telemetry_poll_interval,
        cache_ttl=settings.telemetry_cache_ttl,
        history_size=settings.telemetry_history_size,
    )


def _build_control_provider(settings: Settings) -> SystemControlProvider:
    if settings.control_mode == "mock":
        return MockControlProvider(
            allow_process_kill=settings.control_allow_process_kill,
            allow_service_mutations=settings.control_allow_service_mutations,
            allowed_units=settings.control_allowed_units,
            allow_container_mutations=settings.control_allow_container_mutations,
        )
    return LinuxControlProvider(
        allow_process_kill=settings.control_allow_process_kill,
        allow_service_mutations=settings.control_allow_service_mutations,
        allowed_units=settings.control_allowed_units,
        allow_container_mutations=settings.control_allow_container_mutations,
        timeout_seconds=settings.command_timeout_seconds,
    )


def _build_file_provider(settings: Settings) -> FileManagerProvider:
    """Build the configured sandboxed file manager backend."""
    provider_cls = (
        MockFileProvider
        if settings.file_manager_mode == "mock"
        else LinuxFileProvider
    )
    return provider_cls(
        roots=settings.file_manager_roots,
        allow_mutations=settings.control_allow_file_mutations,
        max_edit_bytes=settings.file_max_edit_bytes,
        max_transfer_bytes=settings.file_max_transfer_bytes,
    )


def _build_ticket_store(settings: Settings) -> TicketStoreBase:
    if settings.ticket_store_backend == "redis":
        return RedisTicketStore(
            redis_url=settings.redis_url,
            ttl_seconds=settings.terminal_ticket_ttl_seconds,
            key_prefix=settings.redis_key_prefix,
        )
    return MemoryTicketStore(ttl_seconds=settings.terminal_ticket_ttl_seconds)


def _make_file_error_handler(
    status_code: int, code: str
) -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
    """Build a JSON error handler for sandboxed file manager exceptions."""

    async def _handler(_: Request, exc: Exception) -> JSONResponse:
        message = exc.message if isinstance(exc, FileManagerError) else str(exc)
        detail = exc.detail if isinstance(exc, FileManagerError) else None
        return JSONResponse(
            status_code=status_code,
            content={
                "error": {
                    "code": code,
                    "message": message,
                    "detail": detail,
                }
            },
        )

    return _handler


def create_app(
    settings: Settings | None = None,
    provider: TelemetryProvider | None = None,
    ticket_store: TicketStoreBase | None = None,
    session_factory: SessionFactory | None = None,
    control_provider: SystemControlProvider | None = None,
    enable_background_poller: bool = True,
    file_provider: FileManagerProvider | None = None,
    audit_store: AuditLogStore | None = None,
) -> FastAPI:
    resolved_settings = settings or load_settings()
    if provider is not None:
        resolved_provider = provider
    else:
        resolved_provider = _build_provider(resolved_settings)

    resolved_control = control_provider or _build_control_provider(resolved_settings)
    resolved_file_provider = (
        file_provider
        if file_provider is not None
        else _build_file_provider(resolved_settings)
    )
    resolved_ticket_store = ticket_store or _build_ticket_store(resolved_settings)
    resolved_audit_store = (
        audit_store
        if audit_store is not None
        else AuditLogStore(
            max_entries=resolved_settings.audit_log_max_entries,
            log_path=resolved_settings.audit_log_path,
        )
    )
    terminal_manager = TerminalSessionManager(
        settings=resolved_settings,
        session_factory=session_factory,
        audit_store=resolved_audit_store,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if enable_background_poller and isinstance(
            resolved_provider, BackgroundTelemetryPoller
        ):
            await resolved_provider.start()
        try:
            yield
        finally:
            await terminal_manager.close_all(reason="server_shutdown")
            if isinstance(resolved_provider, BackgroundTelemetryPoller):
                await resolved_provider.stop()

    app = FastAPI(
        title="Linux System Center API",
        version="2.0.0",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.provider = resolved_provider
    app.state.control_provider = resolved_control
    app.state.file_provider = resolved_file_provider
    app.state.terminal_tickets = resolved_ticket_store
    app.state.terminal_manager = terminal_manager
    app.state.audit_store = resolved_audit_store

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_settings.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.middleware("http")
    async def security_headers_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; connect-src 'self' ws: wss:; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:",
        )
        return response

    @app.exception_handler(CollectorError)
    async def collector_error_handler(_: Request, exc: CollectorError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "COLLECTOR_UNAVAILABLE",
                    "message": exc.message,
                    "detail": exc.detail,
                }
            },
        )

    @app.exception_handler(TicketStoreUnavailableError)
    async def ticket_store_unavailable_handler(
        _: Request, exc: TicketStoreUnavailableError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "TICKET_STORE_UNAVAILABLE",
                    "message": str(exc),
                    "detail": None,
                }
            },
        )

    @app.exception_handler(ControlForbiddenError)
    async def control_forbidden_handler(
        _: Request, exc: ControlForbiddenError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=403,
            content={
                "error": {
                    "code": "CONTROL_FORBIDDEN",
                    "message": exc.message,
                    "detail": exc.detail,
                }
            },
        )

    @app.exception_handler(ControlNotFoundError)
    async def control_not_found_handler(
        _: Request, exc: ControlNotFoundError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "CONTROL_NOT_FOUND",
                    "message": exc.message,
                    "detail": exc.detail,
                }
            },
        )

    @app.exception_handler(ControlUnavailableError)
    async def control_unavailable_handler(
        _: Request, exc: ControlUnavailableError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "CONTROL_UNAVAILABLE",
                    "message": exc.message,
                    "detail": exc.detail,
                }
            },
        )

    @app.exception_handler(ControlError)
    async def control_error_handler(_: Request, exc: ControlError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "CONTROL_ERROR",
                    "message": exc.message,
                    "detail": exc.detail,
                }
            },
        )

    for exc_cls, status_code, error_code in (
        (FileForbiddenError, 403, "FILE_FORBIDDEN"),
        (FileNotFoundManagerError, 404, "FILE_NOT_FOUND"),
        (FileTooLargeError, 413, "FILE_TOO_LARGE"),
        (FileManagerError, 400, "FILE_ERROR"),
    ):
        app.add_exception_handler(
            exc_cls, _make_file_error_handler(status_code, error_code)
        )

    @app.exception_handler(OSError)
    async def os_error_handler(_: Request, exc: OSError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "COLLECTOR_UNAVAILABLE",
                    "message": "System telemetry source error",
                    "detail": str(exc),
                }
            },
        )

    @app.exception_handler(RuntimeError)
    async def runtime_error_handler(_: Request, exc: RuntimeError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "COLLECTOR_UNAVAILABLE",
                    "message": "System telemetry runtime error",
                    "detail": str(exc),
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Invalid request parameters",
                    "detail": str(exc.errors()),
                }
            },
        )

    @app.exception_handler(HTTPException)
    async def http_error_handler(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": str(exc.detail),
                    "detail": None,
                }
            },
        )

    app.include_router(metrics_router)
    app.include_router(ws_router)
    app.include_router(control_router)
    app.include_router(files_router)
    app.include_router(terminal_router)
    app.include_router(ws_terminal_router)

    frontend_path = Path(resolved_settings.frontend_dir)
    assets_path = frontend_path / "assets"
    index_file = frontend_path / "index.html"
    if assets_path.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_path)), name="assets")
    if index_file.is_file():
        @app.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(index_file)

    return app


app = create_app()
