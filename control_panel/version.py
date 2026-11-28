"""Application version and update checks against the main repository.

The local version lives in ``version.json`` at the repository root (the same
file name is published in the main repository for remote checks). Everything is
standard library only: HTTP uses ``urllib`` with a fixed timeout and the
optional ``git pull`` update uses a fixed argv list with ``shell=False``.
HTTP request data never reaches either of them.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from typing import Any
from urllib.request import Request, urlopen

try:
    from . import host
    from .paths import app_root, resource_root
except ImportError:  # when control_panel/ is on sys.path
    import host
    from paths import app_root, resource_root

ROOT = app_root()
VERSION_FILE = resource_root() / "version.json"

REPOSITORY_URL = "https://github.com/Zerrtika/ZerrKit"
VERSION_URL = "https://raw.githubusercontent.com/Zerrtika/ZerrKit/main/version.json"
LATEST_RELEASE_API = "https://api.github.com/repos/Zerrtika/ZerrKit/releases/latest"
RELEASES_URL = REPOSITORY_URL + "/releases"
DOWNLOAD_URL = REPOSITORY_URL + "/archive/refs/heads/main.zip"

REQUEST_TIMEOUT = 10  # seconds, per request
MAX_RESPONSE_BYTES = 1024 * 1024
CACHE_SECONDS = 600  # successful and failed checks are cached briefly
FALLBACK_VERSION = "0.0.1"

_cache: dict[str, Any] | None = None


def current_version() -> str:
    """Read the local version, falling back to the built-in constant."""
    try:
        data = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
        value = str(data.get("version", "")).strip()
        if value:
            return value
    except (OSError, ValueError, AttributeError):
        pass
    return FALLBACK_VERSION


def parse_version(value: str) -> tuple[int, int, int]:
    """Turn ``v1.2.3``-style text into a comparable numeric tuple."""
    parts = [int(part) for part in re.findall(r"\d+", str(value))][:3]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)  # type: ignore[return-value]


def compare(left: str, right: str) -> int:
    """Return -1 / 0 / 1 when ``left`` is older / equal / newer than ``right``."""
    a, b = parse_version(left), parse_version(right)
    return (a > b) - (a < b)


def _fetch_json(url: str) -> dict[str, Any]:
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json, application/json",
            "User-Agent": f"ZerrKit-Control-Panel/{current_version()}",
        },
    )
    with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Update response is too large.")
    parsed = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(parsed, dict):
        raise ValueError("Update response is not a JSON object.")
    return parsed


def check(*, force: bool = False) -> dict[str, Any]:
    """Check the main repository for a newer version.

    Returns a JSON-friendly dict: ``ok``, ``current``, ``latest``,
    ``update_available``, ``checked_at``, ``notes``, ``error``,
    ``release_url``, ``download_url`` and ``source``. Results are cached in
    memory for ``CACHE_SECONDS``; ``force=True`` bypasses the cache.
    """
    global _cache
    now = time.time()
    if (
        not force
        and _cache is not None
        and now - float(_cache["at"]) < CACHE_SECONDS
    ):
        return dict(_cache["result"])

    current = current_version()
    latest = ""
    notes = ""
    source = ""
    error = ""
    try:
        data = _fetch_json(VERSION_URL)
        latest = str(data.get("version", "")).strip()
        notes = str(data.get("notes", "")).strip()
        source = "version.json"
        if not latest:
            raise ValueError("Remote version.json has no version field.")
    except Exception as first_error:
        # Repositories without version.json can still publish a release tag.
        try:
            data = _fetch_json(LATEST_RELEASE_API)
            latest = str(data.get("tag_name", "")).strip()
            notes = str(data.get("body", "")).strip().splitlines()[0]
            notes = notes[:400]
            source = "GitHub release"
            if not latest:
                raise ValueError("Latest release has no tag name.")
        except Exception as second_error:
            error = (
                "Could not check for updates: "
                f"{second_error}. (version.json: {first_error})"
            )[:500]

    result: dict[str, Any] = {
        "ok": not error,
        "current": current,
        "latest": latest or None,
        "update_available": bool(latest and compare(latest, current) > 0),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "notes": notes[:500],
        "error": error,
        "source": source,
        "release_url": RELEASES_URL,
        "download_url": DOWNLOAD_URL,
        "is_git_checkout": is_git_checkout(),
    }
    _cache = {"at": now, "result": dict(result)}
    return result


def is_git_checkout() -> bool:
    """True when this installation has a ``.git`` directory or file."""
    return (ROOT / ".git").exists()


def update_via_git() -> tuple[bool, str]:
    """Fast-forward this checkout. No request data is passed to subprocess."""
    if not is_git_checkout():
        return False, "This install is not a git checkout; use the download link instead."
    try:
        finished = subprocess.run(
            ["git", "pull", "--ff-only"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            **host.hidden_process_kwargs(),
        )
    except FileNotFoundError:
        return False, "git is not installed on this host; use the download link instead."
    except subprocess.TimeoutExpired:
        return False, "git pull timed out; try again or use the download link."
    output = (finished.stdout + "\n" + finished.stderr).strip()
    if finished.returncode != 0:
        return False, ("git pull failed: " + output[-400:]).strip()
    message = "Repository updated. Restart the panel to load the new code."
    if output:
        message += " " + output[-300:]
    return True, message
