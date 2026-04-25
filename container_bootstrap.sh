#!/usr/bin/env bash
set -euo pipefail

fix_path() {
    local target="$1"
    mkdir -p "$target"
    chown -R 1000:1000 "$target"
}

fix_path /home/kasm-user/.config
fix_path /home/kasm-user/.cache
fix_path /home/kasm-user/.local
fix_path /tmp/.ICE-unix

if command -v runuser >/dev/null 2>&1; then
    exec runuser -u kasm-user -- /dockerstartup/vnc_startup.sh "$@"
fi

exec su -s /bin/bash -c "/dockerstartup/vnc_startup.sh $*" kasm-user
