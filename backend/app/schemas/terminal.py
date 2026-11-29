from __future__ import annotations

from datetime import datetime
from pydantic import BaseModel, Field

MIN_COLS = 10
MAX_COLS = 500
MIN_ROWS = 5
MAX_ROWS = 200


class TerminalTicketRequest(BaseModel):
    shell: str | None = None
    cols: int = Field(default=80, ge=MIN_COLS, le=MAX_COLS)
    rows: int = Field(default=24, ge=MIN_ROWS, le=MAX_ROWS)


class TerminalTicketResponse(BaseModel):
    ticket: str
    expires_in: float
    ws_path: str


class TerminalSessionSummary(BaseModel):
    session_id: str
    shell: str
    cols: int
    rows: int
    client_ip: str
    pid: int | None = None
    created_at: datetime
    last_activity_at: datetime
