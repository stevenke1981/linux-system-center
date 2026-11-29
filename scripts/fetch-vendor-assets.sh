#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENDOR_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)/frontend/assets/vendor"

if command -v python3 >/dev/null 2>&1; then
  exec python3 "${SCRIPT_DIR}/fetch-vendor-assets.py" "$@"
fi

mkdir -p "${VENDOR_DIR}"

verify_and_install() {
  local idx="$1"
  local label="$2"
  local url="$3"
  local filename="$4"
  local expected_sha="$5"
  local tmp_file="${VENDOR_DIR}/.${filename}.tmp"

  echo "[${idx}/4] Downloading ${label}..."
  curl -fsSL "${url}" -o "${tmp_file}"

  if [ ! -s "${tmp_file}" ]; then
    rm -f "${tmp_file}"
    echo "[ERROR] Empty download for ${filename}" >&2
    exit 1
  fi

  local actual_sha
  actual_sha="$(sha256sum "${tmp_file}" | awk '{print $1}')"
  if [ "${actual_sha}" != "${expected_sha}" ]; then
    rm -f "${tmp_file}"
    echo "[ERROR] SHA-256 pin mismatch for ${filename}: expected ${expected_sha}, got ${actual_sha}" >&2
    exit 1
  fi

  mv -f "${tmp_file}" "${VENDOR_DIR}/${filename}"
  echo "      verified ${filename} (sha256=${actual_sha})"
}

verify_and_install 1 "Chart.js 4.4.4" \
  "https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js" \
  "chart.umd.min.js" \
  "b38076762f7363bc9e912b68b8e034826798db5df26bb61f000ec2e7a3137bc7"

verify_and_install 2 "xterm.js 5.5.0" \
  "https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.js" \
  "xterm.js" \
  "1f991ac3b4b283ebf96e60ae23a00a52765dd3a2e46fa6fdda9f1aab032f7495"

verify_and_install 3 "xterm.css 5.5.0" \
  "https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.css" \
  "xterm.css" \
  "ba8e6985669488981ccf40c0cefe3aba80722cb6c92de7ad628b0bd717faf2b6"

verify_and_install 4 "xterm-addon-fit 0.10.0" \
  "https://cdn.jsdelivr.net/npm/@xterm/addon-fit@0.10.0/lib/addon-fit.js" \
  "addon-fit.js" \
  "bdaefa370b1bfc42ee88d46fe6072400902a4d4b2d45cd93438dda9b23c97089"

printf '%s  %s\n' \
  "b38076762f7363bc9e912b68b8e034826798db5df26bb61f000ec2e7a3137bc7" "chart.umd.min.js" \
  "1f991ac3b4b283ebf96e60ae23a00a52765dd3a2e46fa6fdda9f1aab032f7495" "xterm.js" \
  "ba8e6985669488981ccf40c0cefe3aba80722cb6c92de7ad628b0bd717faf2b6" "xterm.css" \
  "bdaefa370b1bfc42ee88d46fe6072400902a4d4b2d45cd93438dda9b23c97089" "addon-fit.js" \
  > "${VENDOR_DIR}/SHA256SUMS"

echo "Verifying SHA-256 manifest..."
(cd "${VENDOR_DIR}" && sha256sum -c SHA256SUMS)
echo "Done! Offline vendor assets verified and saved to ${VENDOR_DIR}"
