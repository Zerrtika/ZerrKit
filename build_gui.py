"""Build the cross-platform GUI executable with PyInstaller.

Mirrors the GUI part of build.bat but uses os.pathsep for --add-data so the
same command works on Windows, macOS and Linux release runners.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)

try:
    import PyInstaller.__main__ as pyinstaller
except ImportError:
    raise SystemExit("Install PyInstaller first: pip install 'pyinstaller>=6,<7'")

sep = os.pathsep
args = [
    "--noconfirm", "--onefile", "--clean", "--noconsole",
    "--name", "ZerrkitGUI",
    "--distpath", str(ROOT / "dist"),
    "--workpath", str(ROOT / "build"),
    "--specpath", str(ROOT),
    "--paths", "control_panel",
    "--add-data", f"control_panel/templates{sep}control_panel/templates",
    "--add-data", f"control_panel/static{sep}control_panel/static",
    "--add-data", f"version.json{sep}.",
    "--hidden-import", "sanic",
    "--hidden-import", "loguru",
    "--hidden-import", "redis",
    "--hidden-import", "psycopg",
    "--hidden-import", "psycopg.rows",
    "--hidden-import", "pymysql",
    "--collect-all", "psycopg_binary",
    "--collect-data", "tracerite",
    "gui_launcher.py",
]
print("Building ZerrkitGUI with PyInstaller", flush=True)
pyinstaller.run(args)
