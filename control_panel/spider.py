"""Spider (spider.cloud) web-scraping credentials and settings.

The control panel owns one Spider API key plus a few scrape defaults. Plugins
that need page metadata (Bookmarks, for example) can import this module and
call :func:`scrape`, so the key is stored once and never copied into a plugin's
own settings file. The key lives in the database, is masked for display, and is
never written to a log line or returned by an API response.

Only the fixed Spider endpoint is called. Request data selects a scraped URL,
never a host, path or command, and only plain ``http``/``https`` URLs are
accepted.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request

try:
    from . import db, http_client
except ImportError:  # when control_panel/ is on sys.path
    import db
    import http_client

BASE_URL = "https://api.spider.cloud"
_SETTINGS_KEY = "spider_settings"
_API_KEY = "spider_api_key"
_UPDATED_KEY = "spider_updated_at"

FORMATS = ("markdown", "text", "raw")
DEFAULT_SETTINGS: dict[str, Any] = {
    "return_format": "markdown",
    "timeout": 30,
    "readability": True,
    "cache": True,
    "max_chars": 20000,
}
MIN_TIMEOUT, MAX_TIMEOUT = 5, 120
MIN_CHARS, MAX_CHARS = 1000, 200000
MAX_KEY_LENGTH = 4096
REQUEST_TIMEOUT_SLACK = 15


def _truthy(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def api_key() -> str:
    return str(db.get_setting(_API_KEY, "") or "").strip()


def masked_key() -> str:
    value = api_key()
    if not value:
        return ""
    if len(value) <= 4:
        return "\u2022" * len(value)
    return "\u2022" * min(len(value) - 4, 12) + value[-4:]


def _saved_settings() -> dict[str, Any]:
    try:
        raw = json.loads(str(db.get_setting(_SETTINGS_KEY, "") or "{}"))
    except (TypeError, ValueError):
        raw = {}
    return raw if isinstance(raw, dict) else {}


def settings() -> dict[str, Any]:
    """Validated scrape defaults, falling back to the built-in values."""
    raw = _saved_settings()
    return_format = str(raw.get("return_format") or DEFAULT_SETTINGS["return_format"])
    if return_format not in FORMATS:
        return_format = str(DEFAULT_SETTINGS["return_format"])
    try:
        timeout = int(raw.get("timeout", DEFAULT_SETTINGS["timeout"]))
    except (TypeError, ValueError):
        timeout = int(DEFAULT_SETTINGS["timeout"])
    timeout = min(max(timeout, MIN_TIMEOUT), MAX_TIMEOUT)
    try:
        max_chars = int(raw.get("max_chars", DEFAULT_SETTINGS["max_chars"]))
    except (TypeError, ValueError):
        max_chars = int(DEFAULT_SETTINGS["max_chars"])
    max_chars = min(max(max_chars, MIN_CHARS), MAX_CHARS)
    return {
        "return_format": return_format,
        "timeout": timeout,
        "readability": _truthy(raw.get("readability"), True),
        "cache": _truthy(raw.get("cache"), True),
        "max_chars": max_chars,
    }


def configured() -> bool:
    """True when an API key is saved, so scraping can run."""
    return bool(api_key())


def config() -> dict[str, Any]:
    """Displayable state for the Settings page (never the full key)."""
    current = settings()
    return {
        **current,
        "configured": configured(),
        "masked_key": masked_key(),
        "base_url": BASE_URL,
        "updated_at": str(db.get_setting(_UPDATED_KEY, "") or ""),
    }


def save(
    api_key_text: str,
    return_format: str = "markdown",
    timeout: str | int = 30,
    readability: bool = True,
    cache_enabled: bool = True,
    max_chars: str | int = 20000,
) -> dict[str, Any]:
    """Validate and store the key and scrape defaults.

    An empty key keeps the saved one, the same rule as the AI Manager, so a
    settings edit never requires pasting the secret again.
    """
    new_key = str(api_key_text or "").strip()
    if len(new_key) > MAX_KEY_LENGTH or "\n" in new_key or "\r" in new_key:
        raise ValueError("That API key is too long or contains a line break.")
    if not new_key:
        new_key = api_key()

    fmt = str(return_format or DEFAULT_SETTINGS["return_format"]).strip().lower()
    if fmt not in FORMATS:
        raise ValueError("Return format must be markdown, text or raw.")
    try:
        timeout_value = int(str(timeout).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Timeout must be a number of seconds.") from exc
    if not MIN_TIMEOUT <= timeout_value <= MAX_TIMEOUT:
        raise ValueError(f"Timeout must be between {MIN_TIMEOUT} and {MAX_TIMEOUT} seconds.")
    try:
        chars = int(str(max_chars).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Content limit must be a number of characters.") from exc
    chars = min(max(chars, MIN_CHARS), MAX_CHARS)

    if new_key:
        db.set_setting(_API_KEY, new_key)
        db.set_setting(_UPDATED_KEY, datetime.now().isoformat(timespec="seconds"))
    db.set_setting(_SETTINGS_KEY, json.dumps({
        "return_format": fmt,
        "timeout": timeout_value,
        "readability": bool(readability),
        "cache": bool(cache_enabled),
        "max_chars": chars,
    }, sort_keys=True))
    return config()


def clear_key() -> dict[str, Any]:
    """Remove the API key but keep the scrape defaults."""
    db.set_setting(_API_KEY, "")
    db.set_setting(_UPDATED_KEY, "")
    return config()


def validate_url(value: str) -> str:
    """Accept only an absolute http(s) URL without embedded credentials."""
    text = str(value or "").strip()
    if len(text) > 2048:
        raise ValueError("That URL is too long.")
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Enter a full http:// or https:// URL.")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not supported.")
    return text


def _error(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message}


def scrape(
    url: str,
    *,
    return_format: str | None = None,
    max_chars: int | None = None,
    timeout: float | None = None,
    readability: bool | None = None,
) -> dict[str, Any]:
    """Scrape one page through Spider and return its content.

    The result is ``{"ok", "url", "content", "status", "cost", "error"}``.
    Network and provider errors are returned, never raised, so a page handler
    can show a short message instead of failing the request.
    """
    if not configured():
        return _error("No Spider API key saved. Add one in Settings first.")
    try:
        target = validate_url(url)
    except ValueError as exc:
        return _error(str(exc))
    current = settings()
    fmt = return_format if return_format in FORMATS else current["return_format"]
    limit_chars = max_chars if isinstance(max_chars, int) and max_chars > 0 else current["max_chars"]
    payload = {
        "url": target,
        "limit": 1,
        "return_format": fmt,
        "readability": current["readability"] if readability is None else bool(readability),
        "cache": current["cache"],
        "request_timeout": current["timeout"],
    }
    request = Request(
        BASE_URL + "/scrape",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key(),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "ZerrtikaHostControlPanel/1.0",
        },
        method="POST",
    )
    try:
        with http_client.urlopen(
            request, float(timeout or (current["timeout"] + REQUEST_TIMEOUT_SLACK))
        ) as response:
            raw = response.read(8_000_000)
    except HTTPError as exc:
        return _error(f"Spider returned HTTP {exc.code}. Check the API key and credits.")
    except (URLError, TimeoutError, OSError) as exc:
        return _error(f"Could not reach Spider ({type(exc).__name__}).")
    try:
        payload_out = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return _error("Spider did not return valid JSON.")
    items = payload_out.get("results") if isinstance(payload_out, dict) else payload_out
    if not isinstance(items, list) or not items:
        return _error("Spider returned no page data.")
    page = items[0] if isinstance(items[0], dict) else {}
    status = page.get("status")
    content = str(page.get("content") or "")
    if not content:
        detail = str(page.get("error") or "").strip()
        suffix = f": {detail[:200]}" if detail else ""
        return _error(f"Spider could not scrape that page (status {status}){suffix}")
    costs = page.get("costs") if isinstance(page.get("costs"), dict) else {}
    return {
        "ok": True,
        "url": str(page.get("url") or target),
        "content": content[:limit_chars],
        "status": status,
        "cost": costs.get("total_cost"),
        "title": str(page.get("title") or ""),
    }


def test_connection() -> tuple[bool, str]:
    """Scrape a fixed tiny page so the button can confirm key and quota."""
    result = scrape(
        "https://example.com", return_format="markdown", max_chars=MIN_CHARS
    )
    if not result["ok"]:
        return False, str(result["error"])
    length = len(str(result["content"]))
    cost = result.get("cost")
    detail = f"Spider OK: example.com returned {length} characters"
    if isinstance(cost, (int, float)) and cost > 0:
        detail += f" (cost ${cost:.6f})"
    return True, detail + "."
