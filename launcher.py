"""Entry point used by the frozen ``Zerrkit.exe`` build.

Double-clicking the executable opens the console TUI. Pass ``--server`` to run
only the HTTP server (the same as ``python control_panel/app.py``); any other
arguments are forwarded to the chosen entry point.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Source checkouts keep the control panel modules in a subfolder; PyInstaller
# bundles them at the top level, where its importer resolves them by name.
_CONTROL_PANEL = Path(__file__).resolve().parent / "control_panel"
if str(_CONTROL_PANEL) not in sys.path:
    sys.path.insert(0, str(_CONTROL_PANEL))

import app
import tui


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--server":
        return app.main(args[1:])
    if args and args[0] == "--gui":
        import gui  # loaded on demand so ordinary launches skip tkinter

        return gui.main(args[1:])
    return tui.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
