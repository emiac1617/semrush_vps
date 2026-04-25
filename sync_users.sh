#!/bin/bash
set -euo pipefail

PROJECT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
SOURCE="$PROJECT_DIR/data/u1"
USERS=("u2" "u3" "u4" "u5")

cd "$PROJECT_DIR"

RUNNING_SERVICES=$(docker compose ps --services --status running | grep '^u[1-5]$' || true)

echo "--- Cold syncing Semrush session from User1 to all other users ---"
if [ -n "$RUNNING_SERVICES" ]; then
    echo "Stopping running user containers to flush profile data..."
    docker compose stop $RUNNING_SERVICES
fi

for USER in "${USERS[@]}"; do
    DEST="$PROJECT_DIR/data/$USER"
    echo "Refreshing profile for $USER..."
    find "$DEST" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    cp -a "$SOURCE/." "$DEST/"
    find "$DEST" -name "SingletonLock" -delete 2>/dev/null
    find "$DEST" -name "SingletonCookie" -delete 2>/dev/null
    find "$DEST" -name "SingletonSocket" -delete 2>/dev/null
done

if [ -n "$RUNNING_SERVICES" ]; then
    echo "Restarting previously running user containers..."
    docker compose start $RUNNING_SERVICES
else
    echo "No user containers were running, so sync completed in offline mode."
fi

echo "✅ Sync Complete!"
