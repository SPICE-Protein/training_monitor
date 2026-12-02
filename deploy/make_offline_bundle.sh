#!/usr/bin/env bash
# Build a tarball that installs with no network access.
#
# The frontend is built on a machine with bun; the Python wheel and every
# dependency are downloaded here, so the target host only runs pip against
# the bundled wheels. Usage:
#
#   deploy/make_offline_bundle.sh [output-dir]
#
# Set PYTHON to choose the interpreter used for the build (default python3).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="${1:-$root/build/spice-monitor-offline}"
py="${PYTHON:-python3}"
name="spice-monitor-offline"
stage="$out/stage"
tarball="$out/$name.tar.gz"

if [[ ! -d "$root/frontend/build" ]]; then
  if command -v bun >/dev/null 2>&1; then
    (cd "$root/frontend" && bun install --frozen-lockfile && bun run build)
  else
    echo "frontend/build is missing and bun is not installed." >&2
    echo "Build it first: cd frontend && bun install && bun run build" >&2
    exit 1
  fi
fi

rm -rf "$stage"
mkdir -p "$stage/wheels" "$stage/frontend" "$stage/deploy"

echo "collecting wheels"
"$py" -m pip download --dest "$stage/wheels" "$root[lua]" >/dev/null
"$py" -m pip wheel --no-deps --wheel-dir "$stage/wheels" "$root" >/dev/null

cp -r "$root/frontend/build" "$stage/frontend/build"
cp "$root/deploy/spice-monitor.service" "$root/deploy/Caddyfile" "$stage/deploy/"
cp "$root/README.md" "$root/LICENSE" "$stage/"

cat > "$stage/install.sh" <<'INSTALL'
#!/usr/bin/env bash
# Run as root on the target host, from the unpacked bundle.
set -euo pipefail
root=/root/spice_monitor
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$root"/var
python3 -m venv "$root/.venv"
"$root/.venv/bin/pip" install --no-index --find-links "$here/wheels" spice-monitor
cp -r "$here/frontend" "$root/"
install -m 644 "$here/deploy/spice-monitor.service" /etc/systemd/system/spice-monitor.service
systemctl daemon-reload
systemctl enable --now spice-monitor
echo "dashboard: http://127.0.0.1:8080"
echo "create the first account:"
echo "  $root/.venv/bin/spice-monitor user create --email you@example.org --admin"
INSTALL
chmod +x "$stage/install.sh"

tar -C "$stage" -czf "$tarball" .
echo "bundle: $tarball"
echo "target: tar xzf $name.tar.gz && sudo ./install.sh"