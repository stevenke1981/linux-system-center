from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import math
import os
from pathlib import Path
import platform
import struct
import threading
import time
from typing import Callable

from app.collectors.base import CollectorError, TelemetryProvider
from app.schemas.telemetry import (
    CpuInfo,
    DiskInfo,
    HostInfo,
    ListeningPortInfo,
    MemoryInfo,
    NetworkInfo,
    SystemOverview,
)

VIRTUAL_FS_TYPES: frozenset[str] = frozenset(
    {
        "autofs",
        "binfmt_misc",
        "bpf",
        "cgroup",
        "cgroup2",
        "configfs",
        "debugfs",
        "devpts",
        "devtmpfs",
        "efivarfs",
        "fusectl",
        "hugetlbfs",
        "mqueue",
        "nsfs",
        "overlay",
        "proc",
        "pstore",
        "ramfs",
        "rpc_pipefs",
        "securityfs",
        "selinuxfs",
        "squashfs",
        "sysfs",
        "tmpfs",
        "tracefs",
    }
)


def _clamp_percent(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 2)


_PROC_NET_SPECS: tuple[tuple[str, str, int], ...] = (
    ("tcp", "0A", 4),
    ("tcp6", "0A", 16),
    ("udp", "07", 4),
    ("udp6", "07", 16),
)


def _decode_proc_address(addr_hex: str, expected_bytes: int) -> str | None:
    if len(addr_hex) != expected_bytes * 2:
        return None
    try:
        raw = bytes.fromhex(addr_hex)
    except ValueError:
        return None
    if len(raw) == 4:
        (word,) = struct.unpack("<I", raw)
        return str(ipaddress.IPv4Address(struct.pack(">I", word)))
    if len(raw) == 16:
        words = struct.unpack("<4I", raw)
        return str(ipaddress.IPv6Address(struct.pack(">4I", *words)))
    return None


def _unescape_mount_path(raw: str) -> str:
    return (
        raw.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


class LinuxNativeProvider(TelemetryProvider):
    provider_name = "linux"

    def __init__(
        self,
        proc_path: str = "/proc",
        sys_path: str = "/sys",
        os_release_path: str = "/etc/os-release",
        statvfs_fn: Callable[[str], os.statvfs_result] | None = None,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        self.proc_path = Path(proc_path)
        self.sys_path = Path(sys_path)
        self.os_release_path = Path(os_release_path)
        self._statvfs = statvfs_fn or getattr(os, "statvfs", None)
        self._clock = clock_fn or time.monotonic
        self._lock = threading.Lock()
        self._prev_cpu: dict[str, tuple[int, int]] = {}
        self._prev_net: dict[str, tuple[float, int, int]] = {}

    def _read_text(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise CollectorError(f"Failed to read {path}", str(exc)) from exc

    def _get_os_pretty_name(self) -> str:
        if not self.os_release_path.exists():
            return f"{platform.system()} {platform.release()}"
        try:
            for line in self.os_release_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines():
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass
        return f"{platform.system()} {platform.release()}"

    def _get_hostname(self, fallback_node: str) -> str:
        hostname_path = self.proc_path / "sys" / "kernel" / "hostname"
        try:
            if hostname_path.is_file():
                hostname = hostname_path.read_text(
                    encoding="utf-8", errors="replace"
                ).strip()
                if hostname:
                    return hostname
        except OSError:
            pass
        return fallback_node or "linux-host"

    def _get_cpu_model(self) -> str | None:
        cpuinfo_path = self.proc_path / "cpuinfo"
        try:
            content = cpuinfo_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

        hardware: str | None = None
        processor: str | None = None
        for line in content.splitlines():
            if ":" not in line:
                continue
            key, val = line.split(":", 1)
            key_clean = key.strip()
            val_clean = val.strip()
            if not val_clean:
                continue
            key_lower = key_clean.lower()
            if key_lower == "model name":
                return val_clean
            if key_lower == "hardware" and hardware is None:
                hardware = val_clean
            elif (
                key_clean == "Processor"
                or (key_lower == "processor" and not val_clean.isdigit())
            ) and processor is None:
                processor = val_clean
        return hardware or processor

    def _get_temperature_c(self) -> float | None:
        thermal_dir = self.sys_path / "class" / "thermal"
        try:
            if not thermal_dir.is_dir():
                return None
            zones = sorted(thermal_dir.glob("thermal_zone*"))
        except OSError:
            return None

        for zone in zones:
            temp_path = zone / "temp"
            try:
                raw = temp_path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if not raw:
                continue
            try:
                val = float(raw)
            except ValueError:
                continue
            if not math.isfinite(val):
                continue
            if val > 1000.0:
                val /= 1000.0
            return round(val, 2)
        return None

    def _get_host(self) -> HostInfo:
        uname = platform.uname()
        uptime_raw = self._read_text(self.proc_path / "uptime").strip().split()
        try:
            uptime_seconds = max(0.0, float(uptime_raw[0]))
        except (IndexError, ValueError) as exc:
            raise CollectorError("Failed to parse /proc/uptime", str(exc)) from exc

        return HostInfo(
            hostname=self._get_hostname(uname.node),
            os=self._get_os_pretty_name(),
            kernel=uname.release,
            arch=uname.machine,
            uptime_seconds=round(uptime_seconds, 2),
            cpu_model=self._get_cpu_model(),
            temperature_c=self._get_temperature_c(),
        )

    def _get_cpu(self) -> CpuInfo:
        stat_content = self._read_text(self.proc_path / "stat")
        load_raw = self._read_text(self.proc_path / "loadavg").strip().split()
        try:
            load_avg = (float(load_raw[0]), float(load_raw[1]), float(load_raw[2]))
        except (IndexError, ValueError) as exc:
            raise CollectorError("Failed to parse /proc/loadavg", str(exc)) from exc

        parsed_totals: dict[str, tuple[int, int]] = {}
        for line in stat_content.splitlines():
            parts = line.split()
            if not parts or not parts[0].startswith("cpu"):
                continue
            label = parts[0]
            if label != "cpu" and not label[3:].isdigit():
                continue
            try:
                values = [int(v) for v in parts[1:]]
            except ValueError:
                continue
            if len(values) < 4:
                continue
            idle = values[3] + (values[4] if len(values) > 4 else 0)
            total = sum(values)
            parsed_totals[label] = (idle, total)

        if "cpu" not in parsed_totals:
            raise CollectorError("Missing aggregate cpu line in /proc/stat")

        with self._lock:
            def calc_usage(label: str, idle: int, total: int) -> float:
                prev = self._prev_cpu.get(label)
                self._prev_cpu[label] = (idle, total)
                if prev is None:
                    if total <= 0:
                        return 0.0
                    return _clamp_percent(((total - idle) / total) * 100.0)
                prev_idle, prev_total = prev
                delta_total = total - prev_total
                delta_idle = idle - prev_idle
                if delta_total <= 0:
                    return 0.0
                return _clamp_percent(((delta_total - delta_idle) / delta_total) * 100.0)

            total_usage = calc_usage("cpu", *parsed_totals["cpu"])
            core_labels = sorted(
                (k for k in parsed_totals if k != "cpu"),
                key=lambda k: int(k[3:]),
            )
            per_core = [calc_usage(k, *parsed_totals[k]) for k in core_labels]

        logical_cores = max(len(per_core), os.cpu_count() or 1)
        return CpuInfo(
            usage_percent=total_usage,
            per_core_percent=per_core or [total_usage],
            load_avg=load_avg,
            logical_cores=logical_cores,
        )

    def _get_memory(self) -> MemoryInfo:
        content = self._read_text(self.proc_path / "meminfo")
        fields: dict[str, int] = {}
        for line in content.splitlines():
            if ":" not in line:
                continue
            key, val = line.split(":", 1)
            tokens = val.strip().split()
            if not tokens:
                continue
            try:
                fields[key.strip()] = int(tokens[0]) * 1024
            except ValueError:
                continue

        if "MemTotal" not in fields:
            raise CollectorError("Missing MemTotal in /proc/meminfo")

        total = max(0, fields["MemTotal"])
        if "MemAvailable" in fields:
            available = min(total, max(0, fields["MemAvailable"]))
        else:
            fallback = (
                fields.get("MemFree", 0)
                + fields.get("Buffers", 0)
                + fields.get("Cached", 0)
            )
            available = min(total, max(0, fallback))

        used = max(0, total - available)
        usage_percent = _clamp_percent((used / total) * 100.0) if total > 0 else 0.0

        swap_total = max(0, fields.get("SwapTotal", 0))
        swap_free = min(swap_total, max(0, fields.get("SwapFree", 0)))
        swap_used = max(0, swap_total - swap_free)

        return MemoryInfo(
            total_bytes=total,
            available_bytes=available,
            used_bytes=used,
            usage_percent=usage_percent,
            swap_total_bytes=swap_total,
            swap_used_bytes=swap_used,
        )

    def get_disks(self, include_virtual: bool = False) -> list[DiskInfo]:
        if self._statvfs is None:
            raise CollectorError("os.statvfs is unavailable on this platform")

        mounts_content = self._read_text(self.proc_path / "mounts")
        disks: list[DiskInfo] = []
        seen_mounts: set[str] = set()

        for line in mounts_content.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            device = parts[0]
            mountpoint = _unescape_mount_path(parts[1])
            fstype = parts[2]

            if not include_virtual and fstype in VIRTUAL_FS_TYPES:
                continue
            if mountpoint in seen_mounts:
                continue
            seen_mounts.add(mountpoint)

            try:
                stat = self._statvfs(mountpoint)
            except (PermissionError, OSError):
                continue

            block_size = stat.f_frsize or stat.f_bsize
            total = max(0, stat.f_blocks * block_size)
            free = max(0, stat.f_bavail * block_size)
            used = max(0, (stat.f_blocks - stat.f_bfree) * block_size)
            usage_percent = _clamp_percent((used / total) * 100.0) if total > 0 else 0.0

            disks.append(
                DiskInfo(
                    device=device,
                    mountpoint=mountpoint,
                    fstype=fstype,
                    total_bytes=total,
                    used_bytes=used,
                    free_bytes=free,
                    usage_percent=usage_percent,
                )
            )

        return disks

    def _is_interface_up(self, iface: str) -> bool:
        operstate_path = self.sys_path / "class" / "net" / iface / "operstate"
        try:
            state = operstate_path.read_text(encoding="utf-8").strip().lower()
            if state == "up":
                return True
            if state == "unknown" and iface == "lo":
                return True
            return False
        except OSError:
            return False

    def get_network(self) -> list[NetworkInfo]:
        content = self._read_text(self.proc_path / "net" / "dev")
        now = self._clock()
        interfaces: list[NetworkInfo] = []

        with self._lock:
            for line in content.splitlines()[2:]:
                if ":" not in line:
                    continue
                iface_raw, data_raw = line.split(":", 1)
                iface = iface_raw.strip()
                cols = data_raw.split()
                if len(cols) < 9:
                    continue
                try:
                    rx_bytes = max(0, int(cols[0]))
                    tx_bytes = max(0, int(cols[8]))
                except ValueError:
                    continue

                prev = self._prev_net.get(iface)
                self._prev_net[iface] = (now, rx_bytes, tx_bytes)

                if prev is None:
                    rx_rate = 0.0
                    tx_rate = 0.0
                else:
                    prev_ts, prev_rx, prev_tx = prev
                    dt = now - prev_ts
                    if dt <= 0.0:
                        rx_rate = 0.0
                        tx_rate = 0.0
                    else:
                        rx_delta = rx_bytes - prev_rx
                        tx_delta = tx_bytes - prev_tx
                        rx_rate = round(rx_delta / dt, 2) if rx_delta >= 0 else 0.0
                        tx_rate = round(tx_delta / dt, 2) if tx_delta >= 0 else 0.0

                interfaces.append(
                    NetworkInfo(
                        interface=iface,
                        is_up=self._is_interface_up(iface),
                        rx_bytes_total=rx_bytes,
                        tx_bytes_total=tx_bytes,
                        rx_bytes_per_sec=rx_rate,
                        tx_bytes_per_sec=tx_rate,
                    )
                )

        return interfaces

    def get_ports(self) -> list[ListeningPortInfo]:
        ports: list[ListeningPortInfo] = []
        seen: set[tuple[str, str, int]] = set()
        net_dir = self.proc_path / "net"

        for proto, listen_state, addr_bytes in _PROC_NET_SPECS:
            path = net_dir / proto
            try:
                if not path.is_file():
                    continue
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            for line in content.splitlines():
                cols = line.split()
                if len(cols) < 4:
                    continue
                local_raw = cols[1]
                state = cols[3].upper()
                if state != listen_state or ":" not in local_raw:
                    continue

                addr_hex, port_hex = local_raw.rsplit(":", 1)
                local_address = _decode_proc_address(addr_hex, addr_bytes)
                if local_address is None:
                    continue
                try:
                    local_port = int(port_hex, 16)
                except ValueError:
                    continue
                if not (0 <= local_port <= 65535):
                    continue

                key = (proto, local_address, local_port)
                if key in seen:
                    continue
                seen.add(key)

                inode = cols[9] if len(cols) > 9 else ""
                ports.append(
                    ListeningPortInfo(
                        protocol=proto,
                        local_address=local_address,
                        local_port=local_port,
                        state="LISTEN",
                        inode=inode,
                    )
                )

        ports.sort(key=lambda item: (item.local_port, item.protocol, item.local_address))
        return ports

    def get_overview(self) -> SystemOverview:
        return SystemOverview(
            timestamp=datetime.now(timezone.utc),
            host=self._get_host(),
            cpu=self._get_cpu(),
            memory=self._get_memory(),
            disks=self.get_disks(include_virtual=False),
            network=self.get_network(),
        )
