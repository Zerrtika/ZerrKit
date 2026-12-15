"""Plugin registry: manifest validation, zip installation and configuration.

A plugin is a directory under ``plugins/<key>/`` containing a ``plugin.json``
manifest. Each declared platform maps to a launcher, which is either a safe
relative path to a script/binary in the plugin folder or a plain command line
(``python3 main.py``). The control panel tokenizes that validated string and
starts it with ``shell=False``; no HTTP input ever reaches ``subprocess``.

Manifests may also declare host requirements (executables on PATH or in a
standard install directory). They are reported as satisfied/unsatisfied on the
plugins page and checked again before a service is started.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import stat
import sys
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from loguru import logger

try:
    from . import db, host
    from .paths import app_root
except ImportError:  # when control_panel/ is on sys.path (python control_panel/app.py)
    import db
    import host
    from paths import app_root

ROOT = app_root()

# Plugins are installed into ``plugins/`` at the app root: next to the control
# panel in a source checkout, next to the executable in a frozen build and
# ``/app/plugins`` in the container. The folder is created on demand so a fresh
# checkout, a packaged build and a Docker volume all work unmodified. Standalone
# installs and mounted volumes use the same layout, and ``ZBCP_PLUGINS_ROOT``
# overrides the parent for custom layouts.
_override = os.environ.get("ZBCP_PLUGINS_ROOT", "").strip()
PLUGIN_ROOT = Path(_override).resolve() if _override else ROOT
PLUGINS_DIR = PLUGIN_ROOT / "plugins"
try:
    PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
except OSError as exc:  # read-only install root: stay importable, warn loudly
    logger.warning("Cannot create plugin directory {}: {}", PLUGINS_DIR, exc)


def plugin_directory(rel_dir: str) -> Path:
    """Resolve a DB ``rel_dir`` under the plugin root, safely."""
    path = (PLUGIN_ROOT / rel_dir).resolve()
    if not path.is_relative_to(PLUGIN_ROOT.resolve()):
        raise PluginError(f"Plugin path escapes the plugin repository: {rel_dir!r}")
    return path

MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 60 * 1024 * 1024
MAX_ENTRIES = 300
MAX_CONFIG_BYTES = 8000
MAX_PAGES = 20  # combined plugins may contribute more than one tool's pages

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
REL_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*$")
HOST_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]+$")
COMMAND_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
SHELL_META_RE = re.compile(r"[;|<>$\r\n]")
PAGE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
PAGE_PATH_RE = re.compile(r"^/[A-Za-z0-9_/-]{1,100}$")
HANDLER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
LIVE_SECTION_RE = re.compile(r"^[a-z][a-z0-9_]*(,[a-z][a-z0-9_]*)*$")

PLUGIN_TYPES = ("service", "widget")
PATH_SUFFIXES = (".bat", ".cmd", ".sh", ".py", ".exe", ".bin")

MANIFEST_KEYS = (
    "key", "name", "description", "version", "author", "platforms",
    "requirements", "type", "host", "port", "start_timeout", "enabled",
    "config", "show_json_config", "pages", "hooks", "dependencies", "home_widget_only",
)


class PluginError(Exception):
    """A user-facing problem with a plugin or archive."""


# --- migrations and queries -----------------------------------------------------

def _migrate_plugin_dirs() -> None:
    """Move plugin folders from the old ``services/`` tree into ``plugins/``."""
    PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
    keys = {row["key"] for row in db.list_plugins()} | {"simplereverseproxy"}
    for key in keys:
        source = ROOT / "services" / key
        target = PLUGINS_DIR / key
        if not source.is_dir():
            continue
        if target.exists():
            logger.warning(
                "Both {} and {} exist; keeping the existing plugin folder",
                source, target,
            )
            continue
        try:
            shutil.move(str(source), str(target))
        except OSError as exc:
            logger.warning("Could not move plugin folder {}: {}", source, exc)
            continue
        logger.info("Moved plugin folder {} -> {}", source, target)
    for row in db.list_plugins():
        rel = str(row.get("rel_dir") or "")
        if rel == f"services/{row['key']}":
            db.update_plugin(row["key"], {"rel_dir": f"plugins/{row['key']}"})


def _migrate_router_key() -> None:
    """Rename JanRouter / LocalhostRouter rows to SimpleReverseProxy.

    Older installs keep their saved addresses: the top-level ``host`` / ``port``
    values are copied into ``config.source_host`` / ``config.source_port``.
    """
    new = "simplereverseproxy"
    for old in ("janrouter", "localhostrouter"):
        row = db.get_plugin(old)
        if row is None:
            db.delete_setting(old + "_seeded")
            continue
        if db.get_plugin(new) is None:
            config = _decode(row.get("config")) or {}
            config.setdefault("source_host", str(row.get("host") or ""))
            config.setdefault(
                "source_port",
                str(row["port"]) if row.get("port") else "",
            )
            config.setdefault("target_host", "")
            config.setdefault("target_port", "")
            db.rename_plugin(old, new)
            db.rename_state(old, new)
            db.update_plugin(new, {
                "rel_dir": f"plugins/{new}",
                "name": "SimpleReverseProxy",
                "config": json.dumps(config, sort_keys=True),
            })
            source = PLUGINS_DIR / old
            target = PLUGINS_DIR / new
            if source.is_dir() and not target.exists():
                try:
                    shutil.move(str(source), str(target))
                except OSError as exc:
                    logger.warning("Could not move plugin folder {}: {}", source, exc)
            logger.info("Renamed plugin {} -> {}", old, new)
        else:
            db.delete_plugin(old)
            db.clear_state(old)
            logger.warning("Removed stale duplicate plugin row '{}'", old)
        db.delete_setting(old + "_seeded")


def _migrate_gaming_toolkit() -> None:
    """Fold the three separate Windows gaming plugins into one plugin row."""
    old_keys = (
        "win11gamingtweaker",
        "win11dnschecker",
        "win11gamingperformancemeter",
    )
    new_key = "win11gamingtoolkit"
    old_rows = [
        row for key in old_keys if (row := db.get_plugin(key)) is not None
    ]
    if not old_rows:
        return
    target = PLUGINS_DIR / new_key
    manifest_path = target / "plugin.json"
    if db.get_plugin(new_key) is None and manifest_path.is_file():
        try:
            manifest = validate_manifest(
                json.loads(manifest_path.read_text(encoding="utf-8"))
            )
        except (OSError, ValueError, PluginError) as exc:
            logger.warning("Cannot migrate gaming plugins: {}", exc)
            return
        db.insert_plugin({
            **manifest,
            "rel_dir": f"plugins/{new_key}",
            "builtin": 0,
            "installed_at": datetime.now().isoformat(timespec="seconds"),
            "enabled": 1 if any(row["enabled"] for row in old_rows) else 0,
        })
        logger.info("Migrated {} gaming plugins to {}", len(old_rows), new_key)
    # Preserve runtime state from the old folders when the combined plugin has
    # none of its own yet (fresh installs start with the module defaults).
    for filename in ("dns_settings.json", "monitor.json"):
        if (target / filename).exists():
            continue
        for key in old_keys:
            source = PLUGINS_DIR / key / filename
            if source.is_file():
                try:
                    shutil.copy2(source, target / filename)
                except OSError as exc:
                    logger.warning("Could not preserve {}: {}", filename, exc)
                break
    for key in old_keys:
        db.delete_plugin(key)
        db.clear_state(key)
        clear_page_module_cache(key)
        shutil.rmtree(PLUGINS_DIR / key, ignore_errors=True)


_SEED_LOCK = threading.Lock()
_SEED_DB: str | None = None


def ensure_seeded() -> None:
    """Initialise the DB and run legacy migrations once per process and DB.

    Plugins are marketplace packages installed under ``plugins/`` at the app
    root. No plugin row is created here; the gaming-toolkit migration only
    consolidates rows from earlier installs. Called from most plugin lookups, so
    the migrations must not repeat on every request thread.
    """
    global _SEED_DB
    identity = db._db_identity()
    with _SEED_LOCK:
        if _SEED_DB == identity:
            return
        db.init_db()
        _migrate_router_key()
        _migrate_plugin_dirs()
        _migrate_gaming_toolkit()
        _SEED_DB = identity


def all_plugins() -> list[dict[str, Any]]:
    ensure_seeded()
    return db.list_plugins()


def get_plugin(key: str) -> dict[str, Any] | None:
    ensure_seeded()
    return db.get_plugin(key)


# --- plugin-contributed pages ---------------------------------------------------

_PAGE_MODULES: dict[str, ModuleType] = {}


def plugin_pages() -> list[dict[str, Any]]:
    """Flatten the pages declared by enabled plugins for routing and nav links."""
    pages: list[dict[str, Any]] = []
    for row in all_plugins():
        if not row.get("enabled"):
            continue
        declared = _decode(row.get("pages"))
        if not isinstance(declared, dict):
            continue
        for name, page in declared.items():
            if not isinstance(page, dict):
                continue
            pages.append({"key": row["key"], "name": name, **page})
    return pages


def live_contributors() -> list[str]:
    """Keys of enabled plugins that declare at least one live page section."""
    keys: list[str] = []
    for page in plugin_pages():
        if page.get("live") and page["key"] not in keys:
            keys.append(page["key"])
    return keys


def nav_alerts() -> list[dict[str, Any]]:
    """Small status badges enabled plugins want shown in the shared navbar.

    A plugin contributes them by exposing ``nav_status(query)`` in pages.py; no
    manifest field (and no reinstall) is needed. Each entry has ``label`` and
    optional ``kind`` / ``title``.
    """
    alerts: list[dict[str, Any]] = []
    keys: list[str] = []
    for page in plugin_pages():
        if page["key"] not in keys:
            keys.append(page["key"])
    for key in keys:
        try:
            module = load_page_module(key)
            handler = getattr(module, "nav_status", None)
            if not callable(handler):
                continue
            for entry in handler({}) or []:
                if isinstance(entry, dict) and entry.get("label"):
                    alerts.append(entry)
        except Exception:
            logger.exception("Navbar status from plugin {} failed", key)
    return alerts


def plugin_hooks(name: str) -> list[dict[str, Any]]:
    """Enabled plugins registered for a named template hook."""
    hooks: list[dict[str, Any]] = []
    for row in all_plugins():
        if not row.get("enabled"):
            continue
        declared = _decode(row.get("hooks"))
        if not isinstance(declared, dict):
            continue
        hook = declared.get(name)
        if isinstance(hook, dict):
            hooks.append({"key": row["key"], "hook": name, **hook})

    # Hooks may declare an explicit order. Ordered fragments come first
    # (ascending), unordered ones keep the plugin-key order after them.
    def sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
        if "order" in item:
            try:
                order = int(item["order"])
            except (TypeError, ValueError):
                order = 99
            return (0, order, str(item["key"]))
        return (1, 0, str(item["key"]))

    hooks.sort(key=sort_key)
    return hooks


def load_page_module(key: str) -> ModuleType:
    """Import a plugin's trusted ``pages.py`` module, caching it per plugin."""
    cached = _PAGE_MODULES.get(key)
    if cached is not None:
        return cached
    row = get_plugin(key)
    if row is None:
        raise PluginError("Plugin is not installed.")
    target = plugin_directory(str(row["rel_dir"])) / "pages.py"
    if not target.is_file():
        raise PluginError(f"Plugin '{key}' has no pages.py module.")
    spec = importlib.util.spec_from_file_location(f"zbc_pages_{key}", target)
    if spec is None or spec.loader is None:
        raise PluginError(f"Could not load pages.py for '{key}'.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _PAGE_MODULES[key] = module
    return module


def page_template_path(key: str, relative: str) -> Path:
    """Resolve a validated page template inside the plugin folder."""
    row = get_plugin(key)
    if row is None:
        raise PluginError("Plugin is not installed.")
    return plugin_directory(str(row["rel_dir"])) / _relative_path(relative, "page template")


def clear_page_module_cache(key: str | None = None) -> None:
    """Forget cached page modules after a plugin is installed or removed."""
    if key is None:
        _PAGE_MODULES.clear()
    else:
        _PAGE_MODULES.pop(key, None)


# --- validation ----------------------------------------------------------------

def _text(value: Any, field: str, *, limit: int = 200, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise PluginError(f"{field} must be a string.")
    value = value.strip()
    if required and not value:
        raise PluginError(f"{field} is required.")
    if len(value) > limit:
        raise PluginError(f"{field} is too long (max {limit} characters).")
    return value


def _relative_path(value: Any, field: str) -> str:
    name = _text(value, field, limit=200, required=True).replace("\\", "/")
    if name.startswith("/") or ".." in name.split("/") or not REL_PATH_RE.match(name):
        raise PluginError(f"{field} must be a safe relative path inside the plugin.")
    return name


def _decode(value: Any) -> Any:
    """Accept either a Python value or the JSON text stored in SQLite."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _requirement_list(value: Any, field: str) -> list[dict[str, str]]:
    """Normalize host requirements to ``[{name, command}, ...]``."""
    value = _decode(value)
    if value is None:
        value = []
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or len(value) > 30:
        raise PluginError(f"{field} must be a list of at most 30 requirements.")
    result: list[dict[str, str]] = []
    for item in value:
        if isinstance(item, str):
            command = _text(item, field, limit=120, required=True)
            name = command
        elif isinstance(item, dict):
            command = _text(item.get("command"), f"{field}.command", limit=120, required=True)
            name = _text(item.get("name"), f"{field}.name", limit=120) or command
        else:
            raise PluginError(f"{field} entries must be a command name or an object.")
        if not COMMAND_RE.match(command) or SHELL_META_RE.search(command):
            raise PluginError(f"{field} command '{command}' must be a plain executable name.")
        result.append({"name": name, "command": command})
    return result


def _dependency_list(value: Any, field: str) -> list[str]:
    """Normalize plugin dependencies to a list of unique manifest keys."""
    value = _decode(value)
    if value is None:
        value = []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or len(value) > 10:
        raise PluginError(f"{field} must be a list of at most 10 plugin keys.")
    result: list[str] = []
    for item in value:
        key = _text(item, field, limit=32, required=True)
        if not KEY_RE.match(key):
            raise PluginError(f"{field} entry '{key}' is not a valid plugin key.")
        if key not in result:
            result.append(key)
    return result


def _platform_map(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Normalize ``platforms`` to ``{os: {launcher, requirements}}``.

    The current format is an object keyed by OS. Old list/string formats and
    the old ``launcher`` / ``launcher_posix`` fields are still accepted so that
    existing archives and DB rows keep working.
    """
    raw = _decode(data.get("platforms", data.get("os")))
    if raw is None and isinstance(data.get("platforms"), str):
        raw = [part.strip().lower() for part in data["platforms"].split(",") if part.strip()]
    legacy_windows = data.get("launcher")
    legacy_posix = data.get("launcher_posix")

    if isinstance(raw, (list, tuple)):
        mapped: dict[str, dict[str, Any]] = {}
        for item in raw:
            if not isinstance(item, str):
                raise PluginError("platforms must contain only OS names.")
            name = item.strip().lower()
            if name not in host.KNOWN:
                raise PluginError(f"Unknown platform '{item}'. Use windows, linux or macos.")
            old = legacy_windows if name == host.WINDOWS else legacy_posix
            mapped[name] = {"launcher": _text(old, "launcher", limit=400)}
        return mapped

    if not isinstance(raw, dict):
        raise PluginError(
            "platforms must be an object, e.g. "
            '{"windows": {"launcher": "run.bat"}}.'
        )
    mapped = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or name.strip().lower() not in host.KNOWN:
            raise PluginError(f"Unknown platform '{name}'. Use windows, linux or macos.")
        key = name.strip().lower()
        if isinstance(entry, str):
            entry = {"launcher": entry}
        if not isinstance(entry, dict):
            raise PluginError(f"platforms.{key} must be an object with a 'launcher'.")
        # Dashboard plugins declare platforms without a launcher; services must
        # still provide one (checked in validate_manifest below).
        launcher = _text(
            entry.get("launcher"), f"platforms.{key}.launcher", limit=400
        )
        clean: dict[str, Any] = {"launcher": launcher}
        if "requirements" in entry:
            clean["requirements"] = _requirement_list(
                entry["requirements"], f"platforms.{key}.requirements"
            )
        mapped[key] = clean
    return mapped


def _page_map(value: Any) -> dict[str, dict[str, Any]]:
    """Normalize plugin-contributed pages served by the core web app."""
    raw = _decode(value)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or len(raw) > MAX_PAGES:
        raise PluginError(f"pages must be an object with at most {MAX_PAGES} entries.")
    mapped: dict[str, dict[str, Any]] = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not PAGE_KEY_RE.match(name):
            raise PluginError(f"Page name '{name}' must be lowercase letters, digits or underscores.")
        if not isinstance(entry, dict):
            raise PluginError(f"pages.{name} must be an object.")
        path = _text(entry.get("path"), f"pages.{name}.path", limit=100, required=True)
        if not PAGE_PATH_RE.match(path):
            raise PluginError(f"pages.{name}.path must start with / and use simple URL characters.")
        kind = _text(entry.get("kind"), f"pages.{name}.kind", limit=10) or "html"
        if kind not in ("html", "json"):
            raise PluginError(f"pages.{name}.kind must be 'html' or 'json'.")
        handler = _text(
            entry.get("handler"), f"pages.{name}.handler", limit=60, required=True
        )
        if not HANDLER_RE.match(handler):
            raise PluginError(f"pages.{name}.handler must be a plain function name.")
        order = entry.get("order", 0)
        if isinstance(order, bool) or not isinstance(order, int) or not 0 <= order <= 99:
            raise PluginError(f"pages.{name}.order must be an integer between 0 and 99.")
        clean: dict[str, Any] = {
            "path": path, "kind": kind, "handler": handler,
            "title": _text(entry.get("title"), f"pages.{name}.title", limit=80),
            "nav": _text(entry.get("nav"), f"pages.{name}.nav", limit=80),
            "icon": _text(entry.get("icon"), f"pages.{name}.icon", limit=30),
            # Pages sharing a group are rendered as one sidebar dropdown.
            "group": _text(entry.get("group"), f"pages.{name}.group", limit=40),
            "order": order,
        }
        live = _text(entry.get("live"), f"pages.{name}.live", limit=80)
        if live:
            if not LIVE_SECTION_RE.match(live):
                raise PluginError(
                    f"pages.{name}.live must be comma-separated section names."
                )
            clean["live"] = live
        if kind == "html":
            clean["template"] = _relative_path(
                entry.get("template"), f"pages.{name}.template"
            )
        mapped[name] = clean
    return mapped


def _hook_map(value: Any) -> dict[str, dict[str, Any]]:
    """Normalize plugin-contributed hook insertions into core templates."""
    raw = _decode(value)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or len(raw) > 20:
        raise PluginError("hooks must be an object with at most 20 entries.")
    mapped: dict[str, dict[str, Any]] = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not PAGE_KEY_RE.match(name):
            raise PluginError(f"Hook name '{name}' must be lowercase letters, digits or underscores.")
        if not isinstance(entry, dict):
            raise PluginError(f"hooks.{name} must be an object.")
        template = _relative_path(entry.get("template"), f"hooks.{name}.template")
        clean: dict[str, Any] = {"template": template}
        if entry.get("order") not in (None, ""):
            order = entry["order"]
            if isinstance(order, bool) or not isinstance(order, int) or not 0 <= order <= 99:
                raise PluginError(f"hooks.{name}.order must be an integer between 0 and 99.")
            clean["order"] = order
        if entry.get("handler") not in (None, ""):
            handler = _text(entry["handler"], f"hooks.{name}.handler", limit=60, required=True)
            if not HANDLER_RE.match(handler):
                raise PluginError(f"hooks.{name}.handler must be a plain function name.")
            clean["handler"] = handler
        mapped[name] = clean
    return mapped


def _launcher_tokens(value: str, field: str) -> tuple[str, ...]:
    """Split a validated launcher string into argv tokens (no shell involved)."""
    text = _text(value, field, limit=400, required=True)
    if SHELL_META_RE.search(text) or "\t" in text:
        raise PluginError(f"{field} contains unsupported shell characters.")
    lexer = shlex.shlex(text, posix=False, punctuation_chars=False)
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens: list[str] = []
    for token in lexer:
        token = token.strip()
        if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
            token = token[1:-1]
        if token:
            tokens.append(token)
    if not tokens:
        raise PluginError(f"{field} must contain a command.")
    return tuple(tokens)


def _is_path_token(token: str) -> bool:
    """True when the command's first token names a file inside the plugin."""
    name = token.replace("\\", "/")
    return "/" in name or name.startswith(".") or name.lower().endswith(PATH_SUFFIXES)


def validate_launcher_path(value: str, field: str) -> str:
    """Check a launcher that names a file, or a plain command name, safely."""
    tokens = _launcher_tokens(value, field)
    first = tokens[0]
    if _is_path_token(first):
        return _relative_path(first, field)
    if not COMMAND_RE.match(first):
        raise PluginError(f"{field} must be a relative path or a plain command name.")
    return first


def platform_entry(row: dict[str, Any], host_os: str | None = None) -> dict[str, Any]:
    """Launcher metadata for the given (or current) host OS."""
    platforms = _decode(row.get("platforms"))
    if not isinstance(platforms, dict):
        return {}
    entry = platforms.get(host_os or host.HOST_OS)
    return entry if isinstance(entry, dict) else {}


def launcher_command(
    row: dict[str, Any], directory: Path, host_os: str | None = None
) -> tuple[str, ...]:
    """Build the argv tuple for a plugin's launcher on the current host.

    Paths are resolved inside ``directory``; bare command names are left for
    the OS to resolve on PATH. ``shell`` is never used.
    """
    entry = platform_entry(row, host_os)
    launcher = _text(entry.get("launcher"), "launcher", limit=400, required=True)
    tokens = _launcher_tokens(launcher, "launcher")
    first, args = tokens[0], tokens[1:]
    if not _is_path_token(first):
        return tokens
    relative = _relative_path(first, "launcher")
    path = directory / relative
    windows = (host_os or host.HOST_OS) == host.WINDOWS
    suffix = relative.lower()
    if windows and suffix.endswith((".bat", ".cmd")):
        return ("cmd", "/c", str(path), *args)
    if not windows and suffix.endswith(".sh"):
        return ("sh", str(path), *args)
    if suffix.endswith(".py"):
        return (sys.executable, str(path), *args)
    return (str(path), *args)


def _config_port(value: Any) -> str:
    """Render a config port as text; an empty value means 'not configured'."""
    if value in (None, ""):
        return ""
    try:
        port = int(value)
    except (TypeError, ValueError):
        return ""
    return str(port) if 1 <= port <= 65535 else ""


def _config_address(config: dict[str, Any], host_key: str, port_key: str) -> tuple[str, int]:
    """Validate a host/port pair stored in a plugin's config.

    Empty values are allowed — an unconfigured proxy has port 0 and cannot be
    started until its addresses are saved.
    """
    host = _text(config.get(host_key), host_key, limit=100)
    if host and not HOST_RE.match(host):
        raise PluginError(f"{host_key} must be a plain IP address or hostname.")
    raw_port = config.get(port_key)
    if raw_port in (None, ""):
        port = 0
    else:
        try:
            port = int(raw_port)
        except (TypeError, ValueError) as exc:
            raise PluginError(f"{port_key} must be a port number.") from exc
        if not 0 <= port <= 65535:
            raise PluginError(f"{port_key} must be between 0 and 65535.")
    return host, port


def source_settings(row: dict[str, Any]) -> dict[str, str]:
    """Source (listen) address of a proxy plugin, stored in its config."""
    config = _decode(row.get("config"))
    if not isinstance(config, dict):
        config = {}
    return {
        "source_host": str(config.get("source_host") or ""),
        "source_port": _config_port(config.get("source_port")),
    }


def forward_settings(row: dict[str, Any]) -> dict[str, str]:
    """Forwarding target of a proxy plugin, stored in its config."""
    config = _decode(row.get("config"))
    if not isinstance(config, dict):
        config = {}
    return {
        "target_host": str(config.get("target_host") or ""),
        "target_port": _config_port(config.get("target_port")),
    }


def write_runtime_config(key: str) -> Path | None:
    """Write config values next to a plugin's launcher before it starts.

    SimpleReverseProxy reads ``.panel-config.json`` at startup. All four
    values come from the validated DB row, never from an HTTP request.
    """
    row = db.get_plugin(key)
    if row is None:
        return None
    directory = plugin_directory(str(row["rel_dir"]))
    if not directory.is_dir():
        return None
    payload = {**source_settings(row), **forward_settings(row)}
    target = directory / ".panel-config.json"
    try:
        target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not write runtime config for {}: {}", key, exc)
        return None
    return target


_STANDARD_BIN_DIRS = (
    "/usr/local/bin", "/usr/bin", "/bin",
    "/usr/local/sbin", "/usr/sbin", "/sbin", "/opt/bin",
)


def _command_available(command: str) -> bool:
    """PATH first, then standard install dirs for minimal-PATH hosts (Alpine)."""
    if shutil.which(command):
        return True
    if os.name == "nt" or "/" in command or "\\" in command:
        return False
    directories = list(_STANDARD_BIN_DIRS)
    home = os.environ.get("HOME", "")
    if home:
        directories.append(str(Path(home) / ".local/bin"))
    for directory in directories:
        candidate = Path(directory) / command
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return True
        except OSError:
            continue
    return False


def host_requirements(
    row: dict[str, Any], host_os: str | None = None
) -> list[dict[str, Any]]:
    """Host checks for a plugin, each with a ``satisfied`` flag."""
    try:
        combined: list[dict[str, str]] = []
        for item in _requirement_list(row.get("requirements"), "requirements"):
            if item["command"] not in {old["command"] for old in combined}:
                combined.append(item)
        for item in _requirement_list(
            platform_entry(row, host_os).get("requirements"), "requirements"
        ):
            if item["command"] not in {old["command"] for old in combined}:
                combined.append(item)
    except PluginError:
        return []
    return [
        {**item, "satisfied": _command_available(item["command"])}
        for item in combined
    ]


def missing_requirements(row: dict[str, Any], host_os: str | None = None) -> list[str]:
    """Names of host requirements that are not available right now."""
    return [item["name"] for item in host_requirements(row, host_os) if not item["satisfied"]]


def dependency_keys(row: dict[str, Any]) -> list[str]:
    """Plugin keys this plugin declares as dependencies, validated."""
    try:
        return _dependency_list(row.get("dependencies"), "dependencies")
    except PluginError:
        return []


def missing_dependencies(row: dict[str, Any], *, require_enabled: bool = True) -> list[str]:
    """Dependency keys that are missing (and, by default, not enabled).

    Installs only require the dependency to be present so the two plugins can
    be installed in any order; enabling additionally requires it to be enabled.
    """
    missing: list[str] = []
    for key in dependency_keys(row):
        other = db.get_plugin(key)
        if other is None or (require_enabled and not other.get("enabled")):
            missing.append(key)
    return missing


def validate_manifest(data: dict[str, Any], *, exclude_key: str | None = None) -> dict[str, Any]:
    """Validate and normalize a manifest. Raises ``PluginError`` on bad input."""
    if not isinstance(data, dict):
        raise PluginError("plugin.json must contain a JSON object.")

    key = _text(data.get("key"), "key", limit=32, required=True)
    if not KEY_RE.match(key):
        raise PluginError("key must be 2-32 lowercase letters, digits or underscores.")

    name = _text(data.get("name"), "name", required=True)
    description = _text(data.get("description"), "description", limit=1000)
    version = _text(data.get("version"), "version", limit=40) or "1.0.0"
    author = _text(data.get("author"), "author", limit=100)

    plugin_type = _text(data.get("type"), "type", limit=30) or "service"
    if plugin_type not in PLUGIN_TYPES:
        raise PluginError("type must be 'service' or 'widget'.")

    config = data.get("config") or {}
    if not isinstance(config, dict):
        raise PluginError("config must be a JSON object.")
    try:
        config_json = json.dumps(config, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise PluginError(f"config is not JSON-serializable: {exc}") from exc
    if len(config_json.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise PluginError("config is too large.")

    # Addresses may be stored in config as source_host/source_port and
    # target_host/target_port; an empty pair means the service is not configured.
    source_host, source_port = _config_address(config, "source_host", "source_port")
    _config_address(config, "target_host", "target_port")

    raw_host = _text(data.get("host"), "host", limit=100)
    bind_host = raw_host or source_host or ("" if plugin_type == "service" else "127.0.0.1")
    if bind_host and not HOST_RE.match(bind_host):
        raise PluginError("host must be a plain IP address or hostname.")

    platforms = _platform_map(data)
    if plugin_type == "service" and not platforms:
        raise PluginError("Service plugins need at least one platform launcher.")
    for platform_name, entry in platforms.items():
        launcher = entry["launcher"]
        if launcher:
            # Accept a script/binary path or a command line; never a shell string.
            validate_launcher_path(launcher, f"platforms.{platform_name}.launcher")
        elif plugin_type == "service":
            raise PluginError(
                f"platforms.{platform_name}.launcher is required for service plugins."
            )

    requirements = _requirement_list(data.get("requirements"), "requirements")

    raw_port = data.get("port")
    if raw_port is None or raw_port == "":
        raw_port = source_port if plugin_type == "service" else 0
    if isinstance(raw_port, bool) or not isinstance(raw_port, int) or not 0 <= raw_port <= 65535:
        raise PluginError("port must be an integer between 0 and 65535.")
    port = raw_port
    if plugin_type == "service" and port:
        owner = db.port_owner(port, exclude_key=exclude_key)
        if owner is not None:
            raise PluginError(f"Port {port} is already used by plugin '{owner}'.")

    timeout = data.get("start_timeout", 12.0)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise PluginError("start_timeout must be a number.")
    timeout = float(timeout)
    if not 1 <= timeout <= 120:
        raise PluginError("start_timeout must be between 1 and 120 seconds.")

    enabled = data.get("enabled", True)
    if isinstance(enabled, bool):
        pass
    elif isinstance(enabled, int) and enabled in (0, 1):
        pass
    else:
        raise PluginError("enabled must be true or false.")

    show_json = data.get("show_json_config", True)
    if isinstance(show_json, bool):
        pass
    elif isinstance(show_json, int) and show_json in (0, 1):
        pass
    else:
        raise PluginError("show_json_config must be true or false.")

    pages = _page_map(data.get("pages"))
    hooks = _hook_map(data.get("hooks"))
    dependencies = _dependency_list(data.get("dependencies"), "dependencies")

    home_widget_only = data.get("home_widget_only", False)
    if isinstance(home_widget_only, bool):
        pass
    elif isinstance(home_widget_only, int) and home_widget_only in (0, 1):
        pass
    else:
        raise PluginError("home_widget_only must be true or false.")

    return {
        "key": key,
        "name": name,
        "description": description,
        "version": version,
        "author": author,
        "platforms": json.dumps(platforms, sort_keys=True),
        "requirements": json.dumps(requirements, sort_keys=True),
        "plugin_type": plugin_type,
        "host": bind_host,
        "port": port,
        "start_timeout": timeout,
        "enabled": 1 if enabled else 0,
        "config": config_json,
        "show_json_config": 1 if show_json else 0,
        "pages": json.dumps(pages, sort_keys=True),
        "hooks": json.dumps(hooks, sort_keys=True),
        "dependencies": json.dumps(dependencies, sort_keys=True),
        "home_widget_only": 1 if home_widget_only else 0,
    }


# --- compatibility -------------------------------------------------------------

def supported_platforms(row: dict[str, Any]) -> list[str]:
    """OS keys that have a launcher in an installed plugin."""
    value = _decode(row.get("platforms"))
    if isinstance(value, dict):
        return [
            name for name in host.KNOWN
            if isinstance(value.get(name), dict)
        ]
    if isinstance(value, list):  # tolerate a legacy list during an old DB read
        return [name for name in host.KNOWN if name in value]
    return []


def is_compatible(row: dict[str, Any], host_os: str | None = None) -> bool:
    """True when this plugin may be installed and enabled on the given host.

    Declared platforms are authoritative for every plugin type: a dashboard
    plugin that lists only Windows must not be installed on Linux or macOS.
    Only legacy rows with no platforms at all are treated as host-independent
    (service plugins still need a platform with a launcher).
    """
    current = host_os or host.HOST_OS
    if current == host.UNKNOWN:
        return False
    platforms = supported_platforms(row)
    if platforms:
        return current in platforms
    return row.get("plugin_type", "service") != "service"


def compatibility_label(row: dict[str, Any]) -> str:
    """Short human-readable list of supported OS names."""
    return ", ".join(host.display_name(name) for name in supported_platforms(row)) or "none"


# --- installation --------------------------------------------------------------

def _safe_extract(zf: zipfile.ZipFile, target: Path) -> None:
    """Extract zip members under ``target`` after strict path checks."""
    target_resolved = target.resolve()
    written = 0
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        if name.endswith("/"):
            continue
        if name.startswith("/") or ".." in name.split("/") or not REL_PATH_RE.match(name):
            raise PluginError(f"Unsafe path in archive: {info.filename!r}")
        mode = info.external_attr >> 16
        if mode and stat.S_ISLNK(mode):
            raise PluginError("Symbolic links are not allowed in plugin archives.")
        destination = (target / name).resolve()
        if not destination.is_relative_to(target_resolved):
            raise PluginError(f"Unsafe path in archive: {info.filename!r}")
        written += info.file_size
        if written > MAX_UNCOMPRESSED_BYTES:
            raise PluginError("Archive expands to too much data.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as source, destination.open("wb") as sink:
            shutil.copyfileobj(source, sink, length=64 * 1024)


def read_manifest(data: bytes, *, exclude_key: str | None = None) -> dict[str, Any]:
    """Validate a plugin archive's manifest without installing anything.

    Used by the marketplace to learn the plugin key/version before replacing an
    existing installation. Applies the same size, manifest, compatibility and
    safety rules as ``install_from_zip``. ``exclude_key`` skips the port/name
    conflict check for the plugin being replaced.
    """
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise PluginError("Archive is empty or larger than 20 MB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise PluginError(f"Not a valid zip archive: {exc}") from exc
    with zf:
        infos = zf.infolist()
        if not infos or len(infos) > MAX_ENTRIES:
            raise PluginError("Archive has no files or too many entries.")
        if sum(info.file_size for info in infos) > MAX_UNCOMPRESSED_BYTES:
            raise PluginError("Archive expands to too much data.")
        info = next(
            (
                item for item in infos
                if item.filename.replace("\\", "/").strip("/") == "plugin.json"
            ),
            None,
        )
        if info is None:
            raise PluginError("Archive must contain plugin.json at its root.")
        try:
            parsed = json.loads(zf.read(info).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
            raise PluginError(f"plugin.json is not valid JSON: {exc}") from exc
    manifest = validate_manifest(parsed, exclude_key=exclude_key)
    if not is_compatible(manifest):
        raise PluginError(
            f"Plugin is not compatible with {host.display_name()} "
            f"(supports: {compatibility_label(manifest)})."
        )
    return manifest


def install_from_zip(data: bytes, filename: str) -> dict[str, Any]:
    """Validate and install a plugin archive. Returns the stored plugin row."""
    if not filename.lower().endswith(".zip"):
        raise PluginError("Choose a .zip archive.")
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise PluginError("Archive is empty or larger than 20 MB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise PluginError(f"Not a valid zip archive: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if not infos or len(infos) > MAX_ENTRIES:
            raise PluginError("Archive has no files or too many entries.")
        if sum(info.file_size for info in infos) > MAX_UNCOMPRESSED_BYTES:
            raise PluginError("Archive expands to too much data.")

        manifest_info = next(
            (
                info for info in infos
                if info.filename.replace("\\", "/").strip("/") == "plugin.json"
            ),
            None,
        )
        if manifest_info is None:
            raise PluginError("Archive must contain plugin.json at its root.")
        try:
            raw = zf.read(manifest_info)
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
            raise PluginError(f"plugin.json is not valid JSON: {exc}") from exc

        manifest = validate_manifest(parsed)
        if not is_compatible(manifest):
            raise PluginError(
                f"Plugin is not compatible with {host.display_name()} "
                f"(supports: {compatibility_label(manifest)})."
            )
        key = manifest["key"]
        if db.get_plugin(key) is not None:
            raise PluginError(f"Plugin '{key}' is already installed.")
        missing = missing_dependencies(manifest, require_enabled=False)
        if missing:
            raise PluginError(
                f"Plugin '{key}' requires {', '.join(missing)} to be installed first."
            )
        rel_dir = f"plugins/{key}"
        target = plugin_directory(rel_dir)
        if target.exists():
            raise PluginError(f"Folder {rel_dir} already exists; remove or rename it first.")

        try:
            _safe_extract(zf, target)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        try:
            platforms = _decode(manifest["platforms"]) or {}
            for name, entry in platforms.items():
                launcher = entry.get("launcher", "")
                if not launcher:  # dashboard plugins declare platforms only
                    continue
                first = _launcher_tokens(launcher, f"platforms.{name}.launcher")[0]
                if _is_path_token(first):
                    relative = _relative_path(first, "launcher")
                    if not (target / relative).is_file():
                        raise PluginError(
                            f"Launcher '{relative}' for {host.display_name(name)} "
                            "is missing from the archive."
                        )
            pages = _decode(manifest.get("pages")) or {}
            if pages:
                if not (target / "pages.py").is_file():
                    raise PluginError("pages.py is required for plugins that declare pages.")
                for name, page in pages.items():
                    template = page.get("template")
                    if template and not (target / template).is_file():
                        raise PluginError(
                            f"Template '{template}' for page '{name}' is missing from the archive."
                        )
            hooks = _decode(manifest.get("hooks")) or {}
            for name, hook in hooks.items():
                template = hook.get("template")
                if template and not (target / template).is_file():
                    raise PluginError(
                        f"Template '{template}' for hook '{name}' is missing from the archive."
                    )
                if hook.get("handler") and not (target / "pages.py").is_file():
                    raise PluginError("pages.py is required for hooks with a handler.")
            row = {
                **manifest,
                "rel_dir": rel_dir,
                "builtin": 0,
                "installed_at": datetime.now().isoformat(timespec="seconds"),
            }
            db.insert_plugin(row)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
    clear_page_module_cache(key)
    logger.info("Installed plugin {} (platforms {}, type {})", key, manifest["platforms"], manifest["plugin_type"])
    ensure_seeded()
    return db.get_plugin(key) or row


def uninstall_plugin(key: str) -> None:
    """Deregister a plugin. Uploaded plugin files are deleted; built-ins are kept."""
    plugin = get_plugin(key)
    if plugin is None:
        raise PluginError("Plugin is not installed.")
    db.delete_plugin(key)
    db.clear_state(key)
    clear_page_module_cache(key)
    logger.info("Uninstalled plugin {}", key)
    if not plugin["builtin"]:
        target = plugin_directory(str(plugin["rel_dir"]))
        plugins_root = PLUGINS_DIR.resolve()
        if target.parent == plugins_root and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)


def set_enabled(key: str, enabled: bool) -> dict[str, Any]:
    plugin = get_plugin(key)
    if plugin is None:
        raise PluginError("Plugin is not installed.")
    if enabled and not is_compatible(plugin):
        raise PluginError(
            f"Plugin is not compatible with {host.display_name()} "
            f"(supports: {compatibility_label(plugin)})."
        )
    if enabled:
        missing = missing_requirements(plugin)
        if missing:
            raise PluginError(f"Missing host requirement(s): {', '.join(missing)}.")
        dependencies = missing_dependencies(plugin)
        if dependencies:
            raise PluginError(
                f"Enable required plugin(s) first: {', '.join(dependencies)}."
            )
    db.update_plugin(key, {"enabled": 1 if enabled else 0})
    logger.info("Plugin {} {}", key, "enabled" if enabled else "disabled")
    return db.get_plugin(key) or plugin


def update_config(key: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Validate changed settings against the current manifest and save them."""
    plugin = get_plugin(key)
    if plugin is None:
        raise PluginError("Plugin is not installed.")
    stored = {"name", "description", "host", "port", "start_timeout", "config"}
    allowed = stored | {"source_host", "source_port", "target_host", "target_port"}
    # Launchers and requirements come from the installed manifest, not this form.
    merged = dict(plugin)
    merged["type"] = plugin.get("plugin_type", "service")
    # DB rows store config as JSON text; the validator expects an object.
    merged["config"] = _decode(merged.get("config")) or {}
    address_fields: dict[str, Any] = {}
    for field, value in changes.items():
        if field not in allowed:
            continue
        if field == "start_timeout":
            try:
                value = float(value)
            except (TypeError, ValueError) as exc:
                raise PluginError("start_timeout must be a number.") from exc
        if field == "config":
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except json.JSONDecodeError as exc:
                    raise PluginError(f"config is not valid JSON: {exc}") from exc
            if not isinstance(value, dict):
                raise PluginError("config must be a JSON object.")
        if field in ("source_host", "target_host"):
            text = _text(value, field, limit=100)
            if text and not HOST_RE.match(text):
                raise PluginError(f"{field} must be a plain IP address or hostname.")
            address_fields[field] = text
            continue
        if field in ("source_port", "target_port"):
            text = str(value).strip()
            if not text:
                address_fields[field] = ""
            else:
                try:
                    port_value = int(text)
                except (TypeError, ValueError) as exc:
                    raise PluginError(f"{field} must be a number.") from exc
                if not 1 <= port_value <= 65535:
                    raise PluginError(f"{field} must be between 1 and 65535.")
                address_fields[field] = port_value
            continue
        merged[field] = value
    if address_fields:
        merged["config"].update(address_fields)
        # host/port are denormalised from config source_host/source_port.
        if "source_host" in address_fields:
            merged["host"] = ""
        if "source_port" in address_fields:
            merged["port"] = ""  # let validate_manifest derive it from config

    normalized = validate_manifest(merged, exclude_key=key)
    db.update_plugin(key, {field: normalized[field] for field in stored})
    logger.info("Saved configuration for plugin {}", key)
    return db.get_plugin(key) or plugin


def sample_zip() -> bytes:
    """Build a tiny example plugin archive for the install page."""
    manifest = {
        "key": "sample_echo",
        "name": "Sample echo server",
        "description": "Example plugin: a local HTTP server on port 49999.",
        "version": "1.0.0",
        "author": "Your name",
        "platforms": {
            "windows": {
                "launcher": "python -m http.server 49999 --bind 127.0.0.1",
                "requirements": ["python"],
            },
            "linux": {
                "launcher": "python3 -m http.server 49999 --bind 127.0.0.1",
                "requirements": ["python3"],
            },
            "macos": {
                "launcher": "python3 -m http.server 49999 --bind 127.0.0.1",
                "requirements": ["python3"],
            },
        },
        "requirements": [],
        "type": "service",
        "host": "127.0.0.1",
        "port": 49999,
        "start_timeout": 10,
        "config": {"greeting": "hello"},
    }
    files = {
        "plugin.json": json.dumps(manifest, indent=2) + "\n",
        "README.md": (
            "Sample plugin\n=============\n"
            "Install this zip, enable it, then use Start on the homepage.\n"
            "No .bat or .sh file is needed: the launcher is a plain command.\n"
            "Status comes from the listening port (49999).\n"
        ),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buffer.getvalue()
