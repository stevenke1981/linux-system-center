from dataclasses import dataclass
from pathlib import Path

from app.collectors.linux_native import LinuxNativeProvider


@dataclass
class FakeStatVFS:
    f_bsize: int = 4096
    f_frsize: int = 4096
    f_blocks: int = 1000
    f_bfree: int = 400
    f_bavail: int = 350


def _seed_fake_proc(tmp_path: Path) -> tuple[Path, Path, Path]:
    proc = tmp_path / "proc"
    sys_dir = tmp_path / "sys" / "class" / "net" / "eth0"
    (proc / "net").mkdir(parents=True)
    sys_dir.mkdir(parents=True)

    (proc / "uptime").write_text("3600.50 7200.00\n", encoding="utf-8")
    (proc / "loadavg").write_text("0.50 0.40 0.30 1/200 1234\n", encoding="utf-8")
    (proc / "stat").write_text(
        "cpu  100 0 100 800 0 0 0 0 0 0\n"
        "cpu0 50 0 50 400 0 0 0 0 0 0\n"
        "cpu1 50 0 50 400 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    (proc / "meminfo").write_text(
        "MemTotal:        8000000 kB\n"
        "MemFree:         2000000 kB\n"
        "MemAvailable:    5000000 kB\n"
        "SwapTotal:       2000000 kB\n"
        "SwapFree:        1500000 kB\n",
        encoding="utf-8",
    )
    (proc / "mounts").write_text(
        "/dev/nvme0n1p2 / ext4 rw,relatime 0 0\n"
        "/dev/sdb1 /mnt/forbidden ext4 rw,relatime 0 0\n"
        "tmpfs /run tmpfs rw,nosuid 0 0\n"
        "proc /proc proc rw 0 0\n"
        "/dev/loop0 /snap/core squashfs ro 0 0\n",
        encoding="utf-8",
    )
    (proc / "net" / "dev").write_text(
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets\n"
        "  eth0: 10000 100 0 0 0 0 0 0 5000 50 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    (sys_dir / "operstate").write_text("up\n", encoding="utf-8")
    os_release = tmp_path / "os-release"
    os_release.write_text('PRETTY_NAME="Debian GNU/Linux 12"\n', encoding="utf-8")
    return proc, tmp_path / "sys", os_release


def test_disks_filter_virtual_and_skip_permission_error(tmp_path: Path) -> None:
    proc, sys_dir, os_release = _seed_fake_proc(tmp_path)

    def fake_statvfs(path: str) -> FakeStatVFS:
        if path == "/mnt/forbidden":
            raise PermissionError("access denied")
        return FakeStatVFS()

    provider = LinuxNativeProvider(
        proc_path=str(proc),
        sys_path=str(sys_dir),
        os_release_path=str(os_release),
        statvfs_fn=fake_statvfs,
    )

    physical = provider.get_disks(include_virtual=False)
    assert [d.mountpoint for d in physical] == ["/"]
    assert physical[0].usage_percent == 60.0

    with_virtual = provider.get_disks(include_virtual=True)
    mountpoints = {d.mountpoint for d in with_virtual}
    assert {"/", "/run", "/proc", "/snap/core"}.issubset(mountpoints)
    assert "/mnt/forbidden" not in mountpoints


def test_network_rate_first_read_counter_reset_and_zero_dt(tmp_path: Path) -> None:
    proc, sys_dir, os_release = _seed_fake_proc(tmp_path)
    now = [100.0]

    provider = LinuxNativeProvider(
        proc_path=str(proc),
        sys_path=str(sys_dir),
        os_release_path=str(os_release),
        statvfs_fn=lambda _: FakeStatVFS(),
        clock_fn=lambda: now[0],
    )

    first = provider.get_network()
    assert first[0].rx_bytes_per_sec == 0.0
    assert first[0].tx_bytes_per_sec == 0.0

    now[0] = 102.0
    (proc / "net" / "dev").write_text(
        "Inter-| Receive | Transmit\n"
        " face |bytes packets errs drop fifo frame compressed multicast|bytes packets\n"
        "  eth0: 12000 120 0 0 0 0 0 0 6000 60 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    second = provider.get_network()
    assert second[0].rx_bytes_per_sec == 1000.0
    assert second[0].tx_bytes_per_sec == 500.0

    same_ts = provider.get_network()
    assert same_ts[0].rx_bytes_per_sec == 0.0
    assert same_ts[0].tx_bytes_per_sec == 0.0

    now[0] = 104.0
    (proc / "net" / "dev").write_text(
        "Inter-| Receive | Transmit\n"
        " face |bytes packets errs drop fifo frame compressed multicast|bytes packets\n"
        "  eth0: 500 5 0 0 0 0 0 0 200 2 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    reset = provider.get_network()
    assert reset[0].rx_bytes_per_sec == 0.0
    assert reset[0].tx_bytes_per_sec == 0.0
