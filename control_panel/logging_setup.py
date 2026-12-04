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

    # Optional second sink: loguru still writes the local file above. A failed
    # or disabled central logger never affects it.
    try:
        from . import central_logger
    except ImportError:  # when control_panel/ is on sys.path
        import central_logger
    central_logger.apply()


def verbose_requested() -> bool:
    """True when console logging was explicitly enabled via the environment."""
    return os.environ.get(VERBOSE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def current_log_file() -> Path | None:
    """The log file for this app session (``None`` before ``configure()``)."""
    return CURRENT_LOG_FILE


_TAIL_CHUNK = 8192


def _decode_tail(raw: bytes) -> str:
    """Match Path.read_text()'s UTF-8 + universal-newline handling."""
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _read_tail(path: Path, count: int) -> tuple[str, int]:
    """Return ``(tail_text, total_lines)`` by scanning backwards from EOF.

    Reads in bounded chunks and retains only the last ``count`` lines, so a large
    log is never decoded into one big string. The retained tail starts after a
    line break, which is always a safe place to decode. Counting the exact total
    still walks the file, but in bounded chunks instead of one big read.
    """
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        if not position:
            return "", 0
        total_breaks = 0
        raw = b""
        collecting = True
        newer_starts_lf = False
        while position > 0:
            chunk_size = min(_TAIL_CHUNK, position)
            position -= chunk_size
            handle.seek(position)
            chunk = handle.read(chunk_size)
            total_breaks += (
                chunk.count(b"\n") + chunk.count(b"\r") - chunk.count(b"\r\n")
            )
            # A CRLF split across two chunks is counted twice above; it is one
            # line break, so subtract the duplicate.
            if chunk.endswith(b"\r") and newer_starts_lf:
                total_breaks -= 1
            newer_starts_lf = chunk.startswith(b"\n")
            if collecting:
                raw = chunk + raw
                breaks = raw.count(b"\n") + raw.count(b"\r") - raw.count(b"\r\n")
                if count > 0 and breaks > count:
                    # Drop the oldest (possibly partial) line; keep a line boundary.
                    text = _decode_tail(raw)
                    text = text[text.find("\n") + 1:]
                    collecting = False
    if collecting:
        text = _decode_tail(raw)
    total = total_breaks + (0 if text.endswith("\n") else 1)
    return text, total


def read_app_log_tail(lines: int) -> tuple[str, int, bool]:
    """Return ``(text, total_lines, has_older_lines)`` for the current app log."""
    path = CURRENT_LOG_FILE
    if path is None or not path.is_file():
        return "(no app log yet — this session has not written one)", 0, False
    tail, total = _read_tail(path, lines)
    rows = tail.splitlines()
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
