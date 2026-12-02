"""Plugin marketplace catalogs, custom repositories and downloads.

The official catalog is fetched from the fixed GitHub repository, with local
fallbacks. Users may also add their own HTTPS catalog repositories; each one is
validated before it is saved and again on every refresh. Custom catalogs use
the same format, must be HTTPS, and may only point to archives on their own
host. Request data selects a catalog entry (and optionally a repository); it
never becomes a URL, path or command.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse, urlunparse
from urllib.request import Request

from loguru import logger

try:
    from . import cache, db, host, http_client, plugins, version
except ImportError:  # when control_panel/ is on sys.path
    import cache
    import db
    import host
    import http_client
    import plugins
    import version

REPOSITORY_URL = "https://github.com/Zerrtika/zerrkit_plugins"
CATALOG_URL = "https://raw.githubusercontent.com/Zerrtika/zerrkit_plugins/main/marketplace.json"
RAW_BASE = "https://raw.githubusercontent.com/Zerrtika/zerrkit_plugins/main/"
CONTENTS_API = "https://api.github.com/repos/Zerrtika/zerrkit_plugins/contents/"
ARCHIVES_API = CONTENTS_API + "archives"
CATALOG_HELP = REPOSITORY_URL + "#marketplace-catalog"

REQUEST_TIMEOUT = 12
MAX_CATALOG_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = plugins.MAX_ARCHIVE_BYTES
CACHE_SECONDS = 600
MAX_REPOSITORIES = 20
MAX_CUSTOM_ENTRIES = 100
REPOSITORIES_SETTING = "plugin_repositories"
OFFICIAL_ID = "official"
OFFICIAL_NAME = "Official"

KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
ZIP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.zip$", re.IGNORECASE)
# Catalog paths may include one or more safe folders, e.g. archives/foo.zip.
REL_ZIP_RE = re.compile(
    r"^(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*[A-Za-z0-9][A-Za-z0-9._-]*\.zip$",
    re.IGNORECASE,
)
ALLOWED_HOSTS = {
    "github.com", "www.github.com", "raw.githubusercontent.com",
    "objects.githubusercontent.com", "codeload.github.com", "api.github.com",
}
JSON_ACCEPT = "application/vnd.github+json, application/json"


class MarketplaceError(Exception):
    """A catalog, download or install failure safe to show in the UI."""


# --- HTTP and URL safety -----------------------------------------------------------

def _fetch(
    url: str, limit: int, *, accept: str = "application/octet-stream",
    trusted: bool = False,
) -> bytes:
    """Fetch an HTTPS resource, checking the final URL after redirects."""
    parsed = urlparse(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.fragment):
        raise MarketplaceError("Refusing to download from an untrusted URL.")
    if trusted and parsed.hostname not in ALLOWED_HOSTS:
        raise MarketplaceError("Refusing to download from an untrusted URL.")
    request = Request(
        url,
        headers={
            "Accept": accept,
            "User-Agent": f"ZerrKit-Control-Panel/{version.current_version()}",
        },
    )
    try:
        with http_client.urlopen(request, REQUEST_TIMEOUT) as response:
            final = urlparse(str(response.geturl() or url))
            if (final.scheme != "https" or not final.hostname
                    or (trusted and final.hostname not in ALLOWED_HOSTS)
                    or (not trusted and final.hostname != parsed.hostname)):
                raise MarketplaceError("Repository redirected to an untrusted URL.")
            data = response.read(limit + 1)
    except MarketplaceError:
        raise
    except Exception as exc:
        raise MarketplaceError(f"Could not reach the plugin repository: {exc}") from exc
    if not data or len(data) > limit:
        raise MarketplaceError("Repository response is empty or too large.")
    return data


def _download_url(name: str) -> str:
    """Resolve an official catalog ``zip`` value to a trusted HTTPS URL."""
    text = str(name or "").strip()
    if not text:
        raise MarketplaceError("Catalog entry has no archive.")
    if text.lower().startswith(("http://", "https://")):
        parsed = urlparse(text)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
            raise MarketplaceError("Catalog archive URL is not an allowed GitHub URL.")
        return text
    if text.startswith("/") or ".." in text.split("/") or not REL_ZIP_RE.match(text):
        raise MarketplaceError(f"Invalid archive path in catalog: {text!r}")
    return RAW_BASE + quote(text)


def _custom_archive_url(name: str, catalog_url: str) -> str:
    """Resolve a custom catalog archive to HTTPS on the repository's own host."""
    text = str(name or "").strip()
    if not text:
        raise MarketplaceError("Catalog entry has no archive.")
    base = urlparse(catalog_url)
    if text.lower().startswith(("http://", "https://")):
        parsed = urlparse(text)
        if (parsed.scheme != "https" or not parsed.hostname
                or parsed.username or parsed.password or parsed.fragment
                or parsed.hostname != base.hostname):
            raise MarketplaceError("Archive must use HTTPS on the repository host.")
        return text
    if text.startswith("/") or ".." in text.split("/") or not REL_ZIP_RE.match(text):
        raise MarketplaceError(f"Invalid archive path in catalog: {text!r}")
    target = urlparse(urljoin(catalog_url, quote(text)))
    if target.scheme != "https" or target.hostname != base.hostname:
        raise MarketplaceError("Archive resolves outside the repository host.")
    return target.geturl()


def _normalize_catalog_url(raw: Any) -> str:
    """Validate a user-supplied catalog URL and normalize it to a JSON path."""
    text = str(raw or "").strip()
    if len(text) > 500:
        raise MarketplaceError("Repository URL is too long.")
    parsed = urlparse(text)
    if (parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise MarketplaceError("Use an HTTPS catalog URL without credentials or a query string.")
    path = parsed.path or "/"
    if path.endswith("/"):
        path += "marketplace.json"
    elif not path.lower().endswith(".json"):
        path = path.rstrip("/") + "/marketplace.json"
    return urlunparse(("https", parsed.netloc, path, "", "", ""))


# --- catalog parsing ---------------------------------------------------------------

def _entry(
    *, key: str, name: str, description: str, archive: str,
    version_text: str = "", platforms: list[str] | None = None,
    url: str = "", official: bool = True,
    repository: str = OFFICIAL_NAME, repository_id: str = OFFICIAL_ID,
) -> dict[str, Any]:
    return {
        "key": key,
        "name": name[:120],
        "description": description[:400],
        "version": version_text[:40],
        "archive": archive,
        "url": url or _download_url(archive),
        "platforms": platforms or [],
        "official": bool(official),
        "repository": repository[:80],
        "repository_id": repository_id,
        "local_archive": bool(official) and not str(archive).lower().startswith(
            ("http://", "https://")
        ),
    }


def _from_catalog(
    data: bytes, *, repo: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Parse a catalog. ``repo`` marks entries from a custom repository."""
    parsed = json.loads(data.decode("utf-8", errors="replace"))
    if isinstance(parsed, dict):
        raw_entries = parsed.get("plugins", parsed.get("entries", []))
    else:
        raw_entries = parsed
    if not isinstance(raw_entries, list):
        raise MarketplaceError("Catalog must contain a 'plugins' list.")
    entries: list[dict[str, Any]] = []
    for item in raw_entries[:MAX_CUSTOM_ENTRIES + 1]:
        if len(entries) >= MAX_CUSTOM_ENTRIES:
            break
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "")).strip()
        archive = str(item.get("zip", item.get("archive", ""))).strip()
        if not KEY_RE.match(key) or not archive:
            continue
        platforms = item.get("platforms", [])
        if isinstance(platforms, dict):
            platforms = list(platforms)
        if not isinstance(platforms, list):
            platforms = []
        try:
            if repo is None:
                url = _download_url(archive)
            else:
                url = _custom_archive_url(archive, str(repo["url"]))
        except MarketplaceError:
            continue
        entries.append(_entry(
            key=key,
            name=str(item.get("name") or key),
            description=str(item.get("description") or ""),
            archive=archive,
            version_text=str(item.get("version") or ""),
            platforms=[str(value) for value in platforms],
            url=url,
            official=repo is None,
            repository=OFFICIAL_NAME if repo is None else str(repo.get("name") or OFFICIAL_NAME),
            repository_id=OFFICIAL_ID if repo is None else str(repo.get("id") or ""),
        ))
    return entries


def _from_repository(data: bytes, *, prefix: str = "") -> list[dict[str, Any]]:
    parsed = json.loads(data.decode("utf-8", errors="replace"))
    if not isinstance(parsed, list):
        raise MarketplaceError("Repository listing is not a list.")
    entries: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("name", ""))
        if not ZIP_NAME_RE.match(filename):
            continue
        key = re.sub(r"[^a-z0-9_]", "_", filename[:-4].lower())
        key = re.sub(r"_+", "_", key).strip("_")[:32]
        if not KEY_RE.match(key):
            continue
        url = str(item.get("download_url") or "")
        entries.append(_entry(
            key=key,
            name=re.sub(r"[_-]+", " ", filename[:-4]).strip().title(),
            description="Install to see its description and requirements.",
            archive=url or (prefix + filename),
        ))
    return entries


def _load_catalog() -> dict[str, Any]:
    """Fetch the official catalog from the fixed repository with fallbacks."""
    now = time.time()
    entries: list[dict[str, Any]] = []
    source = ""
    error = ""
    try:
        entries = _from_catalog(_fetch(CATALOG_URL, MAX_CATALOG_BYTES,
                                       accept=JSON_ACCEPT, trusted=True))
        source = "marketplace.json"
    except Exception as first_error:
        try:
            # A sibling plugin repository checkout is the authoritative local
            # copy; useful in development and when offline.
            local_catalog = plugins.PLUGIN_ROOT / "marketplace.json"
            if not local_catalog.is_file():
                raise MarketplaceError("No local plugin catalog is available.")
            entries = _from_catalog(local_catalog.read_bytes()[:MAX_CATALOG_BYTES])
            source = "local marketplace.json"
        except Exception as local_error:
            try:
                entries = _from_repository(
                    _fetch(CONTENTS_API, MAX_CATALOG_BYTES,
                           accept=JSON_ACCEPT, trusted=True)
                )
                if not entries:
                    # Archives are published under archives/ rather than root.
                    entries = _from_repository(
                        _fetch(ARCHIVES_API, MAX_CATALOG_BYTES,
                               accept=JSON_ACCEPT, trusted=True),
                        prefix="archives/",
                    )
                source = "repository .zip files"
                if not entries:
                    error = "The plugin repository has no .zip archives yet."
            except Exception as second_error:
                error = (
                    "Could not load the plugin marketplace: "
                    f"{second_error}. (catalog: {first_error}; local: {local_error})"
                )[:500]

    return {
        "ok": bool(source) and not error,
        "entries": entries,
        "source": source,
        "error": error,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "catalog_url": CATALOG_URL,
        "help_url": CATALOG_HELP,
    }


# --- custom repository registry ----------------------------------------------------

def repositories() -> list[dict[str, Any]]:
    """User-added catalog repositories stored in the settings table."""
    try:
        raw = json.loads(db.get_setting(REPOSITORIES_SETTING, "[]") or "[]")
    except (TypeError, ValueError):
        raw = []
    if not isinstance(raw, list):
        raw = []
    result: list[dict[str, Any]] = []
    for item in raw[:MAX_REPOSITORIES]:
        if not isinstance(item, dict):
            continue
        identifier = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        url = str(item.get("url") or "").strip()
        if not identifier or not name or not url:
            continue
        result.append({
            "id": identifier[:40], "name": name[:80], "url": url[:500],
            "added_at": str(item.get("added_at") or ""),
        })
    return result


def _save_repositories(items: list[dict[str, Any]]) -> None:
    db.set_setting(REPOSITORIES_SETTING, json.dumps(items[:MAX_REPOSITORIES], sort_keys=True))


def validate_repository(url: Any) -> dict[str, Any]:
    """Test a repository URL before saving it: fetch and parse its catalog."""
    try:
        normalized = _normalize_catalog_url(url)
        entries = _from_catalog(
            _fetch(normalized, MAX_CATALOG_BYTES, accept=JSON_ACCEPT),
            repo={"url": normalized, "name": "Repository", "id": "check"},
        )
    except MarketplaceError as exc:
        return {"ok": False, "message": str(exc), "url": "", "count": 0, "entries": []}
    except Exception as exc:
        return {
            "ok": False, "message": f"Invalid catalog: {type(exc).__name__}: {exc}"[:400],
            "url": "", "count": 0, "entries": [],
        }
    if not entries:
        return {
            "ok": False,
            "message": "Repository is reachable but contains no valid plugin entries.",
            "url": normalized, "count": 0, "entries": [],
        }
    return {
        "ok": True,
        "message": f"Repository valid: {len(entries)} plugin(s) found.",
        "url": normalized, "count": len(entries), "entries": entries,
    }


def add_repository(name: Any, url: Any) -> dict[str, Any]:
    """Validate a custom repository, then persist it."""
    checked = validate_repository(url)
    if not checked["ok"]:
        return checked
    items = repositories()
    if len(items) >= MAX_REPOSITORIES:
        return {"ok": False, "message": f"At most {MAX_REPOSITORIES} repositories can be added."}
    if any(item["url"] == checked["url"] for item in items):
        return {"ok": False, "message": "This repository is already added."}
    label = str(name or "").strip()[:80] or urlparse(checked["url"]).hostname or "Custom"
    repo = {
        "id": secrets.token_hex(6), "name": label, "url": checked["url"],
        "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    items.append(repo)
    _save_repositories(items)
    return {
        "ok": True,
        "message": f"Added {label}: {checked['message']}",
        "repository": repo,
    }


def remove_repository(identifier: Any) -> dict[str, Any]:
    items = repositories()
    remaining = [item for item in items if item["id"] != str(identifier or "")]
    if len(remaining) == len(items):
        return {"ok": False, "message": "Repository not found."}
    _save_repositories(remaining)
    cache.delete(f"marketplace:repo:{identifier}")
    return {"ok": True, "message": "Removed the repository."}


def _load_custom(repo: dict[str, Any]) -> dict[str, Any]:
    try:
        entries = _from_catalog(
            _fetch(str(repo["url"]), MAX_CATALOG_BYTES, accept=JSON_ACCEPT),
            repo=repo,
        )
        return {
            "ok": True, "entries": entries, "source": "marketplace.json",
            "error": "", "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "repository": repo["name"], "repository_id": repo["id"],
            "count": len(entries),
        }
    except Exception as exc:
        return {
            "ok": False, "entries": [], "source": "", "error": str(exc)[:400],
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "repository": repo["name"], "repository_id": repo["id"], "count": 0,
        }


# --- aggregated catalog ------------------------------------------------------------

def catalog(*, force: bool = False) -> dict[str, Any]:
    """Official catalog plus every custom repository. Never raises to callers."""
    official = cache.get_or_set(
        "marketplace:catalog", CACHE_SECONDS, _load_catalog, force=force
    )
    entries = list(official.get("entries") or [])
    statuses: list[dict[str, Any]] = [{
        "id": OFFICIAL_ID, "name": OFFICIAL_NAME, "url": CATALOG_URL,
        "ok": bool(official.get("ok")), "count": len(entries),
        "error": str(official.get("error") or ""),
        "checked_at": str(official.get("checked_at") or ""),
        "official": True,
    }]
    for repo in repositories():
        try:
            result = cache.get_or_set(
                f"marketplace:repo:{repo['id']}", CACHE_SECONDS,
                lambda item=repo: _load_custom(item), force=force,
            )
        except Exception as exc:  # a broken cache backend must not break the page
            logger.warning("Custom marketplace repository {} failed: {}", repo["id"], exc)
            result = _load_custom(repo)
        entries.extend(result.get("entries") or [])
        statuses.append({
            "id": repo["id"], "name": repo["name"], "url": repo["url"],
            "ok": bool(result.get("ok")), "count": len(result.get("entries") or []),
            "error": str(result.get("error") or ""),
            "checked_at": str(result.get("checked_at") or ""),
            "official": False,
        })
    custom_ok = any(item["ok"] and not item["official"] for item in statuses)
    error = official.get("error") or ""
    if custom_ok and error:
        error = f"Official catalog unavailable; {len(statuses) - 1} custom repository/ies loaded."
    return {
        "ok": bool(official.get("ok")) or custom_ok,
        "entries": entries,
        "repositories": statuses,
        "source": str(official.get("source") or ""),
        "error": error,
        "checked_at": str(official.get("checked_at") or ""),
        "catalog_url": CATALOG_URL,
        "help_url": CATALOG_HELP,
    }


def available(*, force: bool = False) -> dict[str, Any]:
    """Catalog entries annotated with installed state and repository origin."""
    result = catalog(force=force)
    items: list[dict[str, Any]] = []
    for entry in result["entries"]:
        installed = plugins.get_plugin(entry["key"])
        item = dict(entry)
        item["installed"] = bool(installed)
        item["installed_version"] = str(installed["version"]) if installed else ""
        item["update_available"] = bool(
            installed
            and entry["version"]
            and version.compare(entry["version"], str(installed["version"])) > 0
        )
        item["compatible"] = (
            None if not entry["platforms"]
            else (host.HOST_OS in entry["platforms"])
        )
        items.append(item)
    items.sort(key=lambda item: (
        not item.get("official"), str(item["name"]).lower(),
        str(item.get("repository") or "").lower(),
    ))
    result["items"] = items
    return result


def find(key: str, repository_id: str | None = None) -> dict[str, Any]:
    """Look up one entry, optionally restricted to a chosen repository."""
    for entry in catalog()["entries"]:
        if entry["key"] != key:
            continue
        if repository_id and entry.get("repository_id") != repository_id:
            continue
        return entry
    if repository_id:
        raise MarketplaceError("Plugin not found in the selected repository.")
    raise MarketplaceError("Plugin not found in the marketplace catalog.")


def install(key: str, repository_id: str | None = None) -> dict[str, Any]:
    """Install or replace one marketplace plugin and return the installed row."""
    entry = find(key, repository_id)
    archive = str(entry["archive"])
    local_zip = None
    if entry.get("local_archive", True) and not archive.lower().startswith(
        ("http://", "https://")
    ):
        local_zip = (plugins.PLUGIN_ROOT / archive).resolve()
        if not local_zip.is_relative_to(plugins.PLUGIN_ROOT.resolve()):
            raise MarketplaceError("Archive path escapes the plugin repository.")
    if local_zip is not None and local_zip.is_file():
        data = local_zip.read_bytes()
        if not data or len(data) > MAX_ARCHIVE_BYTES:
            raise MarketplaceError("Local plugin archive is empty or too large.")
    else:
        data = _fetch(entry["url"], MAX_ARCHIVE_BYTES)
    # Skip conflict checks against the row we are about to replace.
    manifest = plugins.read_manifest(data, exclude_key=entry["key"])
    if manifest["key"] != entry["key"]:
        raise MarketplaceError(
            f"Catalog key '{entry['key']}' does not match archive key "
            f"'{manifest['key']}'."
        )
    existing = plugins.get_plugin(entry["key"])
    if existing and existing["builtin"]:
        raise MarketplaceError("Built-in plugins cannot be replaced from the marketplace.")
    saved: dict[str, Any] = {}
    if existing:
        # Keep everything the user may have edited on the Configure page.
        saved = {
            field: existing[field]
            for field in ("name", "description", "host", "port", "start_timeout", "config")
        }
        saved["enabled"] = existing["enabled"]
        # The caller stops a running service before reaching this point.
        plugins.uninstall_plugin(entry["key"])
    row = plugins.install_from_zip(data, Path(entry["archive"]).name or "plugin.zip")
    if saved:
        try:
            plugins.update_config(
                entry["key"], {k: v for k, v in saved.items() if k != "enabled"}
            )
        except plugins.PluginError as exc:
            # A new version may have changed its config schema; keep it disabled.
            plugins.set_enabled(entry["key"], False)
            raise MarketplaceError(
                f"Installed {entry['key']}, but old settings could not be restored: {exc}"
            ) from exc
        if saved["enabled"]:
            try:
                plugins.set_enabled(entry["key"], True)
            except plugins.PluginError as exc:
                # Requirement checks can fail transiently (e.g. the CLI is
                # installed outside a minimal PATH). Preserve the user's choice;
                # requirements are still enforced before a service starts and
                # the Plugins page shows what is missing.
                logger.warning(
                    "Restored {} as enabled after update; re-check failed: {}",
                    entry["key"], exc,
                )
                plugins.db.update_plugin(entry["key"], {"enabled": 1})
    # Re-read: restoring saved settings changes the row returned by install.
    return plugins.get_plugin(entry["key"]) or row
