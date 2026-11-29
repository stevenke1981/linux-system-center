from __future__ import annotations

import asyncio
from collections import deque
from contextlib import suppress
import threading
import time
from typing import Callable

from app.collectors.base import TelemetryProvider
from app.schemas.telemetry import (
    DiskInfo,
    ListeningPortInfo,
    NetworkInfo,
    SystemOverview,
    TelemetryHistoryPoint,
)


class BackgroundTelemetryPoller(TelemetryProvider):
    """
    Single-source background collector with TTL snapshot cache (T-08).

    Prevents multiple concurrent REST / WebSocket clients from distorting
    /proc/stat and /proc/net/dev delta windows by ensuring only one collector
    samples the host at a controlled cadence and shares the latest snapshot.
    """

    def __init__(
        self,
        inner: TelemetryProvider,
        *,
        poll_interval: float = 1.0,
        cache_ttl: float = 0.75,
        history_size: int = 120,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        self._inner = inner
        self.provider_name = inner.provider_name
        self._poll_interval = max(0.1, poll_interval)
        self._cache_ttl = max(0.05, cache_ttl)
        self._clock = clock_fn or time.monotonic
        self._lock = threading.Lock()
        self._latest: SystemOverview | None = None
        self._latest_ts: float = 0.0
        self._last_error: Exception | None = None
        self._history: deque[TelemetryHistoryPoint] = deque(
            maxlen=max(10, history_size)
        )
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def _record_history_locked(self, snapshot: SystemOverview) -> None:
        non_loopback = [n for n in snapshot.network if n.interface != "lo"]
        net_ifaces = non_loopback if non_loopback else snapshot.network
        rx_rate = round(sum(max(0.0, n.rx_bytes_per_sec) for n in net_ifaces), 2)
        tx_rate = round(sum(max(0.0, n.tx_bytes_per_sec) for n in net_ifaces), 2)
        load_1m = max(0.0, float(snapshot.cpu.load_avg[0]))
        self._history.append(
            TelemetryHistoryPoint(
                timestamp=snapshot.timestamp,
                cpu_percent=snapshot.cpu.usage_percent,
                memory_percent=snapshot.memory.usage_percent,
                rx_bytes_per_sec=rx_rate,
                tx_bytes_per_sec=tx_rate,
                load_1m=load_1m,
            )
        )

    def _refresh_sync(self) -> SystemOverview:
        with self._lock:
            now = self._clock()
            if self._latest is not None and (now - self._latest_ts) < self._cache_ttl:
                return self._latest
            try:
                snapshot = self._inner.get_overview()
            except Exception as exc:
                self._last_error = exc
                raise
            self._latest = snapshot
            self._latest_ts = self._clock()
            self._last_error = None
            self._record_history_locked(snapshot)
            return snapshot

    def _force_poll_sync(self) -> None:
        with self._lock:
            try:
                snapshot = self._inner.get_overview()
            except Exception as exc:
                self._last_error = exc
                self._latest = None
                return
            self._latest = snapshot
            self._latest_ts = self._clock()
            self._last_error = None
            self._record_history_locked(snapshot)

    async def start(self) -> None:
        if self.is_running:
            return
        self._stop_event = asyncio.Event()
        await asyncio.to_thread(self._force_poll_sync)
        self._task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _poll_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self._poll_interval
                )
                break
            except asyncio.TimeoutError:
                await asyncio.to_thread(self._force_poll_sync)

    def get_overview(self) -> SystemOverview:
        with self._lock:
            if self.is_running:
                if self._latest is not None:
                    return self._latest
                if self._last_error is not None:
                    raise self._last_error
        return self._refresh_sync()

    def get_disks(self, include_virtual: bool = False) -> list[DiskInfo]:
        if not include_virtual:
            return self.get_overview().disks
        return self._inner.get_disks(include_virtual=True)

    def get_network(self) -> list[NetworkInfo]:
        return self.get_overview().network

    def get_ports(self) -> list[ListeningPortInfo]:
        return self._inner.get_ports()

    def get_history(self, limit: int = 60) -> list[TelemetryHistoryPoint]:
        if limit <= 0:
            return []
        with self._lock:
            items = list(self._history)
        return items[-limit:]
