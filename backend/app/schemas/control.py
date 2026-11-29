from __future__ import annotations

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field


class ProcessInfo(BaseModel):
    pid: int = Field(ge=1)
    ppid: int = Field(ge=0)
    user: str
    name: str
    state: str
    cpu_percent: float = Field(ge=0.0)
    memory_bytes: int = Field(ge=0)
    cmdline: str


class ProcessSignalRequest(BaseModel):
    signal: Literal["SIGTERM", "SIGKILL", "SIGHUP"] = "SIGTERM"


class ServiceInfo(BaseModel):
    unit: str
    load_state: str
    active_state: str
    sub_state: str
    description: str


class ServiceActionRequest(BaseModel):
    action: Literal["start", "stop", "restart", "reload"]


class JournalEntry(BaseModel):
    timestamp: str
    unit: str
    priority: str
    message: str


class ContainerInfo(BaseModel):
    id: str
    name: str
    image: str
    status: str
    state: str
    ports: str


class ContainerActionRequest(BaseModel):
    action: Literal["start", "stop", "restart"]


class ContainerLogsResponse(BaseModel):
    container_id: str
    lines: list[str]


class ActionResult(BaseModel):
    status: str
    target: str
    action: str
    detail: str | None = None


class AuditEvent(BaseModel):
    id: str
    timestamp: datetime
    category: str
    action: str
    target: str
    status: str
    client_ip: str
    detail: str | None = None


class CapabilitiesResponse(BaseModel):
    version: str
    provider_mode: str
    control_mode: str
    terminal_mode: str
    file_manager_mode: str
    ticket_store: str
    allow_process_kill: bool
    allow_service_mutations: bool
    allowed_units: list[str]
    allow_container_mutations: bool
    allow_file_mutations: bool
    file_manager_roots: list[str]
    terminal_default_shell: str
    terminal_allowed_shells: list[str]
    terminal_max_sessions: int
