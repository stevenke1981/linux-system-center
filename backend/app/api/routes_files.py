from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
import re

from fastapi import APIRouter, Depends, Query, Request, Response

from app.files.base import FileForbiddenError, FileManagerError, FileManagerProvider
from app.schemas.control import ActionResult
from app.schemas.files import (
    DirectoryListing,
    FileContentResponse,
    FileMkdirRequest,
    FileRenameRequest,
    FileUploadRequest,
    FileWriteRequest,
)
from app.security.auth import get_client_ip, verify_bearer_token

router = APIRouter(
    prefix="/api/v1/files",
    tags=["files"],
    dependencies=[Depends(verify_bearer_token)],
)


def get_file_provider(request: Request) -> FileManagerProvider:
    provider = getattr(request.app.state, "file_provider", None)
    if provider is None:
        provider = getattr(request.app.state, "file_manager", None)
    if provider is None:
        return request.app.state.file_provider
    return provider


def _sanitize_download_filename(filename: str) -> str:
    cleaned = re.sub(r'[^\x20-\x7e]|["\\/;]', "_", filename).strip()
    return cleaned or "download"


def _record_file_audit(
    request: Request,
    *,
    action: str,
    target: str,
    status: str,
    detail: str | None = None,
) -> None:
    audit_store = getattr(request.app.state, "audit_store", None)
    if audit_store is None:
        return
    audit_store.record(
        category="file",
        action=action,
        target=target,
        status=status,
        client_ip=get_client_ip(request),
        detail=detail,
    )


def _run_audited_mutation(
    request: Request,
    *,
    action: str,
    target: str,
    fn: Callable[[], ActionResult],
) -> ActionResult:
    try:
        result = fn()
    except FileManagerError as exc:
        status = "denied" if isinstance(exc, FileForbiddenError) else "error"
        _record_file_audit(
            request,
            action=action,
            target=target,
            status=status,
            detail=exc.message,
        )
        raise
    except Exception as exc:
        _record_file_audit(
            request,
            action=action,
            target=target,
            status="error",
            detail=str(exc),
        )
        raise

    _record_file_audit(
        request,
        action=action,
        target=result.target,
        status=result.status,
        detail=result.detail,
    )
    return result


@router.get("/roots", response_model=list[str])
def get_roots(
    files: FileManagerProvider = Depends(get_file_provider),
) -> list[str]:
    return files.roots


@router.get("/list", response_model=DirectoryListing)
def list_directory(
    path: str | None = Query(default=None),
    files: FileManagerProvider = Depends(get_file_provider),
) -> DirectoryListing:
    return files.list_dir(path=path)


@router.get("/read", response_model=FileContentResponse)
def read_file(
    path: str = Query(...),
    files: FileManagerProvider = Depends(get_file_provider),
) -> FileContentResponse:
    return files.read_file(path=path)


@router.post("/write", response_model=ActionResult)
def write_file(
    body: FileWriteRequest,
    request: Request,
    files: FileManagerProvider = Depends(get_file_provider),
) -> ActionResult:
    return _run_audited_mutation(
        request,
        action="write",
        target=body.path,
        fn=lambda: files.write_file(path=body.path, content=body.content),
    )


@router.post("/mkdir", response_model=ActionResult)
def create_directory(
    body: FileMkdirRequest,
    request: Request,
    files: FileManagerProvider = Depends(get_file_provider),
) -> ActionResult:
    return _run_audited_mutation(
        request,
        action="mkdir",
        target=body.path,
        fn=lambda: files.mkdir(path=body.path),
    )


@router.post("/rename", response_model=ActionResult)
def rename_entry(
    body: FileRenameRequest,
    request: Request,
    files: FileManagerProvider = Depends(get_file_provider),
) -> ActionResult:
    return _run_audited_mutation(
        request,
        action="rename",
        target=f"{body.source} -> {body.destination}",
        fn=lambda: files.rename(source=body.source, destination=body.destination),
    )


@router.delete("", response_model=ActionResult)
def delete_entry(
    request: Request,
    path: str = Query(...),
    files: FileManagerProvider = Depends(get_file_provider),
) -> ActionResult:
    return _run_audited_mutation(
        request,
        action="delete",
        target=path,
        fn=lambda: files.delete(path=path),
    )


@router.get("/download")
def download_file(
    path: str = Query(...),
    files: FileManagerProvider = Depends(get_file_provider),
) -> Response:
    filename, data = files.download_file(path=path)
    safe_name = _sanitize_download_filename(filename)
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )


@router.post("/upload", response_model=ActionResult)
def upload_file(
    body: FileUploadRequest,
    request: Request,
    files: FileManagerProvider = Depends(get_file_provider),
) -> ActionResult:
    def _do_upload() -> ActionResult:
        try:
            raw_bytes = base64.b64decode(body.content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise FileManagerError("Invalid base64 payload", str(exc)) from exc
        return files.upload_file(
            path=body.path,
            data=raw_bytes,
            overwrite=body.overwrite,
        )

    return _run_audited_mutation(
        request,
        action="upload",
        target=body.path,
        fn=_do_upload,
    )
