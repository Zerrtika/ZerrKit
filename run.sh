#!/usr/bin/env sh
# Console TUI for macOS / Linux (needs sanic + loguru from requirements.txt).
# Logs go to logs/ by default; pass --verbose
# (or -v) to mirror them to the console.
# Usage: ./run.sh [--verbose] [port]   (default port: 8765)
set -e
cd "$(dirname "$0")"

PY="python3"
if [ -x "./.venv/bin/python" ]; then
    PY="./.venv/bin/python"
fi

case " $* " in
    *" --verbose "*|*" -v "*) ZBCP_VERBOSE=1 ;;
    *) ZBCP_VERBOSE=0 ;;
esac
export ZBCP_VERBOSE

# -u keeps log output unbuffered when --verbose is used.
exec "$PY" -u control_panel/tui.py "$@"
