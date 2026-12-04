"""Optional bridge from loguru to a ZerrKit Logger instance.

Loguru remains the default (and local) logger. When the central logger is
enabled in Settings, a second sink queues entries to a ZerrKit Logger server
over HTTP. The queue and worker thread keep page requests off the network path;
a missing or unreachable server never raises into the application.
"""

from __future__ import annotations

import ipaddress
import json
import queue
import re
import threading
import urllib.error
import urllib.request
from datetime import timezone
from typing import Any

from loguru import logger

try:
    from . import db, settings
except ImportError:  # when control_panel/ is on sys.path
    import db
    import settings

ENABLED_KEY = "central_logger_enabled"
HOST_KEY = "central_logger_host"
PORT_KEY = "central_logger_port"
TOKEN_KEY = "central_logger_token"
SOURCE_KEY = "central_logger_source"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080
DEFAULT_SOURCE = "zerrkit"
SINK_LEVEL = "INFO"
BATCH_SIZE = 50
QUEUE_SIZE = 5000
REQUEST_TIMEOUT = 3

SOURCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
LEVELS = {
    "TRACE": "debug",
    "DEBUG": "debug",
    "INFO": "info",
    "SUCCESS": "info",
    "WARNING": "warn",
    "ERROR": "error",
    "CRITICAL": "fatal",
}


def enabled() -> bool:
    value = str(db.get_setting(ENABLED_KEY, "0") or "0").strip().lower()
    return value in {"1", "true", "yes", "on"}


def host() -> str:
    return str(db.get_setting(HOST_KEY, DEFAULT_HOST) or DEFAULT_HOST).strip() or DEFAULT_HOST


def port() -> int:
    try:
        value = int(str(db.get_setting(PORT_KEY, str(DEFAULT_PORT)) or DEFAULT_PORT))
    except (TypeError, ValueError):
        return DEFAULT_PORT
    return value if 1 <= value <= 65535 else DEFAULT_PORT


def source() -> str:
    value = str(db.get_setting(SOURCE_KEY, DEFAULT_SOURCE) or DEFAULT_SOURCE).strip()
    return value if SOURCE_RE.match(value) else DEFAULT_SOURCE


def token() -> str:
    return str(db.get_setting(TOKEN_KEY, "") or "").strip()


def masked_token() -> str:
    value = token()
    if not value:
        return ""
    if len(value) <= 8:
        return value[:2] + "…"
    return f"{value[:6]}…{value[-4:]}"


def config() -> dict[str, Any]:
    """Current settings for the Settings page (never includes the plaintext token)."""
    return {
        "enabled": enabled(),
        "host": host(),
        "port": port(),
        "source": source(),
        "token_masked": masked_token(),
        "has_token": bool(token()),
    }


def save(
    enabled_text: str,
    host_text: str,
    port_text: str,
    token_text: str,
    source_text: str,
) -> dict[str, Any]:
    """Validate and store the settings, then reconfigure the live sink."""
    host_value = settings.validate_bind_host(host_text)
    try:
        port_value = int(str(port_text).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Port must be a number between 1 and 65535.") from exc
    if not 1 <= port_value <= 65535:
        raise ValueError("Port must be between 1 and 65535.")

    source_value = str(source_text or "").strip() or DEFAULT_SOURCE
    if not SOURCE_RE.match(source_value):
        raise ValueError("Source must be 1-80 letters, digits, dots, underscores or hyphens.")

    is_on = str(enabled_text).strip().lower() in {"1", "true", "yes", "on"}
    token_value = str(token_text or "").strip() or token()  # blank keeps the saved token
    if is_on and not token_value:
        raise ValueError("Enter an ingest token before enabling central logging.")

    db.set_setting(ENABLED_KEY, "1" if is_on else "0")
    db.set_setting(HOST_KEY, host_value)
    db.set_setting(PORT_KEY, str(port_value))
    db.set_setting(SOURCE_KEY, source_value)
    db.set_setting(TOKEN_KEY, token_value)
    apply()
    return config()


def _base_url(host_value: str, port_value: int) -> str:
    if ":" in host_value and not host_value.startswith("["):
        host_value = f"[{host_value}]"
    return f"http://{host_value}:{port_value}"


def post_batch(
    entries: list[dict[str, Any]],
    host_value: str,
    port_value: int,
    token_value: str,
    timeout: float = REQUEST_TIMEOUT,
) -> None:
    """POST one batch; raises on HTTP/network errors so callers can report them."""
    body = json.dumps({"entries": entries}).encode("utf-8")
    request = urllib.request.Request(
        _base_url(host_value, port_value) + "/api/v1/logs/batch",
        data=body,
        headers={
            "Authorization": f"Bearer {token_value}",
            "Content-Type": "application/json",
            "User-Agent": "zerrkit-central-logger/1",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()


def test_connection(host_text: str, port_text: str, token_text: str) -> tuple[bool, str]:
    """Send one real entry to verify host, port and token without saving them."""
    host_value = settings.validate_bind_host(host_text)
    try:
        port_value = int(str(port_text).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Port must be a number between 1 and 65535.") from exc
    if not 1 <= port_value <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    token_value = str(token_text or "").strip() or token()
    if not token_value:
        raise ValueError("Enter an ingest token to test the connection.")
    entry = {
        "source": source(),
        "level": "info",
        "message": "ZerrKit control panel connection test",
        "fields": {"test": True},
    }
    try:
        post_batch([entry], host_value, port_value, token_value)
    except urllib.error.HTTPError as exc:
        return False, f"Logger returned HTTP {exc.code}. Check the host, port and token."
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, f"Could not reach the Logger: {reason}"
    return True, f"Sent a test entry to {host_value}:{port_value}."


def _entry(record: dict[str, Any]) -> dict[str, Any]:
    timestamp = record["time"]
    if getattr(timestamp, "tzinfo", None) is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    fields: dict[str, Any] = {}
    extra = record.get("extra") or {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            if key in {"_", "function", "name"}:
                continue
            if isinstance(value, (str, int, float, bool)):
                fields[str(key)[:40]] = value
    fields["logger"] = str(record.get("name", ""))[:120]
    exception = record.get("exception")
    if exception is not None:
        fields["exception"] = str(exception)[:4000]
    return {
        "timestamp": timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "source": source(),
        "level": LEVELS.get(str(record["level"].name).upper(), "info"),
        "message": str(record["message"])[:16000],
        "fields": fields,
    }


class _Bridge:
    """Loguru sink: enqueue records and post them from one daemon thread."""

    def __init__(self) -> None:
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=QUEUE_SIZE)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run, name="zerrkit-central-logger", daemon=True
            )
            self._thread.start()

    def _run(self) -> None:
        while True:
            entries: list[dict[str, Any]] = []
            try:
                entries.append(self._queue.get(timeout=1.0))
            except queue.Empty:
                continue
            while len(entries) < BATCH_SIZE:
                try:
                    entries.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            try:
                post_batch(entries, host(), port(), token())
            except Exception:
                # The local log file is authoritative; never propagate a remote failure.
                pass

    def write(self, message: Any) -> None:
        record = getattr(message, "record", None)
        if record is None:
            return
        try:
            entry = _entry(record)
        except Exception:
            return
        try:
            self._queue.put_nowait(entry)
        except queue.Full:
            pass


_bridge = _Bridge()
_sink_id: int | None = None


def apply() -> None:
    """Add, replace or remove the loguru sink to match the saved settings."""
    global _sink_id
    if _sink_id is not None:
        try:
            logger.remove(_sink_id)
        except ValueError:
            pass
        _sink_id = None
    if not enabled():
        return
    _bridge.start()
    _sink_id = logger.add(_bridge.write, level=SINK_LEVEL, format="{message}", catch=True)
