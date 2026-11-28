"""Filesystem roots for source checkouts and the frozen single-file build.

PyInstaller unpacks bundled data (templates, static files, ``version.json``)
into a temporary ``sys._MEIPASS`` directory, while settings, logs and installed
plugins must live somewhere persistent. In a source checkout both roots are the
repository's ``zerrkit/`` folder as before.

``ZBCP_DATA_DIR`` can move the persistent root of a frozen build, which is
useful when the executable is installed in a read-only location.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """Directory for persisted state (SQLite DB, logs and installed plugins)."""
    if FROZEN:
        override = os.environ.get("ZBCP_DATA_DIR", "").strip()
        return Path(override).resolve() if override else Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_root() -> Path:
    """Directory holding bundled read-only data (templates, static, version)."""
    if FROZEN:
        unpacked = getattr(sys, "_MEIPASS", None)
        if unpacked:
            return Path(unpacked).resolve()
    return app_root()
