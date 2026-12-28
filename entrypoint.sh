#!/bin/sh
set -e

PUID="${PUID:-99}"
PGID="${PGID:-100}"
DATA_DIR="${DATA_DIR:-/data}"

mkdir -p "$DATA_DIR/uploads" "$DATA_DIR/inbox"

if ! getent group "$PGID" >/dev/null 2>&1; then
    groupadd -g "$PGID" fleetlog
fi
if ! id -u "$PUID" >/dev/null 2>&1; then
    useradd -u "$PUID" -g "$PGID" -M -s /sbin/nologin fleetlog
fi

chown -R "$PUID:$PGID" "$DATA_DIR"
exec gosu "$PUID:$PGID" "$@"
