from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time

from fastapi.testclient import TestClient

from app.collectors.base import TelemetryProvider
from app.collectors.cached_poller import BackgroundTelemetryPoller
from app.collectors.linux_native import LinuxNativeProvider
from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings, load_settings
from app.main import create_app
from app.schemas.telemetry import (
    DiskInfo,
    HostInfo,
    ListeningPortInfo,
    NetworkInfo,
    SystemOverview,
    TelemetryHistoryPoint,
)


@dataclass
class _FakeStatVFS:
    f_bsize: int = 4096
    f_frsize: int = 4096
    f_blocks: int = 1000
    f_bfree: int = 400
    f_bavail: int = 350


class _MinimalProvider(TelemetryProvider):
    provider_name = "minimal"

    def get_overview(self) -> SystemOverview:
        raise NotImplementedError

    def get_disks(self, include_virtual: bool = False) -> list[DiskInfo]:
        return []

    def get_network(self) -> list[NetworkInfo]:
        return []


def _seed_minimal_proc(tmp_path: Path) -> tuple[Path, Path, Path]:
    proc = tmp_path / "proc"
    sys_dir = tmp_path / "sys"
    net_eth0 = sys_dir / "class" / "net" / "eth0"
    (proc / "net").mkdir(parents=True)
    net_eth0.mkdir(parents=True)

    (proc / "uptime").write_text("1234.50 2400.00\n", encoding="utf-8")
    (proc / "loadavg").write_text("0.25 0.20 0.15 1/120 900\n", encoding="utf-8")
    (proc / "stat").write_text(
        "cpu  100 0 100 800 0 0 0 0 0 0\n"
        "cpu0 50 0 50 400 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    (proc / "meminfo").write_text(
        "MemTotal:        4000000 kB\n"
        "MemAvailable:    2500000 kB\n"
        "SwapTotal:       1000000 kB\n"
        "SwapFree:         900000 kB\n",
        encoding="utf-8",
    )
    (proc / "mounts").write_text(
        "/dev/sda1 / ext4 rw,relatime 0 0\n",
        encoding="utf-8",
    )
    (proc / "net" / "dev").write_text(
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets\n"
        "  eth0: 2000 20 0 0 0 0 0 0 1000 10 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    (net_eth0 / "operstate").write_text("up\n", encoding="utf-8")
    os_release = tmp_path / "os-release"
    os_release.write_text('PRETTY_NAME="Ubuntu 24.04.1 LTS"\n', encoding="utf-8")
    return proc, sys_dir, os_release


def test_telemetry_provider_and_host_info_backward_compatibility() -> None:
    minimal = _MinimalProvider()
    assert minimal.get_ports() == []
    assert minimal.get_history() == []

    host = HostInfo(
        hostname="compat-host",
        os="Linux",
        kernel="6.8.0",
        arch="x86_64",
        uptime_seconds=10.0,
    )
    assert host.cpu_model is None
    assert host.temperature_c is None
    assert Settings().require_telemetry_auth is False


def test_history_endpoint_populated_by_background_poller() -> None:
    poller = BackgroundTelemetryPoller(
        MockLinuxProvider(),
        poll_interval=0.1,
        cache_ttl=0.05,
        history_size=20,
    )
    app = create_app(
        settings=Settings(provider_mode="mock", control_mode="mock", terminal_mode="mock"),
        provider=poller,
        enable_background_poller=True,
    )

    with TestClient(app) as client:
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["poller_active"] is True

        time.sleep(0.25)
        history_resp = client.get("/api/v1/system/history?limit=10")
        assert history_resp.status_code == 200
        raw_points = history_resp.json()
        assert len(raw_points) >= 2
        points = [TelemetryHistoryPoint.model_validate(item) for item in raw_points]
        assert all(0.0 <= p.cpu_percent <= 100.0 for p in points)
        assert all(0.0 <= p.memory_percent <= 100.0 for p in points)

        limited = client.get("/api/v1/system/history?limit=1").json()
        assert len(limited) == 1
        assert limited[0] == raw_points[-1]


def test_ports_and_extended_host_fields_mock_and_linux_native(tmp_path: Path) -> None:
    # 1) MockLinuxProvider via HTTP
    mock_app = create_app(
        settings=Settings(provider_mode="mock", control_mode="mock", terminal_mode="mock"),
        provider=MockLinuxProvider(),
    )
    mock_client = TestClient(mock_app)
    mock_ports_resp = mock_client.get("/api/v1/system/ports")
    assert mock_ports_resp.status_code == 200
    mock_ports = [ListeningPortInfo.model_validate(p) for p in mock_ports_resp.json()]
    assert {(p.protocol, p.local_port) for p in mock_ports} >= {
        ("tcp", 22),
        ("udp", 53),
        ("tcp", 80),
        ("tcp", 8000),
    }

    mock_overview = mock_client.get("/api/v1/system/overview").json()
    assert mock_overview["host"]["cpu_model"] is not None
    assert mock_overview["host"]["temperature_c"] is not None

    # 2) LinuxNativeProvider with seeded optional files
    proc, sys_dir, os_release = _seed_minimal_proc(tmp_path)
    (proc / "sys" / "kernel").mkdir(parents=True)
    (proc / "sys" / "kernel" / "hostname").write_text("prod-linux-01\n", encoding="utf-8")
    (proc / "cpuinfo").write_text(
        "processor\t: 0\n"
        "model name\t: Intel(R) Xeon(R) Gold 6330 CPU @ 2.00GHz\n",
        encoding="utf-8",
    )
    thermal_zone = sys_dir / "class" / "thermal" / "thermal_zone0"
    thermal_zone.mkdir(parents=True)
    (thermal_zone / "temp").write_text("46500\n", encoding="utf-8")

    # tcp: 0.0.0.0:22 LISTEN (0A), 127.0.0.1:8000 LISTEN (0A), established (01 ignored)
    (proc / "net" / "tcp").write_text(
        "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 10022 1\n"
        "   1: 0100007F:1F40 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 18000 1\n"
        "   2: 0100007F:9999 0100007F:1F40 01 00000000:00000000 00:00000000 00000000  1000        0 19999 1\n",
        encoding="utf-8",
    )
    # tcp6: ::1:443 LISTEN (0A)
    (proc / "net" / "tcp6").write_text(
        "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 00000000000000000000000001000000:01BB 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 10443 1\n",
        encoding="utf-8",
    )
    # udp: 0.0.0.0:53 (07)
    (proc / "net" / "udp").write_text(
        "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 00000000:0035 00000000:0000 07 00000000:00000000 00:00000000 00000000     0        0 10053 2\n",
        encoding="utf-8",
    )

    native_provider = LinuxNativeProvider(
        proc_path=str(proc),
        sys_path=str(sys_dir),
        os_release_path=str(os_release),
        statvfs_fn=lambda _: _FakeStatVFS(),
    )
    native_app = create_app(
        settings=Settings(provider_mode="linux", control_mode="mock", terminal_mode="mock"),
        provider=native_provider,
    )
    native_client = TestClient(native_app)

    overview = native_client.get("/api/v1/system/overview").json()
    assert overview["host"]["hostname"] == "prod-linux-01"
    assert overview["host"]["cpu_model"] == "Intel(R) Xeon(R) Gold 6330 CPU @ 2.00GHz"
    assert overview["host"]["temperature_c"] == 46.5

    ports = native_client.get("/api/v1/system/ports").json()
    assert [(p["protocol"], p["local_address"], p["local_port"], p["inode"]) for p in ports] == [
        ("tcp", "0.0.0.0", 22, "10022"),
        ("udp", "0.0.0.0", 53, "10053"),
        ("tcp6", "::1", 443, "10443"),
        ("tcp", "127.0.0.1", 8000, "18000"),
    ]

    # 3) Graceful fallback when ALL optional files are missing
    fallback_dir = tmp_path / "fallback"
    fb_proc, fb_sys, fb_os = _seed_minimal_proc(fallback_dir)
    fallback_provider = LinuxNativeProvider(
        proc_path=str(fb_proc),
        sys_path=str(fb_sys),
        os_release_path=str(fb_os),
        statvfs_fn=lambda _: _FakeStatVFS(),
    )
    fb_overview = fallback_provider.get_overview()
    assert fb_overview.host.hostname
    assert fb_overview.host.cpu_model is None
    assert fb_overview.host.temperature_c is None
    assert fallback_provider.get_ports() == []


def test_require_telemetry_auth_gates_system_routes_but_not_health(
    monkeypatch,
) -> None:
    monkeypatch.delenv("REQUIRE_TELEMETRY_AUTH", raising=False)
    assert load_settings().require_telemetry_auth is False
    monkeypatch.setenv("REQUIRE_TELEMETRY_AUTH", "true")
    assert load_settings().require_telemetry_auth is True

    settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        api_token="telemetry-secret",
        require_telemetry_auth=True,
    )
    app = create_app(settings=settings, provider=MockLinuxProvider())
    client = TestClient(app)

    health = client.get("/api/v1/health")
    assert health.status_code == 200

    protected = (
        "/api/v1/system/overview",
        "/api/v1/system/disks",
        "/api/v1/system/network",
        "/api/v1/system/ports",
        "/api/v1/system/history",
    )
    for path in protected:
        assert client.get(path).status_code == 401
        assert (
            client.get(
                path, headers={"Authorization": "Bearer telemetry-secret"}
            ).status_code
            == 200
        )


def test_security_headers_present_on_index_and_health() -> None:
    app = create_app(
        settings=Settings(provider_mode="mock", control_mode="mock", terminal_mode="mock"),
        provider=MockLinuxProvider(),
    )
    client = TestClient(app)

    for path in ("/", "/api/v1/health"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("x-frame-options") == "DENY"
        csp = resp.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp
        assert "script-src 'self'" in csp


def test_websocket_telemetry_set_interval_and_pause_frames() -> None:
    app = create_app(
        settings=Settings(provider_mode="mock", control_mode="mock", terminal_mode="mock"),
        provider=MockLinuxProvider(),
    )
    client = TestClient(app)

    start = time.monotonic()
    with client.websocket_connect("/ws/v1/telemetry?interval=5") as ws:
        first = SystemOverview.model_validate(ws.receive_json())
        assert first.host.hostname == "mock-linux-node"

        # Invalid control frames are ignored without disconnecting
        ws.send_text("{not-json")
        ws.send_json({"type": "set_interval", "interval": 9999})

        # Pause suppresses streaming until resumed
        ws.send_json({"type": "pause", "paused": True})
        ws.send_json({"type": "set_interval", "interval": 1.0})
        ws.send_json({"type": "pause", "paused": False})

        resumed = SystemOverview.model_validate(ws.receive_json())
        assert resumed.host.hostname == "mock-linux-node"

        # Unpaused set_interval wakes the wait loop immediately without sleeping 5s
        ws.send_json({"type": "set_interval", "interval": 1.0})
        updated = SystemOverview.model_validate(ws.receive_json())
        assert updated.host.hostname == "mock-linux-node"

    elapsed = time.monotonic() - start
    assert elapsed < 3.0
