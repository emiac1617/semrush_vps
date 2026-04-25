#!/usr/bin/env bash
set -euo pipefail

RESOLUTION="${VNC_RESOLUTION:-1920x1080}"
START_COMMAND=""

for candidate in google-chrome-stable google-chrome chromium chromium-browser; do
    if command -v "$candidate" >/dev/null 2>&1; then
        START_COMMAND="$candidate"
        break
    fi
done

if [ -z "$START_COMMAND" ]; then
    echo "No supported browser found" >&2
    exit 1
fi

DEFAULT_ARGS="--start-maximized"
ARGS=${APP_ARGS:-$DEFAULT_ARGS}
LOG_FILE=/tmp/browser_startup.log

ensure_resolution() {
    while true; do
        DISPLAY=:1 xrandr -s "$RESOLUTION" >/dev/null 2>&1 || true
        DISPLAY=:1 wmctrl -r "New Tab" -b add,maximized_vert,maximized_horz >/dev/null 2>&1 || true
        DISPLAY=:1 wmctrl -r "Google Chrome" -b add,maximized_vert,maximized_horz >/dev/null 2>&1 || true
        DISPLAY=:1 wmctrl -r "Chromium" -b add,maximized_vert,maximized_horz >/dev/null 2>&1 || true
        sleep 5
    done
}

launch_browser() {
    echo "Launching $START_COMMAND with DISPLAY=:1" >> "$LOG_FILE"
    DISPLAY=:1 "$START_COMMAND" $ARGS >> "$LOG_FILE" 2>&1 &
}

ensure_resolution &
sleep 6

while true; do
    if ! pgrep -x "$(basename "$START_COMMAND")" >/dev/null 2>&1; then
        launch_browser
        sleep 4
    fi
    sleep 2
done
