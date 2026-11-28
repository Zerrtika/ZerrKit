#!/usr/bin/env sh
# Desktop GUI for macOS / Linux (needs sanic + loguru and a Tk installation).
# Logs go to logs/ by default; pass --verbose (or -v) to mirror them.
# Usage: ./run_gui.sh [--verbose] [port]   (default port: 8765)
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

exec "$PY" -u control_panel/gui.py "$@"
