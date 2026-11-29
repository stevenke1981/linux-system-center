#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root (sudo ./deploy/install-native.sh)" >&2
  exit 1
fi

for cmd in python3 systemctl; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "Required command '${cmd}' not found." >&2
    exit 1
  fi
done

INSTALL_DIR="/opt/linux-system-center"
ENV_DIR="/etc/linux-system-center"
LOG_DIR="/var/log/linux-system-center"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

id -u lsc &>/dev/null || useradd --system --create-home --shell /bin/bash lsc
install -d -m 0755 "${INSTALL_DIR}"
install -d -m 0750 -o lsc -g lsc "${ENV_DIR}" "${LOG_DIR}"

rm -rf "${INSTALL_DIR}/backend" "${INSTALL_DIR}/frontend"
cp -r "${SRC_DIR}/backend" "${SRC_DIR}/frontend" "${SRC_DIR}/requirements.txt" "${INSTALL_DIR}/"

if [[ ! -d "${INSTALL_DIR}/.venv" ]]; then
  python3 -m venv "${INSTALL_DIR}/.venv"
fi
"${INSTALL_DIR}/.venv/bin/pip" install --no-cache-dir -r "${INSTALL_DIR}/requirements.txt"

if [[ ! -f "${ENV_DIR}/env" ]]; then
  GENERATED_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  sed "s|change-me-to-a-strong-random-secret|${GENERATED_TOKEN}|g" "${SRC_DIR}/.env.example" > "${ENV_DIR}/env"
  chmod 0600 "${ENV_DIR}/env"
  chown lsc:lsc "${ENV_DIR}/env"
  echo "Generated new API_TOKEN in ${ENV_DIR}/env (chmod 0600)."
fi

chown -R lsc:lsc "${INSTALL_DIR}" "${LOG_DIR}"
install -m 0644 "${SRC_DIR}/deploy/systemd/linux-system-center.service" /etc/systemd/system/linux-system-center.service
systemctl daemon-reload
systemctl enable --now linux-system-center.service
systemctl status linux-system-center.service --no-pager

echo ""
echo "Installation complete."
echo "Next steps:"
echo "  1. Edit ${ENV_DIR}/env to add your HTTPS domain to ALLOWED_ORIGINS."
echo "  2. Optionally enable persistent audit logs: AUDIT_LOG_PATH=${LOG_DIR}/audit.jsonl"
echo "  3. Review FILE_MANAGER_ROOTS and ReadWritePaths in /etc/systemd/system/linux-system-center.service."
echo "  4. Configure reverse proxy TLS using deploy/caddy/Caddyfile."
