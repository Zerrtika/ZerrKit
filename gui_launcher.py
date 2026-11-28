"""Entry point for the frozen ``ZerrkitGUI.exe`` build."""

from __future__ import annotations

import sys
from pathlib import Path

_CONTROL_PANEL = Path(__file__).resolve().parent / "control_panel"
if str(_CONTROL_PANEL) not in sys.path:
    sys.path.insert(0, str(_CONTROL_PANEL))

import gui


if __name__ == "__main__":
    raise SystemExit(gui.main())
