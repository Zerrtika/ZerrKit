"""SQLite storage for plugin configuration and persisted launch state.

Standard library only. The database lives in ``runtime/control_panel.db`` and is
created on first use. Every operation opens a short-lived connection so the
threaded HTTP server never shares a connection between threads.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

try:
    from .paths import app_root
except ImportError:  # when control_panel/ is on sys.path
    from paths import app_root

ROOT = app_root()
RUNTIME_DIR = ROOT / "runtime"
DB_FILE = RUNTIME_DIR / "control_panel.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- AI Manager provider credentials. Stored as plain text in this local DB; the
-- UI masks them and never exposes them through an API response.
CREATE TABLE IF NOT EXISTS ai_keys (
    provider   TEXT PRIMARY KEY,
    api_key    TEXT NOT NULL DEFAULT '',
    base_url   TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS plugins (
    key            TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    version        TEXT NOT NULL DEFAULT '',
    author         TEXT NOT NULL DEFAULT '',
    rel_dir        TEXT NOT NULL,
    platforms      TEXT NOT NULL DEFAULT '{}',
    requirements   TEXT NOT NULL DEFAULT '[]',
    plugin_type    TEXT NOT NULL DEFAULT 'service',
    host           TEXT NOT NULL DEFAULT '127.0.0.1',
    port           INTEGER NOT NULL,
    start_timeout  REAL NOT NULL DEFAULT 12,
    enabled        INTEGER NOT NULL DEFAULT 1,
    config         TEXT NOT NULL DEFAULT '{}',
    show_json_config INTEGER NOT NULL DEFAULT 1,
    pages          TEXT NOT NULL DEFAULT '{}',
    hooks          TEXT NOT NULL DEFAULT '{}',
    dependencies   TEXT NOT NULL DEFAULT '[]',
    home_widget_only INTEGER NOT NULL DEFAULT 0,
    builtin        INTEGER NOT NULL DEFAULT 0,
    installed_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS service_state (
    key        TEXT PRIMARY KEY,
    pgid       INTEGER,
    started_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_plugins_port ON plugins(port);
"""


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    """Yield a connection that commits on success and rolls back on error."""
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_legacy_launchers(conn: sqlite3.Connection) -> None:
    """Convert the old launcher columns and list-style platforms to a map.

    Old manifests had ``launcher`` / ``launcher_posix`` and a ``platforms`` list.
    New manifests keep one launcher (a script path or a command) per platform.
    """
    rows = conn.execute(
        "SELECT key, platforms FROM plugins"
    ).fetchall()
    legacy = {
        row["key"]: dict(row)
        for row in conn.execute("SELECT key, launcher, launcher_posix FROM plugins")
    }
    for row in rows:
        raw = row["platforms"]
        try:
            old = json.loads(raw) if raw else []
        except (TypeError, ValueError):
            old = []
        old_launchers = legacy.get(row["key"], {})
        windows = old_launchers.get("launcher") or ""
        posix = old_launchers.get("launcher_posix") or ""
        if isinstance(old, dict) and old:
            continue  # already migrated
        names = old if isinstance(old, list) else []
        if not names:
            # Very old rows had no platforms column at all.
            names = ["windows", "linux", "macos"] if posix else ["windows"]
        platforms = {}
        for name in names:
            launcher = windows if name == "windows" else posix
            if launcher:
                platforms[name] = {"launcher": launcher}
        conn.execute(
            "UPDATE plugins SET platforms = ?, requirements = ? WHERE key = ?",
            (json.dumps(platforms), "[]", row["key"]),
        )
    # SQLite 3.35+ can drop columns; older builds can keep the unused ones.
    for column in ("launcher", "launcher_posix"):
        try:
            conn.execute(f"ALTER TABLE plugins DROP COLUMN {column}")
        except sqlite3.OperationalError:
            pass


def init_db() -> None:
    """Create the schema if needed and upgrade older rows. Safe to call often."""
    with connection() as conn:
        conn.executescript(SCHEMA)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(plugins)")}
        if "platforms" not in columns:
            conn.execute(
                "ALTER TABLE plugins ADD COLUMN platforms TEXT NOT NULL DEFAULT '{}'"
            )
        if "requirements" not in columns:
            conn.execute(
                "ALTER TABLE plugins ADD COLUMN requirements TEXT NOT NULL DEFAULT '[]'"
            )
        if "plugin_type" not in columns:
            conn.execute(
                "ALTER TABLE plugins ADD COLUMN plugin_type "
                "TEXT NOT NULL DEFAULT 'service'"
            )
        if "show_json_config" not in columns:
            conn.execute(
                "ALTER TABLE plugins ADD COLUMN show_json_config "
                "INTEGER NOT NULL DEFAULT 1"
            )
        if "pages" not in columns:
            conn.execute("ALTER TABLE plugins ADD COLUMN pages TEXT NOT NULL DEFAULT '{}'")
        if "hooks" not in columns:
            conn.execute("ALTER TABLE plugins ADD COLUMN hooks TEXT NOT NULL DEFAULT '{}'")
        if "dependencies" not in columns:
            conn.execute(
                "ALTER TABLE plugins ADD COLUMN dependencies TEXT NOT NULL DEFAULT '[]'"
            )
        if "home_widget_only" not in columns:
            conn.execute(
                "ALTER TABLE plugins ADD COLUMN home_widget_only INTEGER NOT NULL DEFAULT 0"
            )
        if "launcher" in columns or "launcher_posix" in columns:
            _migrate_legacy_launchers(conn)
        # LocalhostRouter and System Monitor are published in the plugin
        # repository now; older rows must not be treated as built-ins.
        conn.execute(
            "UPDATE plugins SET builtin = 0 "
            "WHERE key IN ('simplereverseproxy', 'localhostrouter', 'system_monitor') "
            "AND builtin = 1"
        )
        for key in ("simplereverseproxy_seeded", "localhostrouter_seeded", "system_monitor_seeded"):
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))


# --- global settings -----------------------------------------------------------

def get_setting(key: str, default: str | None = None) -> str | None:
    with connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def delete_setting(key: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))


# --- AI Manager keys ------------------------------------------------------------

def get_ai_key(provider: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT provider, api_key, base_url, updated_at FROM ai_keys WHERE provider = ?",
            (provider,),
        ).fetchone()
    return dict(row) if row else None


def set_ai_key(
    provider: str, api_key: str, base_url: str, updated_at: str
) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO ai_keys (provider, api_key, base_url, updated_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(provider) DO UPDATE SET "
            "api_key = excluded.api_key, base_url = excluded.base_url, "
            "updated_at = excluded.updated_at",
            (provider, api_key, base_url, updated_at),
        )


# --- plugins -------------------------------------------------------------------

def list_plugins(*, enabled_only: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM plugins"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY key"
    with connection() as conn:
        return [dict(row) for row in conn.execute(sql)]


def get_plugin(key: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute("SELECT * FROM plugins WHERE key = ?", (key,)).fetchone()
    return dict(row) if row else None


def insert_plugin(values: dict[str, Any]) -> None:
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    with connection() as conn:
        conn.execute(
            f"INSERT INTO plugins ({columns}) VALUES ({placeholders})",
            tuple(values.values()),
        )


def update_plugin(key: str, values: dict[str, Any]) -> None:
    if not values:
        return
    assignments = ", ".join(f"{column} = ?" for column in values)
    with connection() as conn:
        conn.execute(
            f"UPDATE plugins SET {assignments} WHERE key = ?",
            (*values.values(), key),
        )


def delete_plugin(key: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM plugins WHERE key = ?", (key,))


def rename_plugin(old_key: str, new_key: str) -> None:
    """Rename a plugin row, keeping all of its settings."""
    with connection() as conn:
        conn.execute("UPDATE plugins SET key = ? WHERE key = ?", (new_key, old_key))


def port_owner(port: int, *, exclude_key: str | None = None) -> str | None:
    """Return the key of another plugin using ``port``, if any."""
    with connection() as conn:
        if exclude_key is None:
            row = conn.execute("SELECT key FROM plugins WHERE port = ?", (port,)).fetchone()
        else:
            row = conn.execute(
                "SELECT key FROM plugins WHERE port = ? AND key != ?",
                (port, exclude_key),
            ).fetchone()
    return row["key"] if row else None


# --- persisted launch metadata (replaces the old service_state.json) -----------

def get_state(key: str) -> dict[str, Any]:
    with connection() as conn:
        row = conn.execute("SELECT * FROM service_state WHERE key = ?", (key,)).fetchone()
    if not row:
        return {}
    return {"pgid": row["pgid"], "started_at": row["started_at"]}


def set_state(key: str, pgid: int | None, started_at: str) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO service_state (key, pgid, started_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET pgid = excluded.pgid, "
            "started_at = excluded.started_at",
            (key, pgid, started_at),
        )


def clear_state(key: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM service_state WHERE key = ?", (key,))


def rename_state(old_key: str, new_key: str) -> None:
    """Move persisted launch state to a renamed plugin key."""
    with connection() as conn:
        conn.execute("UPDATE service_state SET key = ? WHERE key = ?", (new_key, old_key))
