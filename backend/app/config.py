from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


def _parse_csv(raw: str, default: tuple[str, ...]) -> tuple[str, ...]:
    items = tuple(item.strip() for item in raw.split(",") if item.strip())
    return items or default


def _parse_bool(raw: str, default: bool) -> bool:
    cleaned = raw.strip().lower()
    if not cleaned:
        return default
    return cleaned in {"1", "true", "yes", "on"}


def _parse_int(name: str, default: int, minimum: int) -> int:
    raw = os.getenv(name, "").strip()
    value = int(raw) if raw else default
    return max(minimum, value)


@dataclass(frozen=True)
class Settings:
    # Telemetry & Poller (T-01 + T-08)
    provider_mode: str = "linux"
    host_proc_path: str = "/proc"
    host_sys_path: str = "/sys"
    os_release_path: str = "/etc/os-release"
    ws_min_interval: float = 1.0
    ws_max_interval: float = 60.0
    ws_default_interval: float = 2.0
    telemetry_poll_interval: float = 1.0
    telemetry_cache_ttl: float = 0.75
    telemetry_history_size: int = 120

    # Security & Terminal (T-03 + T-08)
    api_token: str = ""
    require_telemetry_auth: bool = False
    allowed_origins: tuple[str, ...] = (
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    )
    ticket_store_backend: str = "memory"  # "memory" | "redis"
    redis_url: str = ""
    redis_key_prefix: str = "lsc:ticket:"
    terminal_mode: str = "linux"  # "linux" | "mock"
    terminal_default_shell: str = "/bin/bash"
    terminal_allowed_shells: tuple[str, ...] = ("/bin/bash", "/bin/sh")
    terminal_max_sessions: int = 4
    terminal_idle_timeout_seconds: float = 600.0
    terminal_ticket_ttl_seconds: float = 30.0
    terminal_max_input_bytes: int = 4096
    audit_log_max_entries: int = 500
    audit_log_path: str = ""

    # System Control & File Manager (T-02 + v2.0)
    control_mode: str = "linux"
    control_allow_process_kill: bool = True
    control_allow_service_mutations: bool = True
    control_allowed_units: tuple[str, ...] = ()
    control_allow_container_mutations: bool = True
    control_allow_file_mutations: bool = True
    file_manager_mode: str = "linux"
    file_manager_roots: tuple[str, ...] = ("/etc", "/var/log", "/opt", "/tmp")
    file_max_edit_bytes: int = 1_048_576
    file_max_transfer_bytes: int = 10_485_760
    command_timeout_seconds: float = 5.0

    # Frontend static assets (T-04 + T-07)
    frontend_dir: str = str(Path(__file__).resolve().parents[2] / "frontend")


def load_settings() -> Settings:
    provider_mode = os.getenv("PROVIDER_MODE", "linux").strip().lower() or "linux"
    terminal_mode = (
        os.getenv("TERMINAL_MODE", provider_mode).strip().lower() or provider_mode
    )
    control_mode = (
        os.getenv("CONTROL_MODE", provider_mode).strip().lower() or provider_mode
    )
    file_manager_mode = (
        os.getenv("FILE_MANAGER_MODE", control_mode).strip().lower() or control_mode
    )
    redis_url = os.getenv("REDIS_URL", "").strip()
    default_ticket_backend = "redis" if redis_url else "memory"
    ticket_backend = (
        os.getenv("TICKET_STORE_BACKEND", default_ticket_backend).strip().lower()
    )
    allowed_units_raw = os.getenv("CONTROL_ALLOWED_UNITS", "")
    allowed_units = tuple(
        u.strip() for u in allowed_units_raw.split(",") if u.strip()
    )
    return Settings(
        provider_mode=provider_mode,
        host_proc_path=os.getenv("HOST_PROC_PATH", "/proc"),
        host_sys_path=os.getenv("HOST_SYS_PATH", "/sys"),
        os_release_path=os.getenv("OS_RELEASE_PATH", "/etc/os-release"),
        telemetry_poll_interval=max(
            0.25, float(os.getenv("TELEMETRY_POLL_INTERVAL", "1.0"))
        ),
        telemetry_cache_ttl=max(
            0.1, float(os.getenv("TELEMETRY_CACHE_TTL", "0.75"))
        ),
        telemetry_history_size=_parse_int("TELEMETRY_HISTORY_SIZE", 120, 10),
        api_token=os.getenv("API_TOKEN", "").strip(),
        require_telemetry_auth=_parse_bool(
            os.getenv("REQUIRE_TELEMETRY_AUTH", ""), False
        ),
        allowed_origins=_parse_csv(
            os.getenv("ALLOWED_ORIGINS", ""),
            ("http://localhost:8000", "http://127.0.0.1:8000"),
        ),
        ticket_store_backend=ticket_backend,
        redis_url=redis_url,
        redis_key_prefix=os.getenv("REDIS_KEY_PREFIX", "lsc:ticket:").strip()
        or "lsc:ticket:",
        terminal_mode=terminal_mode,
        terminal_default_shell=os.getenv("TERMINAL_DEFAULT_SHELL", "/bin/bash").strip(),
        terminal_allowed_shells=_parse_csv(
            os.getenv("TERMINAL_ALLOWED_SHELLS", ""),
            ("/bin/bash", "/bin/sh"),
        ),
        terminal_max_sessions=max(1, int(os.getenv("TERMINAL_MAX_SESSIONS", "4"))),
        terminal_idle_timeout_seconds=max(
            0.1, float(os.getenv("TERMINAL_IDLE_TIMEOUT_SECONDS", "600"))
        ),
        terminal_ticket_ttl_seconds=max(
            1.0, float(os.getenv("TERMINAL_TICKET_TTL_SECONDS", "30"))
        ),
        terminal_max_input_bytes=max(
            64, int(os.getenv("TERMINAL_MAX_INPUT_BYTES", "4096"))
        ),
        audit_log_max_entries=_parse_int("AUDIT_LOG_MAX_ENTRIES", 500, 10),
        audit_log_path=os.getenv("AUDIT_LOG_PATH", "").strip(),
        control_mode=control_mode,
        control_allow_process_kill=_parse_bool(
            os.getenv("CONTROL_ALLOW_PROCESS_KILL", ""), True
        ),
        control_allow_service_mutations=_parse_bool(
            os.getenv("CONTROL_ALLOW_SERVICE_MUTATIONS", ""), True
        ),
        control_allowed_units=allowed_units,
        control_allow_container_mutations=_parse_bool(
            os.getenv("CONTROL_ALLOW_CONTAINER_MUTATIONS", ""), True
        ),
        control_allow_file_mutations=_parse_bool(
            os.getenv("CONTROL_ALLOW_FILE_MUTATIONS", ""), True
        ),
        file_manager_mode=file_manager_mode,
        file_manager_roots=_parse_csv(
            os.getenv("FILE_MANAGER_ROOTS", ""),
            ("/etc", "/var/log", "/opt", "/tmp"),
        ),
        file_max_edit_bytes=_parse_int("FILE_MAX_EDIT_BYTES", 1_048_576, 1024),
        file_max_transfer_bytes=_parse_int("FILE_MAX_TRANSFER_BYTES", 10_485_760, 1024),
        command_timeout_seconds=max(
            1.0, float(os.getenv("COMMAND_TIMEOUT_SECONDS", "5.0"))
        ),
        frontend_dir=os.getenv(
            "FRONTEND_DIR",
            str(Path(__file__).resolve().parents[2] / "frontend"),
        ),
    )
