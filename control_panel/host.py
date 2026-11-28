"""Host OS detection shared by the web UI, plugin validation and process control.

Returns one of ``windows``, ``macos`` or ``linux`` (or ``unknown`` on an
unrecognized platform). Standard library only.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from typing import Any

WINDOWS = "windows"
MACOS = "macos"
LINUX = "linux"
UNKNOWN = "unknown"
KNOWN = (WINDOWS, LINUX, MACOS)

_DISPLAY = {
    WINDOWS: "Windows",
    MACOS: "macOS",
    LINUX: "Linux",
    UNKNOWN: "Unknown OS",
}


def detect_os() -> str:
    """Detect the current host OS, with a conservative fallback."""
    system = platform.system().strip().lower()
    if system == "windows" or os.name == "nt":
        return WINDOWS
    if system == "darwin" or sys.platform == "darwin":
        return MACOS
    if system == "linux" or sys.platform.startswith("linux"):
        return LINUX
    return UNKNOWN


HOST_OS = detect_os()
IS_WINDOWS = HOST_OS == WINDOWS
IS_MACOS = HOST_OS == MACOS
IS_LINUX = HOST_OS == LINUX
IS_POSIX = not IS_WINDOWS


def display_name(host_os: str | None = None) -> str:
    """Human-readable name for an OS key."""
    return _DISPLAY.get(host_os or HOST_OS, "Unknown OS")


def hidden_process_kwargs() -> dict[str, Any]:
    """Subprocess kwargs that keep short helper commands off the desktop.

    Without this, every ``netstat`` poll from the GUI flashes an empty console
    window on Windows. POSIX launches need no extra flags.
    """
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}
