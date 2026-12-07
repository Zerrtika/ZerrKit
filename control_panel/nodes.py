"""Named ZerrKit nodes for multi-node deployments.

A node is a *display name* chosen by the user plus a stable key, a fixed panel
URL and a shared secret. The panel never builds a URL or command from browser
input: request data selects a registered node key, and the address/token come
from this trusted registry.
"""

from __future__ import annotations

import hmac
import json
import re
import time
from typing import Any
from urllib.parse import urlparse, urlunparse

try:
    from . import db
except ImportError:  # when control_panel/ is on sys.path
    import db

NODES_KEY = "node_registry"
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,63}$")
MAX_NODES = 50


def _decode(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return value
    if not isinstance(value, str) or not value.strip():
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def all_nodes() -> list[dict[str, Any]]:
    try:
        raw = _decode(db.get_setting(NODES_KEY, "[]"))
    except Exception:
        return []
    result: list[dict[str, Any]] = []
    for item in raw[:MAX_NODES]:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        name = str(item.get("name") or "")
        url = str(item.get("url") or "")
        if not KEY_RE.fullmatch(key) or not NAME_RE.fullmatch(name):
            continue
        if not url.startswith(("http://", "https://")):
            continue
        result.append({
            "key": key,
            "name": name,
            "url": url.rstrip("/"),
            "token": str(item.get("token") or ""),
            "enabled": bool(item.get("enabled", True)),
        })
    return result


def find_node(key: str) -> dict[str, Any] | None:
    target = str(key or "")
    for node in all_nodes():
        if node["key"] == target and node["enabled"]:
            return node
    return None


def authenticate_request(key: str, token: str) -> dict[str, Any] | None:
    """Return the node when a fixed key/token pair matches, else None."""
    if not key or not token:
        return None
    node = find_node(key)
    if node is None or not node["token"]:
        return None
    if not hmac.compare_digest(str(node["token"]), str(token)):
        return None
    return {k: v for k, v in node.items() if k != "token"}


def public_nodes() -> list[dict[str, Any]]:
    """Nodes for UI dropdowns — secrets are never included."""
    return [{k: v for k, v in node.items() if k != "token"} for node in all_nodes()]


def validate_node(item: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    key = str(item.get("key") or "").strip().lower()
    name = str(item.get("name") or "").strip()
    url = str(item.get("url") or "").strip()
    token = str(item.get("token") or "").strip()
    if not KEY_RE.fullmatch(key):
        return None, "Node key must be 2-32 lowercase letters, digits or underscores."
    if not NAME_RE.fullmatch(name):
        return None, "Display name must be 1-64 plain characters."
    try:
        parsed = urlparse(url)
    except ValueError:
        return None, "Invalid node URL."
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None, "Node URL must start with http:// or https:// and include a host."
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None, "Node URL must not contain credentials, a query or a fragment."
    if len(token) < 16 or len(token) > 256:
        return None, "Shared secret must be 16-256 characters."
    return {
        "key": key, "name": name,
        "url": urlunparse(parsed._replace(path=parsed.path.rstrip("/"), params="")),
        "token": token, "enabled": bool(item.get("enabled", True)),
    }, ""


def save_nodes(entries: list[dict[str, Any]]) -> None:
    db.set_setting(NODES_KEY, json.dumps(entries, ensure_ascii=False, sort_keys=True))


def upsert(item: dict[str, Any]) -> dict[str, Any]:
    node, error = validate_node(item)
    if error or node is None:
        raise ValueError(error)
    entries = [n for n in all_nodes() if n["key"] != node["key"]]
    entries.append(node)
    entries.sort(key=lambda n: n["name"].lower())
    save_nodes(entries)
    return {k: v for k, v in node.items() if k != "token"}


def delete(key: str) -> bool:
    entries = all_nodes()
    kept = [n for n in entries if n["key"] != key]
    if len(kept) == len(entries):
        return False
    save_nodes(kept)
    return True


def call_node(
    node_key: str, path: str, payload: dict[str, Any], *, timeout: float = 20.0
) -> dict[str, Any]:
    """Call a fixed path on a registered node with its shared secret.

    ``path`` is a fixed allowlisted string from plugin/core code; it is never
    taken from a browser request.
    """
    import urllib.error
    import urllib.request

    node = find_node(node_key)
    if node is None:
        return {"ok": False, "message": f"Unknown or disabled node '{node_key}'."}
    if path not in {"/api/node/proxy/deploy", "/api/node/ping"}:
        return {"ok": False, "message": "Unsupported node action."}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        node["url"] + path, data=body, method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-ZKIT-NODE-KEY": node["key"],
            "X-ZKIT-NODE-TOKEN": node["token"],
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(200000)
    except urllib.error.HTTPError as exc:
        return {"ok": False, "message": f"Node returned HTTP {exc.code}."}
    except Exception as exc:
        return {"ok": False, "message": f"Node unreachable: {exc}"[:300]}
    try:
        result = json.loads(raw)
    except (TypeError, ValueError):
        return {"ok": False, "message": "Node returned invalid JSON."}
    return result if isinstance(result, dict) else {"ok": False, "message": "Invalid node response."}


def ping(node_key: str) -> dict[str, Any]:
    return call_node(node_key, "/api/node/ping", {"at": time.time()}, timeout=8)
