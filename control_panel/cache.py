"""Optional shared cache for expensive, JSON-safe results.

The default backend is an in-process TTL cache, so the app behaves exactly the
same when Redis/Valkey is not configured or not installed. Enabling it in
Settings (or with ``ZKIT_CACHE_URL``) stores the same values in Redis/Valkey so
multiple app processes can share them. A connection failure silently degrades
to the in-memory backend; it never breaks a page.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse, urlunparse

try:
    from . import db
except ImportError:  # when control_panel/ is on sys.path
    import db

try:
    from loguru import logger
except ImportError:  # pragma: no cover - loguru is a runtime dependency
    import logging
    logger = logging.getLogger(__name__)  # type: ignore[assignment]

ENABLED_KEY = "cache_enabled"
URL_KEY = "cache_url"
TTL_KEY = "cache_ttl"
SESSION_KEY = "cache_backend_seen"  # informational only

DEFAULT_URL = "redis://127.0.0.1:6379/0"
DEFAULT_TTL = 300
MIN_TTL, MAX_TTL = 10, 86400
# Credentials are accepted but masked in the UI and in every log line.


class _MemoryBackend:
    """Thread-safe in-process TTL cache; always available."""

    def __init__(self) -> None:
        self._data: dict[str, tuple[float, str]] = {}
        self._lock = threading.RLock()

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires, raw = entry
            if expires <= time.time():
                self._data.pop(key, None)
                return None
        return json.loads(raw)

    def set(self, key: str, value: Any, ttl: int) -> None:
        raw = json.dumps(value)
        with self._lock:
            self._data[key] = (time.time() + max(1, ttl), raw)

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)


class _RedisBackend:
    """Minimal adapter over redis-py; also speaks to Valkey servers."""

    def __init__(self, url: str) -> None:
        try:
            redis = __import__("redis")
        except ImportError as exc:
            raise RuntimeError("Redis support needs redis-py: pip install redis") from exc
        # RESP2 keeps this simple adapter compatible with older Redis/Valkey
        # builds and avoids redis-py 8's RESP3 handshake metadata requirement.
        self.client = redis.Redis.from_url(
            url, decode_responses=True, protocol=2, socket_timeout=2,
            socket_connect_timeout=2, health_check_interval=30,
        )
        self.client.ping()

    def get(self, key: str) -> Any | None:
        raw = self.client.get(key)
        return json.loads(raw) if raw is not None else None

    def set(self, key: str, value: Any, ttl: int) -> None:
        self.client.set(key, json.dumps(value), ex=max(1, ttl))

    def delete(self, key: str) -> None:
        self.client.delete(key)

    # Redis Streams are used by the scheduler's optional out-of-process job
    # transport. Same connection, same approved redis-py dependency.
    def stream_setup(self, stream: str, group: str) -> None:
        try:
            self.client.xgroup_create(stream, group, id="0", mkstream=True)
        except Exception as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def stream_add(self, stream: str, job_id: int, fields: dict[str, str] | None = None) -> None:
        payload = fields or {"job_id": str(int(job_id))}
        payload.setdefault("job_id", str(int(job_id)))
        self.client.xadd(stream, payload)

    def stream_read(
        self, stream: str, group: str, consumer: str, count: int = 10, block_ms: int = 1000
    ) -> list[tuple[str, dict[str, str]]]:
        reply = self.client.xreadgroup(
            group, consumer, {stream: ">"}, count=count, block=block_ms
        )
        result: list[tuple[str, dict[str, str]]] = []
        for _name, messages in reply or []:
            for message_id, fields in messages:
                result.append((str(message_id), dict(fields)))
        return result

    def stream_ack(self, stream: str, group: str, message_id: str) -> None:
        self.client.xack(stream, group, message_id)


JOB_STREAM = "zerrkit:jobs"
JOB_GROUP = "zerrkit-workers"

_backend: Any = _MemoryBackend()
_backend_name = "memory"
_degraded = False
_config_lock = threading.RLock()


def _normalize_url(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        raise ValueError("Enter a Redis/Valkey URL, e.g. redis://127.0.0.1:6379/0.")
    parsed = urlparse(text)
    scheme = parsed.scheme.lower()
    aliases = {
        "valkey": "redis", "valkeys": "rediss",
        "rediss": "rediss", "redis": "redis",
    }
    if scheme not in aliases or not parsed.hostname:
        raise ValueError("Use a redis://, rediss://, valkey:// or valkeys:// URL.")
    return urlunparse(parsed._replace(scheme=aliases[scheme]))


def mask_url(url: str) -> str:
    """Hide any credentials if a URL was supplied programmatically."""
    try:
        parsed = urlparse(str(url or ""))
        if parsed.password:
            netloc = parsed.hostname or ""
            if parsed.username:
                netloc = f"{parsed.username}:***@{netloc}"
            if parsed.port:
                netloc += f":{parsed.port}"
            return urlunparse(parsed._replace(netloc=netloc))
    except ValueError:
        pass
    return str(url or "")


def settings() -> dict[str, Any]:
    """Current cache settings with safe defaults (DB may not be initialized yet)."""
    def read(key: str, default: str) -> str:
        try:
            return str(db.get_setting(key, default) or default)
        except Exception:
            return default

    env_enabled = os.environ.get("ZKIT_CACHE_ENABLED", "").strip().lower()
    enabled = (
        env_enabled in {"1", "true", "yes", "on"}
        if env_enabled else read(ENABLED_KEY, "0").lower() in {"1", "true", "yes", "on"}
    )
    url = os.environ.get("ZKIT_CACHE_URL", "").strip() or read(URL_KEY, DEFAULT_URL)
    try:
        ttl = int(os.environ.get("ZKIT_CACHE_TTL", "").strip() or read(TTL_KEY, str(DEFAULT_TTL)))
    except ValueError:
        ttl = DEFAULT_TTL
    return {
        "enabled": enabled,
        "url": url,
        "ttl": max(MIN_TTL, min(ttl, MAX_TTL)),
    }


def configure(*, force: bool = False) -> dict[str, Any]:
    """Apply saved settings. Safe to call repeatedly; returns :func:`status`."""
    global _backend, _backend_name, _degraded
    with _config_lock:
        config = settings()
        if not config["enabled"]:
            _backend, _backend_name, _degraded = _MemoryBackend(), "memory", False
            return status()
        try:
            url = _normalize_url(config["url"])
        except ValueError as exc:
            logger.warning("Invalid cache URL: {}", exc)
            _backend, _backend_name, _degraded = _MemoryBackend(), "memory (invalid URL)", True
            return status()
        try:
            candidate = _RedisBackend(url)
            if force or _backend_name.startswith("memory"):
                _backend = candidate
            _backend_name = "valkey" if "valkey" in config["url"].lower() else "redis"
            _degraded = False
            logger.info("Cache backend: {} at {}", _backend_name, mask_url(url))
        except Exception as exc:
            _backend, _degraded = _MemoryBackend(), True
            _backend_name = "memory (Redis/Valkey unavailable)"
            logger.warning(
                "Redis/Valkey cache unavailable ({}); using in-memory cache", exc
            )
    return status()


def save_settings(enabled: bool, url: str, ttl: int) -> dict[str, Any]:
    """Validate, persist and apply cache settings from the Settings page."""
    _normalize_url(url or DEFAULT_URL)  # validate, but keep the user's scheme
    ttl = max(MIN_TTL, min(int(ttl), MAX_TTL))
    db.set_setting(ENABLED_KEY, "1" if enabled else "0")
    db.set_setting(URL_KEY, str(url or "").strip() or DEFAULT_URL)
    db.set_setting(TTL_KEY, str(ttl))
    return configure(force=True)


def status() -> dict[str, Any]:
    config = settings()
    return {
        "enabled": config["enabled"],
        "backend": _backend_name,
        "url": mask_url(config["url"]),
        "ttl": config["ttl"],
        "reachable": not _degraded,
    }


def _degrade() -> None:
    global _backend, _backend_name, _degraded
    with _config_lock:
        if _degraded:
            return
        _degraded = True
        _backend = _MemoryBackend()
        _backend_name = "memory (Redis/Valkey unavailable)"
        logger.warning("Redis/Valkey cache failed; switching to in-memory cache")


def get(key: str) -> Any | None:
    try:
        return _backend.get(key)
    except Exception:
        _degrade()
        return None


def set(key: str, value: Any, ttl: int | None = None) -> None:
    seconds = ttl if ttl is not None else settings()["ttl"]
    try:
        _backend.set(key, value, max(1, seconds))
    except Exception:
        _degrade()
        try:
            _backend.set(key, value, max(1, seconds))
        except Exception:
            pass


def delete(key: str) -> None:
    try:
        _backend.delete(key)
    except Exception:
        _degrade()


def stream_available() -> bool:
    """True only when a live Redis/Valkey backend backs the cache."""
    return hasattr(_backend, "stream_add") and not _degraded


def stream_setup(stream: str = JOB_STREAM, group: str = JOB_GROUP) -> bool:
    if not stream_available():
        return False
    try:
        _backend.stream_setup(stream, group)
        return True
    except Exception as exc:
        logger.warning("Redis Streams setup failed: {}", exc)
        _degrade()
        return False


def stream_add(
    job_id: int, stream: str = JOB_STREAM, fields: dict[str, str] | None = None
) -> bool:
    if not stream_available():
        return False
    try:
        _backend.stream_add(stream, job_id, fields)
        return True
    except Exception as exc:
        logger.warning("Redis Streams publish failed: {}", exc)
        _degrade()
        return False


def stream_read(
    consumer: str, count: int = 10, block_ms: int = 1000,
    stream: str = JOB_STREAM, group: str = JOB_GROUP,
) -> list[tuple[str, dict[str, str]]]:
    if not stream_available():
        return []
    try:
        return _backend.stream_read(stream, group, consumer, count, block_ms)
    except Exception as exc:
        logger.warning("Redis Streams read failed: {}", exc)
        _degrade()
        return []


def stream_ack(message_id: str, stream: str = JOB_STREAM, group: str = JOB_GROUP) -> None:
    if not stream_available():
        return
    try:
        _backend.stream_ack(stream, group, message_id)
    except Exception as exc:
        logger.warning("Redis Streams ack failed: {}", exc)
        _degrade()


def get_or_set(
    key: str, ttl: int, producer: Callable[[], Any], *, force: bool = False
) -> Any:
    """Return cached value or compute, cache and return it."""
    if not force:
        cached = get(key)
        if cached is not None:
            return cached
    value = producer()
    if value is not None:
        set(key, value, ttl)
    return value
