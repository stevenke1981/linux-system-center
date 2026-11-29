from __future__ import annotations

import base64
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.files.base import FileForbiddenError, FileManagerError
from app.files.linux_files import LinuxFileProvider
from app.files.mock_files import MockFileProvider
from app.main import create_app


def _make_files_client(
    *,
    api_token: str = "file-secret",
    allow_mutations: bool = True,
    roots: tuple[str, ...] = ("/etc", "/var/log", "/opt", "/tmp"),
    max_edit_bytes: int = 1_048_576,
    max_transfer_bytes: int = 10_485_760,
    file_provider=None,
) -> tuple[TestClient, object]:
    settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        file_manager_mode="mock",
        api_token=api_token,
        control_allow_file_mutations=allow_mutations,
        file_manager_roots=roots,
        file_max_edit_bytes=max_edit_bytes,
        file_max_transfer_bytes=max_transfer_bytes,
    )
    provider = file_provider or MockFileProvider(
        roots=roots,
        allow_mutations=allow_mutations,
        max_edit_bytes=max_edit_bytes,
        max_transfer_bytes=max_transfer_bytes,
    )
    app = create_app(
        settings=settings,
        provider=MockLinuxProvider(),
        file_provider=provider,
    )
    return TestClient(app), app


def _auth_headers(token: str = "file-secret") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_file_endpoints_require_bearer_auth() -> None:
    unconfigured_client, _ = _make_files_client(api_token="")
    assert unconfigured_client.get("/api/v1/files/roots").status_code == 503

    client, _ = _make_files_client()
    endpoints = [
        ("GET", "/api/v1/files/roots", None),
        ("GET", "/api/v1/files/list", None),
        ("GET", "/api/v1/files/read?path=/etc/hostname", None),
        ("POST", "/api/v1/files/write", {"path": "/tmp/a.txt", "content": "hi"}),
        ("POST", "/api/v1/files/mkdir", {"path": "/tmp/newdir"}),
        (
            "POST",
            "/api/v1/files/rename",
            {"source": "/tmp/a.txt", "destination": "/tmp/b.txt"},
        ),
        (
            "POST",
            "/api/v1/files/upload",
            {
                "path": "/tmp/up.txt",
                "content_base64": base64.b64encode(b"hi").decode("ascii"),
            },
        ),
        ("GET", "/api/v1/files/download?path=/etc/hostname", None),
        ("DELETE", "/api/v1/files?path=/tmp/healthcheck.tmp", None),
    ]
    for method, url, payload in endpoints:
        resp_missing = client.request(method, url, json=payload)
        assert resp_missing.status_code == 401
        resp_wrong = client.request(
            method, url, json=payload, headers=_auth_headers("wrong-token")
        )
        assert resp_wrong.status_code == 401


def test_mock_file_provider_crud_upload_and_download_via_http() -> None:
    client, _ = _make_files_client()
    headers = _auth_headers()

    roots_resp = client.get("/api/v1/files/roots", headers=headers)
    assert roots_resp.status_code == 200
    assert roots_resp.json() == ["/etc", "/var/log", "/opt", "/tmp"]

    default_list = client.get("/api/v1/files/list", headers=headers)
    assert default_list.status_code == 200
    assert default_list.json()["path"] == "/etc"
    assert default_list.json()["parent"] is None

    nested_list = client.get("/api/v1/files/list?path=/etc/nginx", headers=headers)
    assert nested_list.status_code == 200
    assert nested_list.json()["parent"] == "/etc"
    assert any(e["name"] == "nginx.conf" for e in nested_list.json()["entries"])

    read_resp = client.get(
        "/api/v1/files/read?path=/etc/hostname", headers=headers
    )
    assert read_resp.status_code == 200
    read_data = read_resp.json()
    assert read_data["name"] == "hostname"
    assert read_data["content"] == "mock-linux-node\n"
    assert read_data["read_only"] is False

    mkdir_resp = client.post(
        "/api/v1/files/mkdir",
        json={"path": "/tmp/workspace"},
        headers=headers,
    )
    assert mkdir_resp.status_code == 200
    assert mkdir_resp.json()["action"] == "mkdir"

    write_resp = client.post(
        "/api/v1/files/write",
        json={"path": "/tmp/workspace/app.conf", "content": "port=8080\n"},
        headers=headers,
    )
    assert write_resp.status_code == 200
    assert write_resp.json()["action"] == "write"

    read_written = client.get(
        "/api/v1/files/read?path=/tmp/workspace/app.conf", headers=headers
    )
    assert read_written.status_code == 200
    assert read_written.json()["content"] == "port=8080\n"

    rename_resp = client.post(
        "/api/v1/files/rename",
        json={
            "source": "/tmp/workspace/app.conf",
            "destination": "/tmp/workspace/app.v2.conf",
        },
        headers=headers,
    )
    assert rename_resp.status_code == 200
    assert rename_resp.json()["action"] == "rename"
    assert (
        client.get(
            "/api/v1/files/read?path=/tmp/workspace/app.conf", headers=headers
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/api/v1/files/read?path=/tmp/workspace/app.v2.conf", headers=headers
        ).json()["content"]
        == "port=8080\n"
    )

    payload_bytes = b"binary-header:\x01\x02\xffpayload"
    encoded = base64.b64encode(payload_bytes).decode("ascii")
    upload_resp = client.post(
        "/api/v1/files/upload",
        json={
            "path": "/tmp/workspace/blob.bin",
            "content_base64": encoded,
            "overwrite": False,
        },
        headers=headers,
    )
    assert upload_resp.status_code == 200
    assert upload_resp.json()["action"] == "upload"

    conflict_resp = client.post(
        "/api/v1/files/upload",
        json={
            "path": "/tmp/workspace/blob.bin",
            "content_base64": encoded,
            "overwrite": False,
        },
        headers=headers,
    )
    assert conflict_resp.status_code == 400
    assert conflict_resp.json()["error"]["code"] == "FILE_ERROR"

    overwrite_bytes = b"updated-blob"
    overwrite_resp = client.post(
        "/api/v1/files/upload",
        json={
            "path": "/tmp/workspace/blob.bin",
            "content_base64": base64.b64encode(overwrite_bytes).decode("ascii"),
            "overwrite": True,
        },
        headers=headers,
    )
    assert overwrite_resp.status_code == 200

    dl_resp = client.get(
        "/api/v1/files/download?path=/tmp/workspace/blob.bin", headers=headers
    )
    assert dl_resp.status_code == 200
    assert dl_resp.content == overwrite_bytes
    assert dl_resp.headers["content-disposition"] == 'attachment; filename="blob.bin"'

    del_resp = client.delete(
        "/api/v1/files?path=/tmp/workspace", headers=headers
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["action"] == "delete"
    assert (
        client.get("/api/v1/files/list?path=/tmp/workspace", headers=headers).status_code
        == 404
    )


def test_file_security_policies_traversal_roots_and_mutations_flag() -> None:
    client, _ = _make_files_client()
    headers = _auth_headers()

    for bad_path in ("/etc/../root/.ssh", "/etc/../../etc/passwd", "/tmp/a/../b"):
        resp = client.get(f"/api/v1/files/read?path={bad_path}", headers=headers)
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "FILE_FORBIDDEN"

    for outside_path in ("/root/.ssh", "/root/.ssh/id_rsa", "/var/backups/db.sql"):
        resp = client.get(f"/api/v1/files/list?path={outside_path}", headers=headers)
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "FILE_FORBIDDEN"

    del_root = client.delete("/api/v1/files?path=/etc", headers=headers)
    assert del_root.status_code == 403
    assert del_root.json()["error"]["code"] == "FILE_FORBIDDEN"

    write_root = client.post(
        "/api/v1/files/write",
        json={"path": "/etc", "content": "nope"},
        headers=headers,
    )
    assert write_root.status_code == 403

    ro_client, _ = _make_files_client(allow_mutations=False)
    assert (
        ro_client.get("/api/v1/files/read?path=/etc/hostname", headers=headers).json()[
            "read_only"
        ]
        is True
    )
    assert (
        ro_client.get("/api/v1/files/download?path=/etc/hostname", headers=headers).status_code
        == 200
    )

    blocked_calls = [
        ("POST", "/api/v1/files/write", {"path": "/tmp/x.txt", "content": "x"}),
        ("POST", "/api/v1/files/mkdir", {"path": "/tmp/xdir"}),
        (
            "POST",
            "/api/v1/files/rename",
            {"source": "/tmp/healthcheck.tmp", "destination": "/tmp/other.tmp"},
        ),
        (
            "POST",
            "/api/v1/files/upload",
            {
                "path": "/tmp/u.txt",
                "content_base64": base64.b64encode(b"data").decode("ascii"),
            },
        ),
        ("DELETE", "/api/v1/files?path=/tmp/healthcheck.tmp", None),
    ]
    for method, url, payload in blocked_calls:
        resp = ro_client.request(method, url, json=payload, headers=headers)
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "FILE_FORBIDDEN"


def test_file_binary_read_size_caps_and_invalid_base64() -> None:
    client, _ = _make_files_client(max_edit_bytes=32, max_transfer_bytes=64)
    headers = _auth_headers()

    bad_b64 = client.post(
        "/api/v1/files/upload",
        json={
            "path": "/tmp/bad.bin",
            "content_base64": "!!!not-valid-base64!!!",
            "overwrite": True,
        },
        headers=headers,
    )
    assert bad_b64.status_code == 400
    assert bad_b64.json()["error"]["code"] == "FILE_ERROR"

    nul_b64 = base64.b64encode(b"\x7fELF\x00\x01\x02").decode("ascii")
    assert (
        client.post(
            "/api/v1/files/upload",
            json={"path": "/tmp/elf.bin", "content_base64": nul_b64},
            headers=headers,
        ).status_code
        == 200
    )
    binary_read = client.get("/api/v1/files/read?path=/tmp/elf.bin", headers=headers)
    assert binary_read.status_code == 400
    assert binary_read.json()["error"]["code"] == "FILE_ERROR"

    assert (
        client.get("/api/v1/files/download?path=/tmp/elf.bin", headers=headers).status_code
        == 200
    )

    too_big_write = client.post(
        "/api/v1/files/write",
        json={"path": "/tmp/big.txt", "content": "A" * 33},
        headers=headers,
    )
    assert too_big_write.status_code == 413
    assert too_big_write.json()["error"]["code"] == "FILE_TOO_LARGE"

    medium_b64 = base64.b64encode(b"M" * 48).decode("ascii")
    assert (
        client.post(
            "/api/v1/files/upload",
            json={"path": "/tmp/medium.txt", "content_base64": medium_b64},
            headers=headers,
        ).status_code
        == 200
    )
    too_big_read = client.get(
        "/api/v1/files/read?path=/tmp/medium.txt", headers=headers
    )
    assert too_big_read.status_code == 413
    assert too_big_read.json()["error"]["code"] == "FILE_TOO_LARGE"

    too_big_upload = client.post(
        "/api/v1/files/upload",
        json={
            "path": "/tmp/huge.bin",
            "content_base64": base64.b64encode(b"H" * 65).decode("ascii"),
        },
        headers=headers,
    )
    assert too_big_upload.status_code == 413
    assert too_big_upload.json()["error"]["code"] == "FILE_TOO_LARGE"

    dl_cap_client, _ = _make_files_client(max_edit_bytes=64, max_transfer_bytes=16)
    assert (
        dl_cap_client.post(
            "/api/v1/files/write",
            json={"path": "/tmp/over-transfer.txt", "content": "Z" * 32},
            headers=headers,
        ).status_code
        == 200
    )
    too_big_download = dl_cap_client.get(
        "/api/v1/files/download?path=/tmp/over-transfer.txt", headers=headers
    )
    assert too_big_download.status_code == 413
    assert too_big_download.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_linux_file_provider_real_fs_crud_and_boundary_guards(tmp_path: Path) -> None:
    jail_root = tmp_path / "jail"
    jail_root.mkdir()
    outside_file = tmp_path / "outside-secret.txt"
    outside_file.write_text("top-secret", encoding="utf-8")

    provider = LinuxFileProvider(
        roots=[str(jail_root)],
        allow_mutations=True,
        max_edit_bytes=4096,
        max_transfer_bytes=8192,
    )
    client, _ = _make_files_client(
        roots=(str(jail_root),),
        file_provider=provider,
    )
    headers = _auth_headers()

    sub_dir = jail_root / "configs"
    assert (
        client.post(
            "/api/v1/files/mkdir",
            json={"path": str(sub_dir)},
            headers=headers,
        ).status_code
        == 200
    )
    assert sub_dir.is_dir()

    cfg_file = sub_dir / "service.conf"
    assert (
        client.post(
            "/api/v1/files/write",
            json={"path": str(cfg_file), "content": "workers=4\n"},
            headers=headers,
        ).status_code
        == 200
    )
    read_cfg = client.get(
        f"/api/v1/files/read", params={"path": str(cfg_file)}, headers=headers
    )
    assert read_cfg.status_code == 200
    assert read_cfg.json()["content"] == "workers=4\n"

    listed = client.get(
        "/api/v1/files/list", params={"path": str(sub_dir)}, headers=headers
    )
    assert listed.status_code == 200
    assert [e["name"] for e in listed.json()["entries"]] == ["service.conf"]

    renamed_file = sub_dir / "service.prod.conf"
    assert (
        client.post(
            "/api/v1/files/rename",
            json={"source": str(cfg_file), "destination": str(renamed_file)},
            headers=headers,
        ).status_code
        == 200
    )
    assert not cfg_file.exists()
    assert renamed_file.read_text(encoding="utf-8") == "workers=4\n"

    uploaded_path = jail_root / "archive.bin"
    raw_blob = b"\x00\x01linux-provider-blob\xff"
    assert (
        client.post(
            "/api/v1/files/upload",
            json={
                "path": str(uploaded_path),
                "content_base64": base64.b64encode(raw_blob).decode("ascii"),
            },
            headers=headers,
        ).status_code
        == 200
    )
    dl = client.get(
        "/api/v1/files/download", params={"path": str(uploaded_path)}, headers=headers
    )
    assert dl.status_code == 200
    assert dl.content == raw_blob

    # Traversal, outside-root, and deleting root must always be rejected with 403
    traversal_path = f"{jail_root}{os.sep}..{os.sep}outside-secret.txt"
    with pytest.raises(FileForbiddenError):
        provider.read_file(traversal_path)
    assert (
        client.get(
            "/api/v1/files/read", params={"path": traversal_path}, headers=headers
        ).status_code
        == 403
    )

    with pytest.raises(FileForbiddenError):
        provider.read_file(str(outside_file))
    assert (
        client.get(
            "/api/v1/files/read", params={"path": str(outside_file)}, headers=headers
        ).status_code
        == 403
    )

    with pytest.raises(FileForbiddenError):
        provider.delete(str(jail_root))
    assert (
        client.delete(
            "/api/v1/files", params={"path": str(jail_root)}, headers=headers
        ).status_code
        == 403
    )

    # Deleting directory and file removes them on disk
    assert (
        client.delete(
            "/api/v1/files", params={"path": str(uploaded_path)}, headers=headers
        ).status_code
        == 200
    )
    assert not uploaded_path.exists()
    assert (
        client.delete(
            "/api/v1/files", params={"path": str(sub_dir)}, headers=headers
        ).status_code
        == 200
    )
    assert not sub_dir.exists()


def test_linux_file_provider_symlink_escape(tmp_path: Path) -> None:
    jail_root = tmp_path / "jail"
    outside_dir = tmp_path / "outside"
    jail_root.mkdir()
    outside_dir.mkdir()
    outside_secret = outside_dir / "secret.txt"
    outside_secret.write_text("do-not-leak", encoding="utf-8")

    escape_file_link = jail_root / "escape.txt"
    escape_dir_link = jail_root / "escape_dir"
    try:
        os.symlink(outside_secret, escape_file_link)
        os.symlink(outside_dir, escape_dir_link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"OS privilege prevents creating symlinks: {exc}")

    provider = LinuxFileProvider(roots=[str(jail_root)])
    with pytest.raises(FileForbiddenError):
        provider.read_file(str(escape_file_link))
    with pytest.raises(FileForbiddenError):
        provider.read_file(str(escape_dir_link / "secret.txt"))
    with pytest.raises(FileForbiddenError):
        provider.list_dir(str(escape_dir_link))
    with pytest.raises(FileForbiddenError):
        provider.write_file(str(escape_dir_link / "pwn.txt"), "x")

    # Sanity check: internal symlink inside root is unlinked safely on delete
    internal_target = jail_root / "real.txt"
    internal_target.write_text("safe", encoding="utf-8")
    internal_link = jail_root / "link.txt"
    os.symlink(internal_target, internal_link)
    try:
        listing = provider.list_dir(str(jail_root))
    except FileManagerError as exc:
        pytest.fail(f"Unexpected FileManagerError listing internal symlink: {exc}")
    link_entry = next(e for e in listing.entries if e.name == "link.txt")
    assert link_entry.is_symlink is True
    provider.delete(str(internal_link))
    assert not internal_link.exists()
    assert internal_target.exists()
