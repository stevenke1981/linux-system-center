#!/usr/bin/env python3
"""Download and verify self-hosted frontend vendor assets for offline deployments."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
from pathlib import Path
import sys
import urllib.error
import urllib.request


@dataclass(frozen=True)
class VendorAsset:
    filename: str
    url: str
    pinned_sha256: str


VENDOR_ASSETS: tuple[VendorAsset, ...] = (
    VendorAsset(
        filename="chart.umd.min.js",
        url="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js",
        pinned_sha256="b38076762f7363bc9e912b68b8e034826798db5df26bb61f000ec2e7a3137bc7",
    ),
    VendorAsset(
        filename="xterm.js",
        url="https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.js",
        pinned_sha256="1f991ac3b4b283ebf96e60ae23a00a52765dd3a2e46fa6fdda9f1aab032f7495",
    ),
    VendorAsset(
        filename="xterm.css",
        url="https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.css",
        pinned_sha256="ba8e6985669488981ccf40c0cefe3aba80722cb6c92de7ad628b0bd717faf2b6",
    ),
    VendorAsset(
        filename="addon-fit.js",
        url="https://cdn.jsdelivr.net/npm/@xterm/addon-fit@0.10.0/lib/addon-fit.js",
        pinned_sha256="bdaefa370b1bfc42ee88d46fe6072400902a4d4b2d45cd93438dda9b23c97089",
    ),
)

DEFAULT_VENDOR_DIR = (
    Path(__file__).resolve().parent.parent / "frontend" / "assets" / "vendor"
)


def compute_sha256(path: Path) -> str:
    """Return lowercase hexadecimal SHA-256 digest of a file."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def parse_sha256sums(manifest_path: Path) -> dict[str, str]:
    """Parse a sha256sum-compatible manifest into {filename: hex_digest}."""
    entries: dict[str, str] = {}
    for line_no, raw_line in enumerate(
        manifest_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"Malformed SHA256SUMS line {line_no}: {raw_line!r}")
        digest = parts[0].lower()
        filename = parts[1].lstrip("*").strip()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"Invalid SHA-256 digest on line {line_no}: {digest!r}")
        entries[filename] = digest
    return entries


def verify_vendor_assets(vendor_dir: Path) -> bool:
    """Verify all 4 vendor assets against SHA256SUMS in vendor_dir."""
    manifest_path = vendor_dir / "SHA256SUMS"
    if not manifest_path.is_file():
        print(f"[ERROR] Missing checksum manifest: {manifest_path}", file=sys.stderr)
        return False

    try:
        manifest = parse_sha256sums(manifest_path)
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return False

    all_ok = True
    for asset in VENDOR_ASSETS:
        expected = manifest.get(asset.filename)
        if not expected:
            print(
                f"[FAIL] {asset.filename}: missing from {manifest_path.name}",
                file=sys.stderr,
            )
            all_ok = False
            continue

        file_path = vendor_dir / asset.filename
        if not file_path.is_file():
            print(f"[FAIL] {asset.filename}: file not found at {file_path}", file=sys.stderr)
            all_ok = False
            continue

        if file_path.stat().st_size == 0:
            print(f"[FAIL] {asset.filename}: file is empty", file=sys.stderr)
            all_ok = False
            continue

        actual = compute_sha256(file_path)
        if actual != expected:
            print(
                f"[FAIL] {asset.filename}: SHA-256 mismatch "
                f"(expected {expected}, got {actual})",
                file=sys.stderr,
            )
            all_ok = False
            continue

        print(f"[OK] {asset.filename} ({actual})")

    return all_ok


def download_vendor_assets(
    vendor_dir: Path,
    *,
    timeout: float = 30.0,
    ignore_pins: bool = False,
) -> bool:
    """Download all 4 vendor assets and write SHA256SUMS."""
    vendor_dir.mkdir(parents=True, exist_ok=True)
    manifest_lines: list[str] = []
    total = len(VENDOR_ASSETS)

    for idx, asset in enumerate(VENDOR_ASSETS, start=1):
        print(f"[{idx}/{total}] Downloading {asset.filename} from {asset.url} ...")
        req = urllib.request.Request(
            asset.url,
            headers={"User-Agent": "linux-system-center-vendor-fetcher/2.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"[ERROR] Failed to download {asset.filename}: {exc}", file=sys.stderr)
            return False

        if not data:
            print(f"[ERROR] Empty response for {asset.filename}", file=sys.stderr)
            return False

        digest = hashlib.sha256(data).hexdigest()
        if not ignore_pins and digest != asset.pinned_sha256:
            print(
                f"[ERROR] Pin mismatch for {asset.filename}: "
                f"expected {asset.pinned_sha256}, got {digest}",
                file=sys.stderr,
            )
            return False

        target_path = vendor_dir / asset.filename
        tmp_path = vendor_dir / f".{asset.filename}.tmp"
        tmp_path.write_bytes(data)
        tmp_path.replace(target_path)
        manifest_lines.append(f"{digest}  {asset.filename}")
        print(f"      saved {target_path.name} ({len(data)} bytes, sha256={digest})")

    manifest_path = vendor_dir / "SHA256SUMS"
    manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
    print(f"Wrote SHA-256 manifest to {manifest_path}")
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Download or verify self-hosted frontend vendor assets "
            "(Chart.js + xterm.js + xterm-addon-fit)."
        )
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify existing vendor assets against SHA256SUMS without downloading.",
    )
    parser.add_argument(
        "--vendor-dir",
        type=Path,
        default=DEFAULT_VENDOR_DIR,
        help=f"Target vendor directory (default: {DEFAULT_VENDOR_DIR}).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP download timeout in seconds (default: 30).",
    )
    parser.add_argument(
        "--ignore-pins",
        action="store_true",
        help="Skip built-in pinned SHA-256 check when downloading.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    vendor_dir: Path = args.vendor_dir.resolve()

    if args.verify_only:
        ok = verify_vendor_assets(vendor_dir)
        return 0 if ok else 1

    ok = download_vendor_assets(
        vendor_dir,
        timeout=max(1.0, float(args.timeout)),
        ignore_pins=bool(args.ignore_pins),
    )
    if not ok:
        return 1
    return 0 if verify_vendor_assets(vendor_dir) else 1


if __name__ == "__main__":
    raise SystemExit(main())
