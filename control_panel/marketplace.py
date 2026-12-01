"""Plugin marketplace catalog and downloads from the plugin repository.

The catalog is a small JSON file published in the plugin repository. When it is
missing, the repository root is listed through the GitHub API and every ``.zip``
there becomes a marketplace entry. Only HTTPS URLs on GitHub hosts are followed
and archives are capped at the same size as uploaded archives. HTTP request data
selects an entry from this catalog; it never becomes a URL, path or command.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse
from urllib.request import Request

from loguru import logger

try:
    from . import cache, host, http_client, plugins, version
except ImportError:  # when control_panel/ is on sys.path
    import cache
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

class MarketplaceError(Exception):
    """A catalog, download or install failure safe to show in the UI."""


def _fetch(url: str, limit: int, *, accept: str = "application/octet-stream") -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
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
            data = response.read(limit + 1)
    except Exception as exc:
        raise MarketplaceError(f"Could not reach the plugin repository: {exc}") from exc
    if not data or len(data) > limit:
        raise MarketplaceError("Repository response is empty or too large.")
    return data


def _download_url(name: str) -> str:
    """Resolve a catalog ``zip`` value to a trusted HTTPS download URL."""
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


def _entry(
    *, key: str, name: str, description: str, archive: str,
    version_text: str = "", platforms: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "name": name,
        "description": description[:400],
        "version": version_text[:40],
        "archive": archive,
        "url": _download_url(archive),
        "platforms": platforms or [],
    }


def _from_catalog(data: bytes) -> list[dict[str, Any]]:
    parsed = json.loads(data.decode("utf-8", errors="replace"))
    if isinstance(parsed, dict):
        raw_entries = parsed.get("plugins", parsed.get("entries", []))
    else:
        raw_entries = parsed
    if not isinstance(raw_entries, list):
        raise MarketplaceError("Catalog must contain a 'plugins' list.")
    entries: list[dict[str, Any]] = []
    for item in raw_entries:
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
        entries.append(_entry(
            key=key,
            name=str(item.get("name") or key),
            description=str(item.get("description") or ""),
            archive=archive,
            version_text=str(item.get("version") or ""),
            platforms=[str(value) for value in platforms],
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
    """Fetch the catalog from the remote repository with local fallbacks."""
    now = time.time()
    entries: list[dict[str, Any]] = []
    source = ""
    error = ""
    json_accept = "application/vnd.github+json, application/json"
    try:
        entries = _from_catalog(_fetch(CATALOG_URL, MAX_CATALOG_BYTES, accept=json_accept))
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
                    _fetch(CONTENTS_API, MAX_CATALOG_BYTES, accept=json_accept)
                )
                if not entries:
                    # Archives are published under archives/ rather than root.
                    entries = _from_repository(
                        _fetch(ARCHIVES_API, MAX_CATALOG_BYTES, accept=json_accept),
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

    result = {
        "ok": bool(source) and not error,
        "entries": entries,
        "source": source,
        "error": error,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "catalog_url": CATALOG_URL,
        "help_url": CATALOG_HELP,
    }
    return result


def catalog(*, force: bool = False) -> dict[str, Any]:
    """Fetch and cache the available plugins. Never raises to the caller.

    The shared cache is in-process by default and optionally Redis/Valkey.
    """
    return cache.get_or_set(
        "marketplace:catalog", CACHE_SECONDS, _load_catalog, force=force
    )


def available(*, force: bool = False) -> dict[str, Any]:
    """Catalog entries annotated with the locally installed version."""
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
    items.sort(key=lambda item: str(item["name"]).lower())
    result["items"] = items
    return result


def find(key: str) -> dict[str, Any]:
    """Look up one catalog entry (request keys are matched against the catalog)."""
    for entry in catalog()["entries"]:
        if entry["key"] == key:
            return entry
    raise MarketplaceError("Plugin not found in the marketplace catalog.")


def install(key: str) -> dict[str, Any]:
    """Install or replace one marketplace plugin and return the installed row."""
    entry = find(key)
    archive = str(entry["archive"])
    filename = Path(archive).name
    if archive.lower().startswith(("http://", "https://")):
        local_zip = None
    else:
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
