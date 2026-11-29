import asyncio
from pathlib import Path

from app.collectors.cached_poller import BackgroundTelemetryPoller
from app.collectors.mock_provider import MockLinuxProvider
from app.security.auth import RedisTicketStore


class FakeRedis:
    def __init__(self, clock_box: list[float]) -> None:
        self._data: dict[str, tuple[str, float]] = {}
        self._clock = clock_box

    def set(self, key: str, value: str, px: int) -> bool:
        self._data[key] = (value, self._clock[0] + px / 1000.0)
        return True

    def getdel(self, key: str) -> str | None:
        entry = self._data.pop(key, None)
        if entry is None:
            return None
        val, exp = entry
        if self._clock[0] > exp:
            return None
        return val


class CountingMockProvider(MockLinuxProvider):
    def __init__(self) -> None:
        super().__init__()
        self.overview_calls = 0

    def get_overview(self):
        self.overview_calls += 1
        return super().get_overview()


def test_redis_ticket_store_atomic_single_use_and_ttl() -> None:
    now = [1000.0]
    fake_redis = FakeRedis(now)
    store = RedisTicketStore(
        redis_client=fake_redis,
        ttl_seconds=15.0,
        key_prefix="lsc:test:",
        clock_fn=lambda: now[0],
    )

    token, ttl = store.issue(shell="/bin/bash", cols=100, rows=30, client_ip="10.0.0.5")
    assert ttl == 15.0

    # First consume succeeds
    payload = store.consume(token)
    assert payload is not None
    assert payload.shell == "/bin/bash"
    assert payload.cols == 100

    # Replay attempt fails atomically
    assert store.consume(token) is None

    # Expired ticket fails
    token2, _ = store.issue(shell="/bin/sh", cols=80, rows=24, client_ip="10.0.0.5")
    now[0] += 16.0
    assert store.consume(token2) is None


def test_background_telemetry_poller_shares_snapshot_without_hammering() -> None:
    now = [500.0]
    inner = CountingMockProvider()
    poller = BackgroundTelemetryPoller(
        inner,
        poll_interval=0.15,
        cache_ttl=1.0,
        clock_fn=lambda: now[0],
    )

    # Synchronous TTL cache deduplicates rapid callers
    s1 = poller.get_overview()
    s2 = poller.get_overview()
    s3 = poller.get_overview()
    assert s1.timestamp == s2.timestamp == s3.timestamp
    assert inner.overview_calls == 1

    # Async background polling updates snapshot independently of caller fan-out
    async def _run() -> None:
        await poller.start()
        assert poller.is_running
        base_calls = inner.overview_calls
        for _ in range(10):
            poller.get_overview()
        assert inner.overview_calls == base_calls
        await asyncio.sleep(0.22)
        assert inner.overview_calls > base_calls
        await poller.stop()
        assert not poller.is_running

    asyncio.run(_run())


def test_deployment_and_airgap_artifacts_exist() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    assert (repo_root / "deploy" / "systemd" / "linux-system-center.service").is_file()
    assert (repo_root / "deploy" / "caddy" / "Caddyfile").is_file()
    assert (repo_root / "deploy" / "install-native.sh").is_file()
    assert (repo_root / "scripts" / "fetch-vendor-assets.sh").is_file()
    index_html = (repo_root / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "https://cdn." not in index_html
