#!/usr/bin/env bash
# Install the monitor on a Linux host. Run as root from the repository root.
# The frontend is built elsewhere (bun) and copied to frontend/build first.
set -euo pipefail

root=/root/spice_monitor
mkdir -p "$root"/var
cp -r spice_monitor frontend "$root"/
python3 -m venv "$root/.venv"
"$root/.venv/bin/pip" install --upgrade pip
"$root/.venv/bin/pip" install "$root" 'lupa>=2'

install -m 644 deploy/spice-monitor.service /etc/systemd/system/spice-monitor.service
systemctl daemon-reload
systemctl enable --now spice-monitor

echo "dashboard: http://127.0.0.1:8080"
echo "create the first account:"
echo "  $root/.venv/bin/spice-monitor user create --email you@example.org --admin"