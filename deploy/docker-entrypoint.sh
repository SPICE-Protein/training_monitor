#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# A fresh GCE persistent disk or a host bind mount arrives owned by root. The
# server runs as uid 10001, so fix the mount root before dropping privileges.
# The fast path only touches the top level, because everything below it is
# created by the server. An existing tree copied from the root-run systemd
# install is fixed recursively once, when the database itself is not writable.
set -eu

db_path="${SPICE_MONITOR_DB:-/data/monitor.db}"
data_dir="$(dirname "$db_path")"

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$data_dir"
    chown 10001:10001 "$data_dir" 2>/dev/null || true
    if ! gosu 10001:10001 test -w "$db_path" 2>/dev/null; then
        echo "spice-monitor: fixing ownership of $data_dir" >&2
        chown -R 10001:10001 "$data_dir" 2>/dev/null || true
    fi
    if ! gosu 10001:10001 test -w "$data_dir"; then
        echo "spice-monitor: $data_dir is not writable by uid 10001" >&2
        exit 1
    fi
    exec gosu 10001:10001 "$@"
fi

if [ ! -w "$data_dir" ]; then
    echo "spice-monitor: $data_dir is not writable by uid $(id -u)" >&2
    exit 1
fi

exec "$@"
