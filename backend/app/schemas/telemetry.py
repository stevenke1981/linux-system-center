from __future__ import annotations

from datetime import datetime
from pydantic import BaseModel, Field


class HostInfo(BaseModel):
    hostname: str
    os: str
    kernel: str
    arch: str
    uptime_seconds: float = Field(ge=0.0)
    cpu_model: str | None = None
    temperature_c: float | None = None


class CpuInfo(BaseModel):
    usage_percent: float = Field(ge=0.0, le=100.0)
    per_core_percent: list[float]
    load_avg: tuple[float, float, float]
    logical_cores: int = Field(ge=1)


class MemoryInfo(BaseModel):
    total_bytes: int = Field(ge=0)
    available_bytes: int = Field(ge=0)
    used_bytes: int = Field(ge=0)
    usage_percent: float = Field(ge=0.0, le=100.0)
    swap_total_bytes: int = Field(ge=0)
    swap_used_bytes: int = Field(ge=0)


class DiskInfo(BaseModel):
    device: str
    mountpoint: str
    fstype: str
    total_bytes: int = Field(ge=0)
    used_bytes: int = Field(ge=0)
    free_bytes: int = Field(ge=0)
    usage_percent: float = Field(ge=0.0, le=100.0)


class NetworkInfo(BaseModel):
    interface: str
    is_up: bool
    rx_bytes_total: int = Field(ge=0)
    tx_bytes_total: int = Field(ge=0)
    rx_bytes_per_sec: float = Field(ge=0.0)
    tx_bytes_per_sec: float = Field(ge=0.0)


class SystemOverview(BaseModel):
    timestamp: datetime
    host: HostInfo
    cpu: CpuInfo
    memory: MemoryInfo
    disks: list[DiskInfo]
    network: list[NetworkInfo]


class TelemetryHistoryPoint(BaseModel):
    timestamp: datetime
    cpu_percent: float = Field(ge=0.0, le=100.0)
    memory_percent: float = Field(ge=0.0, le=100.0)
    rx_bytes_per_sec: float = Field(ge=0.0)
    tx_bytes_per_sec: float = Field(ge=0.0)
    load_1m: float = Field(ge=0.0)


class ListeningPortInfo(BaseModel):
    protocol: str
    local_address: str
    local_port: int = Field(ge=0, le=65535)
    state: str
    inode: str = ""
    process: str | None = None


class HealthResponse(BaseModel):
    status: str
    provider: str
    ticket_store: str
    poller_active: bool
    timestamp: datetime
    require_telemetry_auth: bool = False


class TelemetryTicketResponse(BaseModel):
    ticket: str
    expires_in: float
    ws_path: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    detail: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail
