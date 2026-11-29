from __future__ import annotations

from datetime import datetime
from pydantic import BaseModel, Field


class FileEntry(BaseModel):
    name: str
    path: str
    is_dir: bool
    is_symlink: bool
    size: int = Field(ge=0)
    mode: str
    modified_at: datetime


class DirectoryListing(BaseModel):
    path: str
    parent: str | None = None
    roots: list[str]
    entries: list[FileEntry]


class FileContentResponse(BaseModel):
    path: str
    name: str
    size: int = Field(ge=0)
    encoding: str = "utf-8"
    content: str
    truncated: bool = False
    read_only: bool = False


class FileWriteRequest(BaseModel):
    path: str
    content: str


class FileMkdirRequest(BaseModel):
    path: str


class FileRenameRequest(BaseModel):
    source: str
    destination: str


class FileUploadRequest(BaseModel):
    path: str
    content_base64: str
    overwrite: bool = False
