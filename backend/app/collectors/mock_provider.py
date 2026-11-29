from __future__ import annotations

from datetime import datetime, timezone
import threading

from app.collectors.base import TelemetryProvider
from app.schemas.telemetry import (
    CpuInfo,
    DiskInfo,
    HostInfo,
    ListeningPortInfo,
    MemoryInfo,
    NetworkInfo,
    SystemOverview,
)


class MockLinuxProvider(TelemetryProvider):
    provider_name = "mock"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tick = 0

    def get_disks(self, include_virtual: bool = False) -> list[DiskInfo]:
        physical = [
            DiskInfo(
                device="/dev/nvme0n1p2",
                mountpoint="/",
                fstype="ext4",
                total_bytes=512_110_190_592,
                used_bytes=184_359_668_613,
                free_bytes=301_641_973_760,
                usage_percent=36.0,
            ),
            DiskInfo(
                device="/dev/sda1",
                mountpoint="/mnt/data",
                fstype="xfs",
                total_bytes=2_000_398_934_016,
                used_bytes=720_143_616_245,
                free_bytes=1_280_255_317_771,
                usage_percent=36.0,
            ),
        ]
        if not include_virtual:
            return physical
        return physical + [
            DiskInfo(
                device="tmpfs",
                mountpoint="/run",
                fstype="tmpfs",
                total_bytes=1_717_986_918,
                used_bytes=12_582_912,
                free_bytes=1_705_404_006,
                usage_percent=0.73,
            )
        ]

    def get_network(self) -> list[NetworkInfo]:
        with self._lock:
            self._tick += 1
            tick = self._tick

        return [
            NetworkInfo(
                interface="eth0",
                is_up=True,
                rx_bytes_total=982_341_200 + tick * 12_480,
                tx_bytes_total=452_109_800 + tick * 3_021,
                rx_bytes_per_sec=0.0 if tick == 1 else 12_480.0,
                tx_bytes_per_sec=0.0 if tick == 1 else 3_021.0,
            ),
            NetworkInfo(
                interface="lo",
                is_up=True,
                rx_bytes_total=10_485_760 + tick * 256,
                tx_bytes_total=10_485_760 + tick * 256,
                rx_bytes_per_sec=0.0 if tick == 1 else 256.0,
                tx_bytes_per_sec=0.0 if tick == 1 else 256.0,
            ),
        ]

    def get_ports(self) -> list[ListeningPortInfo]:
        return [
            ListeningPortInfo(
                protocol="tcp",
                local_address="0.0.0.0",
                local_port=22,
                state="LISTEN",
                inode="10421",
                process="sshd",
            ),
            ListeningPortInfo(
                protocol="udp",
                local_address="127.0.0.53",
                local_port=53,
                state="LISTEN",
                inode="11053",
                process="systemd-resolve",
            ),
            ListeningPortInfo(
                protocol="tcp",
                local_address="0.0.0.0",
                local_port=80,
                state="LISTEN",
                inode="12080",
                process="nginx",
            ),
            ListeningPortInfo(
                protocol="tcp",
                local_address="0.0.0.0",
                local_port=443,
                state="LISTEN",
                inode="12443",
                process="nginx",
            ),
            ListeningPortInfo(
                protocol="tcp",
                local_address="127.0.0.1",
                local_port=5432,
                state="LISTEN",
                inode="15432",
                process="postgres",
            ),
            ListeningPortInfo(
                protocol="tcp",
                local_address="127.0.0.1",
                local_port=6379,
                state="LISTEN",
                inode="16379",
                process="redis-server",
            ),
            ListeningPortInfo(
                protocol="tcp",
                local_address="0.0.0.0",
                local_port=8000,
                state="LISTEN",
                inode="18000",
                process="uvicorn",
            ),
        ]

    def get_overview(self) -> SystemOverview:
        with self._lock:
            step = self._tick % 5

        base_cpu = round(18.0 + step * 3.5, 2)
        return SystemOverview(
            timestamp=datetime.now(timezone.utc),
            host=HostInfo(
                hostname="mock-linux-node",
                os="Ubuntu 24.04.1 LTS",
                kernel="6.8.0-45-generic",
                arch="x86_64",
                uptime_seconds=86_420.0 + step * 2.0,
                cpu_model="AMD EPYC 7763 64-Core Processor (Mock)",
                temperature_c=round(42.5 + step * 0.4, 1),
            ),
            cpu=CpuInfo(
                usage_percent=base_cpu,
                per_core_percent=[
                    max(0.0, min(100.0, round(base_cpu - 2.0, 2))),
                    max(0.0, min(100.0, round(base_cpu + 3.0, 2))),
                    max(0.0, min(100.0, round(base_cpu - 1.5, 2))),
                    max(0.0, min(100.0, round(base_cpu + 0.5, 2))),
                ],
                load_avg=(0.42, 0.38, 0.31),
                logical_cores=4,
            ),
            memory=MemoryInfo(
                total_bytes=17_179_869_184,
                available_bytes=10_737_418_240,
                used_bytes=6_442_450_944,
                usage_percent=37.5,
                swap_total_bytes=4_294_967_296,
                swap_used_bytes=0,
            ),
            disks=self.get_disks(include_virtual=False),
            network=self.get_network(),
        )
