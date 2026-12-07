"""Username/password authentication with signed session cookies.

Authentication is **on by default**. A fresh install has no credentials yet, so
it shows a one-time `/auth/setup` form; until that form is submitted no page is
reachable except setup and `/health`. Settings can disable login explicitly,
which keeps the saved credentials for a quick re-enable. Passwords are stored
as PBKDF2 hashes with a random signing secret; no password is ever stored in
plain text or logged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from typing import Any

try:
    from . import db
except ImportError:  # when control_panel/ is on sys.path
    import db

try:
    from loguru import logger
except ImportError:  # pragma: no cover - loguru is a runtime dependency
    import logging
    logger = logging.getLogger(__name__)  # type: ignore[assignment]

ENABLED_KEY = "auth_enabled"
USERNAME_KEY = "auth_username"
PASSWORD_KEY = "auth_password_hash"
SECRET_KEY = "auth_secret"
SESSION_SECONDS_KEY = "auth_session_seconds"
SESSION_COOKIE = "zkit_session"

SESSION_SECONDS = 12 * 60 * 60
# (label, seconds) pairs exposed on the Settings page.
SESSION_OPTIONS = (
    ("12h", 12 * 60 * 60),
    ("24h", 24 * 60 * 60),
    ("3d", 3 * 24 * 60 * 60),
    ("7d", 7 * 24 * 60 * 60),
    ("14d", 14 * 24 * 60 * 60),
    ("31d", 31 * 24 * 60 * 60),
)
HASH_ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 200_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,32}$")
MAX_ATTEMPTS = 5
ATTEMPT_WINDOW = 60.0

_attempts: dict[str, list[float]] = {}
_attempts_lock = threading.Lock()


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def enabled() -> bool:
    """Whether login enforcement is active (default: yes)."""
    try:
        return _truthy(db.get_setting(ENABLED_KEY, "1"))
    except Exception:
        # Fail closed: a database error must not open the panel.
        return True


def configured() -> bool:
    """Whether an administrator has saved a password hash."""
    try:
        return bool(str(db.get_setting(PASSWORD_KEY, "") or "").strip())
    except Exception:
        return False


def needs_setup() -> bool:
    """Authentication is on but no credentials exist yet."""
    return enabled() and not configured()


def username() -> str:
    try:
        return str(db.get_setting(USERNAME_KEY, "admin") or "admin")
    except Exception:
        return "admin"


def status() -> dict[str, Any]:
    return {
        "enabled": enabled(), "username": username(),
        "session_seconds": session_seconds(),
        "configured": configured(), "needs_setup": needs_setup(),
    }


def session_seconds() -> int:
    """Saved session lifetime; existing tokens keep their original expiry."""
    try:
        value = int(db.get_setting(SESSION_SECONDS_KEY, str(SESSION_SECONDS)) or SESSION_SECONDS)
    except (TypeError, ValueError):
        return SESSION_SECONDS
    return value if value in {seconds for _, seconds in SESSION_OPTIONS} else SESSION_SECONDS


def set_session_duration(seconds: int) -> int:
    value = int(seconds)
    if value not in {option for _, option in SESSION_OPTIONS}:
        raise ValueError("Choose one of the listed session durations.")
    db.set_setting(SESSION_SECONDS_KEY, str(value))
    return value


def _secret() -> str:
    """Return the signing secret, creating one on first use."""
    value = str(db.get_setting(SECRET_KEY, "") or "")
    if not value:
        value = secrets.token_hex(32)
        db.set_setting(SECRET_KEY, value)
    return value


def hash_password(password: str, *, salt: str | None = None) -> str:
    salt_bytes = bytes.fromhex(salt) if salt else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt_bytes, ITERATIONS
    )
    return f"{HASH_ALGORITHM}${ITERATIONS}${salt_bytes.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verification; malformed hashes are rejected."""
    try:
        algorithm, iterations, salt, expected = str(stored or "").split("$", 3)
        if algorithm != HASH_ALGORITHM:
            return False
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iterations)
        )
        return hmac.compare_digest(actual.hex(), expected)
    except (ValueError, TypeError):
        return False


def set_credentials(user: str, password: str, *, enable: bool = True) -> None:
    """Validate and store credentials; rotating the secret signs out old sessions."""
    name = str(user or "").strip()
    if not USERNAME_RE.match(name):
        raise ValueError("Username must be 3-32 characters: letters, digits or . _ @ -")
    secret_password = str(password or "")
    if len(secret_password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(secret_password) > MAX_PASSWORD_LENGTH:
        raise ValueError("Password is too long.")
    db.set_setting(USERNAME_KEY, name)
    db.set_setting(PASSWORD_KEY, hash_password(secret_password))
    db.set_setting(SECRET_KEY, secrets.token_hex(32))
    db.set_setting(ENABLED_KEY, "1" if enable else "0")


def disable() -> None:
    """Stop enforcing login but keep the saved credentials for a quick re-enable."""
    db.set_setting(ENABLED_KEY, "0")


def authenticate(user: str, password: str) -> bool:
    if not enabled():
        return False
    if not hmac.compare_digest(str(user or "").strip(), username()):
        return False
    stored = str(db.get_setting(PASSWORD_KEY, "") or "")
    return verify_password(str(password or ""), stored)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_session(user: str) -> str:
    """Create a signed, expiring cookie value for the authenticated user."""
    payload = json.dumps(
        {"u": str(user), "exp": int(time.time()) + session_seconds()},
        separators=(",", ":"),
    ).encode("utf-8")
    body = _b64(payload)
    signature = _b64(hmac.new(_secret().encode("ascii"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{signature}"


def read_session(token: str) -> str | None:
    """Return the authenticated username for a valid, unexpired token."""
    try:
        body, signature = str(token or "").split(".", 1)
        expected = _b64(
            hmac.new(_secret().encode("ascii"), body.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(signature, expected):
            return None
        payload = json.loads(_unb64(body))
        if not isinstance(payload, dict) or float(payload.get("exp", 0)) <= time.time():
            return None
        user = str(payload.get("u", ""))
        # A username or password change rotates the secret and invalidates tokens.
        return user if user and hmac.compare_digest(user, username()) else None
    except (ValueError, TypeError, KeyError):
        return None


def too_many_attempts(ip: str) -> bool:
    """Small in-memory throttle against brute-force login attempts."""
    now = time.monotonic()
    with _attempts_lock:
        times = [stamp for stamp in _attempts.get(ip, []) if now - stamp < ATTEMPT_WINDOW]
        _attempts[ip] = times
        return len(times) >= MAX_ATTEMPTS


def record_failure(ip: str) -> None:
    with _attempts_lock:
        now = time.monotonic()
        if len(_attempts) > 1000:  # bound the table on a long-running panel
            for key in [key for key, times in _attempts.items()
                        if not times or now - times[-1] > ATTEMPT_WINDOW]:
                _attempts.pop(key, None)
        _attempts.setdefault(ip, []).append(now)


def clear_attempts(ip: str) -> None:
    with _attempts_lock:
        _attempts.pop(ip, None)


def log_disabled_warning() -> None:
    """One-shot notice when the panel is exposed without authentication."""
    if enabled() or needs_setup():
        return
    try:
        from . import settings
        if not settings.is_loopback(settings.bind_host()):
            logger.warning(
                "Control panel is bound to a non-loopback address without authentication"
            )
    except Exception:
        pass
