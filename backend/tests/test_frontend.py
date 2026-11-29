from pathlib import Path
import re

from fastapi.testclient import TestClient
import pytest

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.main import create_app


MODULAR_JS_PATHS: tuple[str, ...] = (
    "/assets/js/api.js",
    "/assets/js/ui.js",
    "/assets/js/overview.js",
    "/assets/js/control.js",
    "/assets/js/files.js",
    "/assets/js/terminal.js",
    "/assets/js/audit.js",
)

VENDOR_ASSET_FILENAMES: tuple[str, ...] = (
    "chart.umd.min.js",
    "xterm.js",
    "xterm.css",
    "addon-fit.js",
)

FORBIDDEN_JS_PATTERNS: tuple[str, ...] = (
    ".innerHTML",
    ".outerHTML",
    "insertAdjacentHTML",
    "eval(",
)


def _create_frontend_test_app():
    """Create a FastAPI app configured in mock mode for frontend QA tests."""
    return create_app(
        settings=Settings(provider_mode="mock", terminal_mode="mock", control_mode="mock"),
        provider=MockLinuxProvider(),
    )


def test_frontend_routes_airgap_and_xss_safety() -> None:
    app = create_app(
        settings=Settings(provider_mode="mock", terminal_mode="mock", control_mode="mock"),
        provider=MockLinuxProvider(),
    )
    client = TestClient(app)

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "text/html" in index_resp.headers["content-type"]
    assert "Linux System Center" in index_resp.text
    assert 'id="terminal-mount"' in index_resp.text
    # T-07 Air-gap guarantee: zero external CDN references
    assert "https://cdn." not in index_resp.text
    assert "http://cdn." not in index_resp.text

    js_resp = client.get("/assets/app.js")
    assert js_resp.status_code == 200
    assert "connectTelemetryWs" in js_resp.text
    assert ".innerHTML" not in js_resp.text

    css_resp = client.get("/assets/styles.css")
    assert css_resp.status_code == 200

    health_resp = client.get("/api/v1/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"


@pytest.mark.parametrize("js_path", ["/assets/app.js", *MODULAR_JS_PATHS])
def test_all_frontend_js_modules_served_and_xss_safe(js_path: str) -> None:
    """Verify every frontend JS entrypoint and module is served cleanly without unsafe DOM sinks."""
    client = TestClient(_create_frontend_test_app())
    resp = client.get(js_path)
    assert resp.status_code == 200
    assert len(resp.text.strip()) > 0

    for forbidden in FORBIDDEN_JS_PATTERNS:
        assert forbidden not in resp.text, f"Forbidden pattern '{forbidden}' found in {js_path}"
    assert not re.search(r"\beval\s*\(", resp.text), f"eval() call found in {js_path}"
    assert "new Function" not in resp.text, f"new Function found in {js_path}"


def test_modular_js_test_list_covers_disk_modules() -> None:
    """Ensure every JS module present under frontend/assets/js is covered by XSS checks."""
    app = _create_frontend_test_app()
    js_dir = Path(app.state.settings.frontend_dir) / "assets" / "js"
    assert js_dir.is_dir()
    on_disk = {f"/assets/js/{p.name}" for p in js_dir.glob("*.js")}
    assert on_disk == set(MODULAR_JS_PATHS)


def test_index_html_zero_inline_handlers_and_v2_airgap() -> None:
    """Verify index.html has zero inline event handlers or external CDN dependencies."""
    client = TestClient(_create_frontend_test_app())
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    lower_html = html.lower()

    assert "onerror=" not in lower_html
    assert "onclick=" not in lower_html
    inline_handlers = re.findall(r"\bon[a-z]+\s*=", html, flags=re.IGNORECASE)
    assert inline_handlers == []
    assert "javascript:" not in lower_html
    assert "https://cdn." not in lower_html
    assert "http://cdn." not in lower_html
    assert 'src="/assets/app.js"' in html


def test_frontend_security_headers_on_root() -> None:
    """Verify mandatory hardening headers are attached to root HTML responses."""
    client = TestClient(_create_frontend_test_app())
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert resp.headers.get("referrer-policy") == "no-referrer"

    csp = resp.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "connect-src 'self' ws: wss:" in csp
    assert "'unsafe-eval'" not in csp


@pytest.mark.parametrize("filename", VENDOR_ASSET_FILENAMES)
def test_vendor_assets_served_when_present(filename: str) -> None:
    """Verify self-hosted vendor assets return HTTP 200 whenever present on disk."""
    app = _create_frontend_test_app()
    frontend_dir = Path(app.state.settings.frontend_dir)
    assert frontend_dir.is_dir()

    vendor_path = frontend_dir / "assets" / "vendor" / filename
    if vendor_path.is_file():
        client = TestClient(app)
        resp = client.get(f"/assets/vendor/{filename}")
        assert resp.status_code == 200
        assert len(resp.content) > 0
