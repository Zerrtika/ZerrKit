"""AI Manager: provider definitions, saved API keys and the model catalogue.

Standard library only. Provider credentials live in the local SQLite DB
(``db.ai_keys``); this module masks them for display and never includes them in
an API response or a log line. Models come from each provider's
OpenAI-compatible ``GET /models`` endpoint and are cached in memory for a few
minutes so page loads and refreshes stay cheap.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

try:
    from . import db
except ImportError:  # when control_panel/ is on sys.path
    import db

OPENROUTER = "openrouter"
OPENAI_COMPATIBLE = "openai_compatible"

PROVIDERS: dict[str, dict[str, Any]] = {
    OPENROUTER: {
        "key": OPENROUTER,
        "label": "OpenRouter",
        "default_base_url": "https://openrouter.ai/api/v1",
        "fixed_base_url": True,
        "pricing": True,
        "hint": (
            "The public OpenRouter catalogue includes input, output and cache-read "
            "prices, shown in USD per million tokens."
        ),
    },
    OPENAI_COMPATIBLE: {
        "key": OPENAI_COMPATIBLE,
        "label": "OpenAI-compatible",
        "default_base_url": "https://api.openai.com/v1",
        "fixed_base_url": False,
        "pricing": False,
        "hint": (
            "Any service exposing GET /models (OpenAI, a proxy or a local server). "
            "That API publishes no prices, so price columns show a dash."
        ),
    },
}

SORT_FIELDS = ("name", "input", "output", "cache")
CACHE_SECONDS = 300
REQUEST_TIMEOUT = 10
MAX_MODELS = 2000
MAX_KEY_LENGTH = 4096

_cache: dict[str, dict[str, Any]] = {}
_cache_lock = threading.RLock()


# --- providers and saved keys --------------------------------------------------

def providers() -> list[dict[str, Any]]:
    """Provider metadata, in display order."""
    return [dict(item) for item in PROVIDERS.values()]


def get_provider(key: str) -> dict[str, Any] | None:
    """Resolve a provider key from HTTP input, or ``None`` if unknown."""
    info = PROVIDERS.get(str(key or "").strip())
    return dict(info) if info else None


def selected_provider(query: dict[str, list[str]]) -> dict[str, Any]:
    """Provider named in a query string, defaulting to OpenRouter."""
    raw = query.get("provider", [OPENROUTER])[0]
    return get_provider(raw) or PROVIDERS[OPENROUTER].copy()


def mask_key(value: str) -> str:
    """Show only the last four characters of a saved key."""
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 4:
        return "\u2022" * len(text)
    return "\u2022" * min(len(text) - 4, 12) + text[-4:]


def validate_base_url(value: str) -> str:
    """Accept only an http(s) base URL with no credentials or query string."""
    text = str(value or "").strip().rstrip("/")
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Base URL must start with http:// or https://.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Base URL cannot contain credentials, a query or a fragment.")
    return text


def config(provider_key: str) -> dict[str, Any]:
    """Safe view of a provider's saved settings (never the full key)."""
    info = get_provider(provider_key)
    if info is None:
        raise ValueError("Unknown AI provider.")
    row = db.get_ai_key(provider_key) or {}
    api_key = str(row.get("api_key") or "")
    base_url = (
        str(info["default_base_url"])
        if info["fixed_base_url"]
        else str(row.get("base_url") or info["default_base_url"])
    )
    return {
        "provider": provider_key,
        "label": str(info["label"]),
        "hint": str(info["hint"]),
        "fixed_base_url": bool(info["fixed_base_url"]),
        "pricing": bool(info["pricing"]),
        "has_key": bool(api_key),
        "masked_key": mask_key(api_key),
        "base_url": base_url,
        "updated_at": str(row.get("updated_at") or ""),
    }


def _invalidate(provider_key: str) -> None:
    with _cache_lock:
        _cache.pop(provider_key, None)


def save_key(provider_key: str, api_key: str, base_url: str) -> dict[str, Any]:
    """Store a key/base URL. An empty ``api_key`` keeps the existing key."""
    info = get_provider(provider_key)
    if info is None:
        raise ValueError("Unknown AI provider.")
    previous = db.get_ai_key(provider_key) or {}
    new_key = str(api_key or "").strip()
    if len(new_key) > MAX_KEY_LENGTH or "\n" in new_key or "\r" in new_key:
        raise ValueError("That API key is too long or contains a line break.")
    if not new_key:
        new_key = str(previous.get("api_key") or "")
    if info["fixed_base_url"]:
        resolved_base = str(info["default_base_url"])
    else:
        resolved_base = validate_base_url(
            base_url or previous.get("base_url") or info["default_base_url"]
        )
    db.set_ai_key(
        provider_key,
        new_key,
        resolved_base,
        datetime.now().isoformat(timespec="seconds"),
    )
    _invalidate(provider_key)
    return config(provider_key)


def clear_key(provider_key: str) -> dict[str, Any]:
    """Remove the key but keep the provider's saved base URL."""
    info = get_provider(provider_key)
    if info is None:
        raise ValueError("Unknown AI provider.")
    previous = db.get_ai_key(provider_key) or {}
    db.set_ai_key(
        provider_key,
        "",
        str(previous.get("base_url") or info["default_base_url"]),
        datetime.now().isoformat(timespec="seconds"),
    )
    _invalidate(provider_key)
    return config(provider_key)


# --- model catalogue -----------------------------------------------------------

def _price(raw: Any) -> tuple[float | None, bool]:
    """Convert a per-token price string to USD per million tokens.

    OpenRouter uses ``-1`` as a sentinel for dynamic routers; mark those
    separately instead of sorting them as if they were free.
    """
    if raw is None:
        return None, False
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None, False
    if value < 0:
        return None, True
    return round(value * 1_000_000, 6), False


def _result(
    *, ok: bool, error: str = "", models: list[dict[str, Any]] | None = None,
    provider: str = "", label: str = "", base_url: str = "", pricing: bool = False,
    cached: bool = False, fetched_at: str = "",
) -> dict[str, Any]:
    return {
        "ok": ok,
        "error": error,
        "models": models or [],
        "provider": provider,
        "label": label,
        "base_url": base_url,
        "pricing": pricing,
        "cached": cached,
        "fetched_at": fetched_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _fetch(info: dict[str, Any], base_url: str, api_key: str) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/models"
    headers = {"Accept": "application/json", "User-Agent": "ZerrtikaHostControlPanel/1.0"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            raw = response.read(8_000_000)
    except HTTPError as exc:
        return _result(
            ok=False,
            error=f"Provider returned HTTP {exc.code}.",
            provider=str(info["key"]),
            label=str(info["label"]),
            base_url=base_url,
            pricing=bool(info["pricing"]),
        )
    except (URLError, TimeoutError, OSError) as exc:
        # Do not echo exception text: it can contain the full URL (with any
        # credentials) or other input we do not want in the UI.
        return _result(
            ok=False,
            error=f"Could not reach the provider ({type(exc).__name__}).",
            provider=str(info["key"]),
            label=str(info["label"]),
            base_url=base_url,
            pricing=bool(info["pricing"]),
        )
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return _result(
            ok=False,
            error="The provider did not return valid JSON.",
            provider=str(info["key"]),
            label=str(info["label"]),
            base_url=base_url,
            pricing=bool(info["pricing"]),
        )
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return _result(
            ok=False,
            error="The provider response contained no model list.",
            provider=str(info["key"]),
            label=str(info["label"]),
            base_url=base_url,
            pricing=bool(info["pricing"]),
        )

    models: list[dict[str, Any]] = []
    for item in items[:MAX_MODELS]:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        name = str(item.get("name") or model_id).strip() or model_id
        input_price = output_price = cache_price = None
        dynamic = False
        if info["pricing"]:
            pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
            input_price, in_dynamic = _price(pricing.get("prompt"))
            output_price, out_dynamic = _price(pricing.get("completion"))
            cache_price, cache_dynamic = _price(
                pricing.get(
                    "input_cache_read",
                    pricing.get("input_cache_write"),
                )
            )
            dynamic = in_dynamic or out_dynamic or cache_dynamic
        models.append(
            {
                "id": model_id,
                "name": name,
                "input": input_price,
                "output": output_price,
                "cache": cache_price,
                "dynamic": dynamic,
            }
        )
    return _result(
        ok=True,
        models=models,
        provider=str(info["key"]),
        label=str(info["label"]),
        base_url=base_url,
        pricing=bool(info["pricing"]),
    )


def fetch_models(provider_key: str, *, force: bool = False) -> dict[str, Any]:
    """Fetch (or return cached) models for a provider. Never raises."""
    info = get_provider(provider_key)
    if info is None:
        return _result(ok=False, error="Unknown AI provider.")
    row = db.get_ai_key(provider_key) or {}
    api_key = str(row.get("api_key") or "")
    base_url = (
        str(info["default_base_url"])
        if info["fixed_base_url"]
        else str(row.get("base_url") or info["default_base_url"])
    )
    identity = hashlib.sha256(
        f"{provider_key}|{base_url}|{api_key}".encode("utf-8")
    ).hexdigest()
    with _cache_lock:
        cached = _cache.get(provider_key)
        if (
            cached
            and not force
            and cached["identity"] == identity
            and time.time() - cached["at"] < CACHE_SECONDS
        ):
            return {**cached["payload"], "cached": True}
    result = _fetch(info, base_url, api_key)
    if result["ok"]:
        with _cache_lock:
            _cache[provider_key] = {
                "identity": identity,
                "at": time.time(),
                "payload": result,
            }
    return result


def sort_options(query: dict[str, list[str]]) -> tuple[str, bool]:
    """Return a valid sort field and whether the order is descending."""
    raw = str(query.get("sort", ["name"])[0])
    sort = raw if raw in SORT_FIELDS else "name"
    direction = str(query.get("dir", ["asc"])[0]).strip().lower()
    return sort, direction == "desc"


def sort_models(
    models: list[dict[str, Any]], sort: str = "name", descending: bool = False
) -> list[dict[str, Any]]:
    """Sort models; rows with no price always stay at the bottom."""
    if sort not in SORT_FIELDS:
        sort = "name"
    if sort == "name":
        return sorted(
            models,
            key=lambda model: (
                str(model.get("name") or "").casefold(),
                str(model.get("id") or "").casefold(),
            ),
            reverse=descending,
        )
    priced = [model for model in models if model.get(sort) is not None]
    unpriced = [model for model in models if model.get(sort) is None]
    priced.sort(
        key=lambda model: (
            float(model[sort]),
            str(model.get("name") or "").casefold(),
            str(model.get("id") or "").casefold(),
        ),
        reverse=descending,
    )
    unpriced.sort(
        key=lambda model: (
            str(model.get("name") or "").casefold(),
            str(model.get("id") or "").casefold(),
        )
    )
    return priced + unpriced


def format_price(value: float | None, dynamic: bool = False) -> str:
    """Display a USD-per-million-tokens price, or a placeholder."""
    if dynamic:
        return "Dynamic"
    if value is None:
        return "\u2014"
    number = float(value)
    if number == 0:
        return "$0"
    text = f"{number:,.2f}"
    if float(text.replace(",", "")) == 0:  # tiny but non-zero
        text = f"{number:.4f}".rstrip("0")
    return "$" + text
