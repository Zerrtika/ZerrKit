"""Named remote Docker hosts for ZerrKit.

A node is a *display name* chosen by the user plus a stable key, the URL of a
ZerrKit worker running on that host, and a shared secret. Nodes are Docker
hosts, not additional panels: the worker deploys and manages containers there
while host services, PIDs and port status stay with the panel.

The panel never builds a URL or command from browser input: request data
selects a registered node key, and the address/token come from this trusted
registry. Only fixed Docker actions are sent to a node.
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
PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,127}$")
CONTAINER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@:+\-]{0,199}$")
PORT_RE = re.compile(r"^\d{1,5}:\d{1,5}(?:/(?:tcp|udp))?$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
VOLUME_RE = re.compile(r"^(/[^\s:]+):(/[^\s:]+)(?::(?:ro|rw))?$")
RESTART_POLICIES = {"", "no", "on-failure", "always", "unless-stopped"}
CONTAINER_ACTIONS = {"deploy", "remove", "restart", "stop", "start", "status", "logs"}
COMPOSE_ACTIONS = {"up", "down", "restart", "stop", "start", "status", "logs"}
MAX_NODES = 50
MAX_FILE_BYTES = 200_000
MAX_PAYLOAD_BYTES = 4_000_000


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
        return None, "Invalid worker URL."
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None, "Worker URL must start with http:// or https:// and include a host."
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None, "Worker URL must not contain credentials, a query or a fragment."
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
    """Call a fixed endpoint on a registered Docker host's worker.

    ``path`` is a fixed allowlisted string from plugin/core code; it is never
    taken from a browser request. The node's URL and secret come from the
    trusted registry, not from request data.
    """
    import urllib.error
    import urllib.request

    node = find_node(node_key)
    if node is None:
        return {"ok": False, "message": f"Unknown or disabled node '{node_key}'."}
    if path not in {"/api/node/ping", "/api/node/docker"}:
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
        return {"ok": False, "message": f"Worker returned HTTP {exc.code}."}
    except Exception as exc:
        return {"ok": False, "message": f"Worker unreachable: {exc}"[:300]}
    try:
        result = json.loads(raw)
    except (TypeError, ValueError):
        return {"ok": False, "message": "Worker returned invalid JSON."}
    return result if isinstance(result, dict) else {"ok": False, "message": "Invalid worker response."}


def container_action(
    node_key: str,
    action: str,
    name: str,
    *,
    image: str = "",
    ports: list[str] | None = None,
    env_vars: dict[str, str] | None = None,
    volumes: list[str] | None = None,
    network: str = "",
    restart: str = "unless-stopped",
    lines: int = 100,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Deploy or manage ONE container on a remote Docker host (the default)."""
    action = str(action or "").strip().lower()
    name = str(name or "").strip().lower()
    if action not in CONTAINER_ACTIONS:
        return {"ok": False, "message": "Unsupported container action."}
    if not CONTAINER_RE.fullmatch(name):
        return {"ok": False, "message": "Container name must be 1-64 lowercase letters, digits, dash or underscore."}
    clean_ports: list[str] = []
    for mapping in ports or []:
        item = str(mapping).strip()
        match = PORT_RE.fullmatch(item)
        if not match or not 1 <= int(item.split(":")[0]) <= 65535:
            return {"ok": False, "message": f"Invalid port mapping: {item}"}
        clean_ports.append(item)
    clean_env: dict[str, str] = {}
    for key, value in (env_vars or {}).items():
        key = str(key)
        text = str(value)
        if not ENV_KEY_RE.fullmatch(key) or "\n" in text or "\r" in text:
            return {"ok": False, "message": f"Invalid environment variable: {key}"}
        clean_env[key] = text
    clean_volumes: list[str] = []
    for volume in volumes or []:
        item = str(volume).strip()
        if not VOLUME_RE.fullmatch(item) or ".." in item:
            return {"ok": False, "message": f"Invalid volume mapping: {item}"}
        clean_volumes.append(item)
    policy = str(restart or "unless-stopped").strip().lower()
    if policy not in RESTART_POLICIES:
        return {"ok": False, "message": "Invalid restart policy."}
    net = str(network or "").strip().lower()
    if net and not PROJECT_RE.fullmatch(net):
        return {"ok": False, "message": "Invalid network name."}
    payload: dict[str, Any] = {
        "mode": "container", "action": action, "name": name,
        "ports": clean_ports, "env_vars": clean_env, "volumes": clean_volumes,
        "network": net, "restart": policy or "unless-stopped",
        "lines": max(1, min(int(lines), 500)),
    }
    if action == "deploy":
        image = str(image or "").strip()
        if not IMAGE_RE.fullmatch(image):
            return {"ok": False, "message": "Enter a valid container image."}
        payload["image"] = image
    return call_node(node_key, "/api/node/docker", payload, timeout=timeout)


def compose_action(
    node_key: str,
    action: str,
    project: str,
    *,
    compose: str = "",
    env: str = "",
    files: dict[str, str] | None = None,
    lines: int = 100,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Advanced mode: run a fixed Compose action on a remote Docker host."""
    action = str(action or "").strip().lower()
    project = str(project or "").strip().lower()
    if action not in COMPOSE_ACTIONS:
        return {"ok": False, "message": "Unsupported Compose action."}
    if not PROJECT_RE.fullmatch(project):
        return {"ok": False, "message": "Project name must be 1-64 lowercase letters, digits, dash or underscore."}
    clean_files: dict[str, str] = {}
    for name, content in (files or {}).items():
        relative = str(name or "").strip().replace("\\", "/").lstrip("/")
        if not FILE_RE.fullmatch(relative) or ".." in relative.split("/"):
            return {"ok": False, "message": f"Invalid project file name: {name}"}
        clean_files[relative] = str(content)
    payload: dict[str, Any] = {
        "mode": "compose", "action": action, "project": project,
        "files": clean_files, "lines": max(1, min(int(lines), 500)),
    }
    for key, value in (("compose", compose), ("env", env)):
        text = str(value or "")
        if len(text.encode("utf-8")) > MAX_FILE_BYTES:
            return {"ok": False, "message": f"{key} file is too large (200 KB limit)."}
        if text:
            payload[key] = text
    if sum(len(str(value).encode("utf-8")) for value in payload.values()) > MAX_PAYLOAD_BYTES:
        return {"ok": False, "message": "Deployment payload is too large."}
    return call_node(node_key, "/api/node/docker", payload, timeout=timeout)


def docker_action(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Backwards-compatible alias for the advanced Compose mode."""
    return compose_action(*args, **kwargs)


def ping(node_key: str) -> dict[str, Any]:
    return call_node(node_key, "/api/node/ping", {"at": time.time()}, timeout=8)
