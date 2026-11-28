"""Loguru setup: one file per app session in ``logs/``, console only when asked.

``run_tui.bat`` keeps the console clean; ``run_tui_verbose.bat`` sets
``ZBCP_VERBOSE=1`` (or pass ``--verbose``) to mirror logs to the console.
Restarting the app starts a new log file instead of appending to the old one.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

from loguru import logger

try:
    from .paths import app_root
except ImportError:  # when control_panel/ is on sys.path
    from paths import app_root

ROOT = app_root()
LOG_DIR = ROOT / "logs"
VERBOSE_ENV = "ZBCP_VERBOSE"

FILE_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | "
    "{name}:{function}:{line} | {message}"
)
CONSOLE_FORMAT = (
    "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | "
    "<level>{message}</level>"
)

_configured = False
CURRENT_LOG_FILE: Path | None = None


def session_log_file() -> Path:
    """Pick a fresh log file name for this app start (one file per session)."""
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    base = f"control_panel_{stamp}_{os.getpid()}"
    candidate = LOG_DIR / f"{base}.log"
    suffix = 1
    while candidate.exists():  # guard against PID reuse within the same second
        candidate = LOG_DIR / f"{base}-{suffix}.log"
        suffix += 1
    return candidate


def configure(verbose: bool | None = None) -> None:
    """Install sinks. Safe to call more than once (only the first takes effect)."""
    global _configured, CURRENT_LOG_FILE
    if _configured:
        return
    _configured = True

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.remove()  # drop loguru's default stderr sink
    CURRENT_LOG_FILE = session_log_file()
    logger.add(
        CURRENT_LOG_FILE,
        level="DEBUG",
        rotation="10 MB",
        retention="14 days",
        compression="zip",
        encoding="utf-8",
        format=FILE_FORMAT,
    )
    if verbose is None:
        verbose = os.environ.get(VERBOSE_ENV, "").strip().lower() in {
            "1", "true", "yes", "on"
        }
    if verbose:
        logger.add(sys.stderr, level="DEBUG", format=CONSOLE_FORMAT)


def verbose_requested() -> bool:
    """True when console logging was explicitly enabled via the environment."""
    return os.environ.get(VERBOSE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def current_log_file() -> Path | None:
    """The log file for this app session (``None`` before ``configure()``)."""
    return CURRENT_LOG_FILE


def read_app_log_tail(lines: int) -> tuple[str, int, bool]:
    """Return ``(text, total_lines, has_older_lines)`` for the current app log."""
    path = CURRENT_LOG_FILE
    if path is None or not path.is_file():
        return "(no app log yet — this session has not written one)", 0, False
    rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(rows)
    shown = rows[-lines:] if lines < total else rows
    text = "\n".join(shown)
    if shown and total > lines:
        text += "\n"
    return text, total, total > lines


def _old_logs() -> list[Path]:
    """App logs from earlier sessions; the current session's rotations stay."""
    if CURRENT_LOG_FILE is None or not LOG_DIR.is_dir():
        return []
    current_name = CURRENT_LOG_FILE.name
    current_stem = CURRENT_LOG_FILE.stem
    return [
        path for path in LOG_DIR.iterdir()
        if path.is_file()
        and path.suffix in {".log", ".zip"}
        and path.name != current_name
        and not path.name.startswith(current_stem)
    ]


def old_log_stats() -> tuple[int, int]:
    """Count and total size of app logs that cleanup would remove."""
    files = _old_logs()
    return len(files), sum(path.stat().st_size for path in files)


def clean_old_logs() -> tuple[int, int]:
    """Delete old app logs, keeping the current session's log and rotations."""
    removed = 0
    freed = 0
    for path in _old_logs():
        try:
            size = path.stat().st_size
            path.unlink()
        except OSError as exc:
            logger.warning("Could not delete old log {}: {}", path.name, exc)
            continue
        removed += 1
        freed += size
    if removed:
        logger.info("Deleted {} old app log file(s), freed {} bytes", removed, freed)
    return removed, freed
