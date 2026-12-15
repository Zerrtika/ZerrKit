"""Sanic web UI for ZerrKit - Power User Toolkit: control host-machine services and plugins.

Binds to 127.0.0.1 by default and has no authentication until it is enabled in
Settings (see auth.py). Storage defaults to SQLite and may use PostgreSQL or
MySQL via ZKIT_DB_* env vars (see db.py); process control lives in services.py.
Route work is synchronous (DB/process calls), so handlers run in worker threads
to keep Sanic's event loop responsive.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import ipaddress
import json
import logging
import mimetypes
import os
import re
import secrets
import signal
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from sanic import Sanic
from sanic.exceptions import NotFound, PayloadTooLarge
from sanic.response import HTTPResponse, redirect as redirect_response

try:
    import ai
    import auth
    import cache
    import central_logger
    import db
    import host
    import logging_setup
    import marketplace
    import node_deploy
    import nodes
    import paths
    import scheduler
    import settings
    import spider
    import version
    from loguru import logger
    from marketplace import MarketplaceError
    from plugins import PluginError
    from services import (
        clear_log,
        get_service,
        read_log,
        restart,
        start,
        status,
        statuses,
        stop,
    )
    import plugins
except ImportError:  # when imported as a package (python -m control_panel.app)
    from . import (
        ai, auth, cache, central_logger, db, host, logging_setup, marketplace,
        node_deploy, nodes, paths, scheduler, settings, spider, version,
    )
    from loguru import logger
    from .marketplace import MarketplaceError
    from .plugins import PluginError
    from .services import (
        clear_log,
        get_service,
        read_log,
        restart,
        start,
        status,
        statuses,
        stop,
    )
    from . import plugins

HERE = paths.resource_root() / "control_panel"
TEMPLATES = HERE / "templates"
STATIC_DIR = HERE / "static"
ACTIONS = {"start": start, "stop": stop, "restart": restart}
MAX_UPLOAD_BYTES = 21 * 1024 * 1024
PLUGIN_ACTIONS = {"enable", "disable", "uninstall", "configure"}

app = Sanic("ZerrKit")
# Set by main(); used to tell a node worker where to report job results.
_PANEL_URL: str = ""
app.config.MOTD = False
# TouchUp rewrites route source with inspect.getsource(); source files are not
# available in the frozen one-file build, so keep it off in every launch mode.
app.config.TOUCHUP = False
app.config.REQUEST_MAX_SIZE = MAX_UPLOAD_BYTES
# Sanic's own startup/info logs are noise in the non-verbose TUI; errors stay on.
for _name in tuple(logging.root.manager.loggerDict):
    if _name == "sanic" or _name.startswith("sanic."):
        logging.getLogger(_name).setLevel(logging.ERROR)

_SECURE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

# Per-request CSP nonce. asyncio.to_thread copies contextvars, so page builders
# running in worker threads can safely read the same nonce.
_CSP_NONCE: ContextVar[str] = ContextVar("zbc_csp_nonce", default="")
_INLINE_SCRIPT_RE = re.compile(r"<script(?![^>]*\bnonce=)(?![^>]*\bsrc=)([^>]*)>")


def _content_security_policy(nonce: str) -> str:
    return (
        "default-src 'self'; base-uri 'self'; object-src 'none'; "
        "frame-ancestors 'none'; form-action 'self'; "
        f"script-src 'self' 'nonce-{nonce}'; "
        "script-src-attr 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: https: http:; "
        "font-src 'self' data:; connect-src 'self'"
    )


def _with_nonce(page: str) -> str:
    nonce = _CSP_NONCE.get()
    if not nonce:
        return page
    safe = html.escape(nonce, quote=True)
    return _INLINE_SCRIPT_RE.sub(lambda match: f'<script nonce="{safe}"{match.group(1)}>', page)


def _apply_cors(response: HTTPResponse, origin: str) -> None:
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    response.headers["Access-Control-Max-Age"] = "600"
    vary = response.headers.get("Vary", "")
    response.headers["Vary"] = "Origin" if not vary else f"{vary}, Origin"


def _response(
    body: bytes, content_type: str, status: int = 200,
    *, headers: dict[str, str] | None = None,
) -> HTTPResponse:
    combined = dict(_SECURE_HEADERS)
    if headers:
        combined.update(headers)
    return HTTPResponse(body=body, status=status, content_type=content_type, headers=combined)


# Caches are keyed by the resolved path string and bounded. A changed file is
# picked up after an app restart (development expectation); 404/OSError handling
# stays with the callers because read_bytes/read_text still raise as before.
@lru_cache(maxsize=64)
def _cached_static_bytes(path: str) -> bytes:
    return Path(path).read_bytes()


@lru_cache(maxsize=64)
def _cached_text(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def _html_page(page: str) -> HTTPResponse:
    return _response(page.encode("utf-8"), "text/html; charset=utf-8")


def _json(payload: dict, status: int = 200) -> HTTPResponse:
    return _response(
        json.dumps(payload, indent=2).encode("utf-8"), "application/json; charset=utf-8",
        status=status,
    )


def _text(value: str) -> HTTPResponse:
    return _response(value.encode("utf-8"), "text/plain; charset=utf-8")


def _not_found() -> HTTPResponse:
    return _response(b"Not found", "text/plain; charset=utf-8", status=404)


def _too_large() -> HTTPResponse:
    return _response(b"Upload too large", "text/plain; charset=utf-8", status=413)


def _download(value: str, filename: str) -> HTTPResponse:
    return _download_bytes(value.encode("utf-8"), filename, "text/plain; charset=utf-8")


def _download_bytes(body: bytes, filename: str, content_type: str) -> HTTPResponse:
    return _response(
        body, content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _redirect(location: str) -> HTTPResponse:
    return redirect_response(location, status=303, headers=dict(_SECURE_HEADERS))


def _flash(ok: bool, message: str, location: str = "/plugins") -> HTTPResponse:
    target = location + ("&" if "?" in location else "?") + urlencode(
        {"msg": ("ok" if ok else "err") + "::" + message}
    )
    return _redirect(target)


def _query(request) -> dict[str, list[str]]:
    """Sanic query args as the plain dict-of-lists plugin handlers expect."""
    return {str(key): [str(value) for value in values] for key, values in request.args.items()}


def _form(request) -> dict[str, list[str]]:
    """Sanic form fields as a plain dict-of-lists."""
    return {str(key): [str(value) for value in values] for key, values in request.form.items()}


def _field(form: dict[str, list[str]], name: str, default: str = "") -> str:
    values = form.get(name)
    return values[0] if values else default


async def _work(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a blocking helper off the event loop."""
    return await asyncio.to_thread(fn, *args, **kwargs)


# Set by app.main() or the TUI's ServerController so a bind-IP change can
# restart the in-process server after the redirect has been sent.
_restart_callback: Callable[[str], None] | None = None


def set_restart_callback(callback: Callable[[str], None] | None) -> None:
    """Register (or clear) the handler called when the bind IP changes."""
    global _restart_callback
    _restart_callback = callback


def _schedule_restart(host: str) -> None:
    """Restart on a short delay so the HTTP redirect reaches the browser first."""
    callback = _restart_callback
    if callback is None:
        return

    def run() -> None:
        time.sleep(0.4)
        try:
            callback(host)
        except Exception:
            logger.exception("Automatic restart after bind IP change failed")

    threading.Thread(target=run, name="bind-ip-restart", daemon=True).start()


def _interrupt(_signum, _frame):
    raise KeyboardInterrupt


# --- shared HTML helpers -------------------------------------------------------

def _notice(query: dict[str, list[str]]) -> str:
    raw = query.get("msg", [""])[0]
    kind, _, message = raw.partition("::")
    if kind in {"ok", "err"} and message:
        alert_kind = "success" if kind == "ok" else "error"
        role = "status" if kind == "ok" else "alert"
        return (
            f'<div role="{role}" class="alert alert-{alert_kind} mb-4">'
            f"{html.escape(message)}</div>"
        )
    return ""


def _human_size(size: int) -> str:
    """Short readable size for the maintenance page."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _same_host(left: str, right: str) -> bool:
    """Compare two bind addresses (``localhost`` treated as IPv4 loopback)."""
    a, b = left.strip().lower(), right.strip().lower()
    if a == b:
        return True
    if a == "localhost":
        a = "127.0.0.1"
    if b == "localhost":
        b = "127.0.0.1"
    try:
        return ipaddress.ip_address(a) == ipaddress.ip_address(b)
    except ValueError:
        return False


def _bind_suggestion_attrs(address: str | None) -> str:
    """Button attributes for a detected bind IP suggestion."""
    if address:
        safe = html.escape(address, quote=True)
        return f'data-bind-ip="{safe}" title="{safe}"'
    return 'disabled title="No address detected on this host"'


def _nav(active: str, plugin_pages: list[dict]) -> str:
    """Collapsible icon menu rendered inside the drawer's drawer-side element."""

    def icon(paths: str) -> str:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
            'stroke-linejoin="round" stroke-linecap="round" stroke-width="2" '
            'fill="none" stroke="currentColor" class="my-1.5 inline-block size-4">'
            + paths
            + "</svg>"
        )

    def item(path: str, label: str, name: str, paths: str) -> str:
        marker = " menu-active" if name == active else ""
        tip = html.escape(label, quote=True)
        safe_path = html.escape(path, quote=True)
        return f'''        <li>
          <a href="{safe_path}" class="is-drawer-close:tooltip is-drawer-close:tooltip-right{marker}" data-tip="{tip}">
            {icon(paths)}
            <span class="is-drawer-close:hidden">{label}</span>
          </a>
        </li>'''

    home = (
        '<path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"></path>'
        '<path d="M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999'
        'A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path>'
    )
    grid = "".join(
        f'<rect x="{x}" y="{y}" width="7" height="7" rx="1"></rect>'
        for y in (3, 14)
        for x in (3, 14)
    )
    code = '<path d="M8 4l-4 8 4 8"></path><path d="M16 4l4 8-4 8"></path>'
    activity = '<path d="M3 12h4l3-8 4 16 3-8h4"></path>'
    wrench = (
        '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.8-3.8'
        'a6 6 0 0 1-7.9 7.9l-6.9 6.9a2.1 2.1 0 0 1-3-3l6.9-6.9a6 6 0 0 1 7.9-7.9z"></path>'
    )
    chip = (
        '<rect x="6" y="6" width="12" height="12" rx="2"></rect>'
        '<path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"></path>'
    )
    listing = '<path d="M8 6h13M8 12h13M8 18h13"></path><path d="M3 6h.01M3 12h.01M3 18h.01"></path>'
    document = (
        '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>'
        '<path d="M14 2v6h6M8 13h8M8 17h8"></path>'
    )
    sliders = (
        '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3"></path>'
        '<path d="M1 14h6M9 8h6M17 16h6"></path>'
    )
    sparkles = (
        '<path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9z"></path>'
        '<path d="M19 15l.7 1.8L21.5 17.5l-1.8.7L19 20l-.7-1.8L16.5 17.5l1.8-.7z"></path>'
    )
    clock = (
        '<circle cx="12" cy="12" r="9"></circle>'
        '<path d="M12 7v5l3 2"></path>'
    )
    plugin_icons = {"chip": chip, "list": listing}

    # Plugin page names are namespaced so they can never collide with core
    # nav names (e.g. a plugin page called "services" vs the old Home item).
    def page_marker(page: dict) -> str:
        return f"plugin:{page['key']}:{page['name']}"

    def page_item(page: dict) -> str:
        return item(
            str(page["path"]),
            str(page.get("nav") or page.get("title") or page["name"]),
            page_marker(page),
            plugin_icons.get(str(page.get("icon") or ""), activity),
        )

    def group_item(group: str, pages: list[dict]) -> str:
        # Page keys are stored alphabetically, so use their explicit order.
        ordered = sorted(pages, key=lambda page: (
            int(page.get("order") or 0), str(page.get("path") or "")
        ))
        children = "\n".join(page_item(page) for page in ordered)
        opened = " open" if any(page_marker(page) == active for page in pages) else ""
        title = html.escape(group, quote=True)
        return f'''        <li>
          <details{opened}>
            <summary title="{title}">{icon(chip)}
              <span class="is-drawer-close:hidden">{html.escape(group)}</span>
            </summary>
            <ul>{children}</ul>
          </details>
        </li>'''

    def dropdown(
        label: str, paths: str, children: str, *, opened: bool = False,
        data_attr: str = "",
    ) -> str:
        title = html.escape(label, quote=True)
        return f'''        <li>
          <details{" open" if opened else ""}{data_attr}>
            <summary title="{title}">{icon(paths)}
              <span class="is-drawer-close:hidden">{html.escape(label)}</span>
            </summary>
            <ul>{children}</ul>
          </details>
        </li>'''

    plugins_menu = dropdown(
        "Plugins", grid,
        "\n".join((
            item("/plugins", "Installed", "plugins", grid),
            item("/plugins/marketplace", "Marketplace", "marketplace", listing),
            item("/plugins/install", "Install from archive", "install", document),
        )),
        opened=active in {"plugins", "install", "marketplace"},
    )

    # System Monitor's dashboard pages live in the Maintenance menu rather
    # than as top-level links; the core owns that layout, not the plugin.
    maintenance_pages = sorted(
        [
            page for page in plugin_pages
            if str(page.get("path")) in {"/resources", "/processes"}
        ],
        key=lambda page: 0 if page["path"] == "/resources" else 1,
    )
    maintenance_items = "\n".join(
        item(
            str(page["path"]),
            "List processes" if page["path"] == "/processes" else "Resources",
            page_marker(page),
            listing if page["path"] == "/processes" else activity,
        )
        for page in maintenance_pages
    )

    # Other plugin pages that declare a `group` become nested dropdowns inside
    # Toolkits. Ungrouped pages keep their flat placement. Enabled plugins may
    # also contribute extra items through the `toolkits` hook.
    grouped: dict[str, list[dict]] = {}
    flat_items: list[str] = []
    for page in plugin_pages:
        if not page.get("nav") or page in maintenance_pages:
            continue
        group = str(page.get("group") or "")
        if group:
            grouped.setdefault(group, []).append(page)
        else:
            flat_items.append(page_item(page))
    toolkit_children = "\n".join(
        [group_item(group, pages) for group, pages in grouped.items()]
        + ["          {{HOOK:toolkits}}"]
    )
    # An empty dropdown is noise: show it only when a plugin group or an enabled
    # toolkits hook can actually contribute items.
    if grouped or plugins.plugin_hooks("toolkits"):
        toolkits_menu = dropdown(
            "Toolkits", chip, toolkit_children,
            opened=any(
                page_marker(page) == active
                for pages in grouped.values() for page in pages
            ),
            data_attr=' data-toolkits-menu',
        )
    else:
        toolkits_menu = ""

    maintenance_menu = dropdown(
        "Maintenance", wrench,
        "\n".join((
            item("/settings", "Settings", "settings", sliders),
            item("/maintenance", "Update", "maintenance", wrench),
            item("/applog", "App Logs", "applog", document),
            maintenance_items,
        )),
        opened=(
            active in {"settings", "maintenance", "applog"}
            or any(page_marker(page) == active for page in maintenance_pages)
        ),
    )

    # The sidebar hook sits directly below Plugins; Bookmarks uses it for its
    # own top-level dropdown. Kept outside the f-string so the double braces
    # survive to _render_hooks().
    sidebar_hook = "{{HOOK:sidebar}}"

    return f"""    <div class="flex min-h-full flex-col items-start bg-base-200 is-drawer-close:w-14 is-drawer-open:w-72">
      <ul class="menu w-full grow">
        <li class="menu-title"><span class="is-drawer-close:hidden">Navigation</span></li>
{item("/", "Home", "home", home)}
{plugins_menu}
{sidebar_hook}
{item("/ai", "AI Manager", "ai", sparkles)}
{item("/scheduler", "Scheduler", "scheduler", clock)}
{toolkits_menu}
{chr(10).join(flat_items)}
{maintenance_menu}
        <li class="menu-title mt-4"><span class="is-drawer-close:hidden">Links</span></li>
{item("/api/status", "JSON status", "status", code)}
{item("/health", "Health", "health", activity)}
      </ul>
    </div>"""


_HOOK_RE = re.compile(r"\{\{HOOK:([a-z][a-z0-9_]*)\}\}")


def _render_hooks(content: str, query: dict[str, list[str]]) -> str:
    """Replace ``{{HOOK:name}}`` markers with templates from enabled plugins."""

    def replace(match: re.Match) -> str:
        hook_name = match.group(1)
        rendered_parts: list[str] = []
        for hook in plugins.plugin_hooks(hook_name):
            try:
                module = plugins.load_page_module(hook["key"])
                values: dict[str, Any] = {}
                handler_name = hook.get("handler")
                if handler_name:
                    handler = getattr(module, str(handler_name), None)
                    if callable(handler):
                        values = handler(query) or {}
                template = plugins.page_template_path(
                    hook["key"], str(hook["template"])
                )
                fragment = _cached_text(str(template.resolve()))
                for token, value in values.items():
                    fragment = fragment.replace(str(token), str(value))
                rendered_parts.append(fragment)
            except (plugins.PluginError, OSError, ValueError) as exc:
                logger.warning("Hook {} from {} failed: {}", hook_name, hook["key"], exc)
            except Exception:
                logger.exception("Unexpected error in hook {} from {}", hook_name, hook["key"])
        return "".join(rendered_parts)

    return _HOOK_RE.sub(replace, content)


def _render_page(
    template: Path, replacements: dict[str, str], *, active: str,
    query: dict[str, list[str]], live_sections: str = "",
) -> str:
    content = _cached_text(str(template.resolve()))
    for token, value in replacements.items():
        content = content.replace(token, value)
    shell = _cached_text(str((TEMPLATES / "page.html").resolve()))
    page_links = plugins.plugin_pages()
    bind = settings.bind_host()
    loopback = settings.is_loopback(bind)
    if auth.enabled():
        access_note = "Authentication is enabled; sign in to control services and plugins."
    elif loopback:
        access_note = "Local-only control surface for plugins on this machine. No login, no remote access."
    else:
        access_note = (
            f"Bound to {html.escape(bind)}. There is no authentication — "
            "keep this off untrusted networks."
        )
    auth_controls = ""
    if auth.enabled():
        auth_controls = (
            f'<span class="badge badge-soft badge-info">{html.escape(auth.username())}</span>'
            '<form method="post" action="/auth/logout" class="inline">'
            '<button class="btn btn-ghost btn-xs" type="submit">Log out</button></form>'
        )
    # The navbar badge needs a small usage sample on every page; page-specific
    # sections are added only by the pages that render them. One shared poll
    # serves all of them instead of one request per widget.
    sections = [part.strip() for part in live_sections.split(",") if part.strip()]
    if "usage" not in sections:
        sections.append("usage")
    live_pages = {"status", "processes", "log"} & set(sections)
    values = {
        "{{CONTENT}}": content,
        "{{NAV}}": _nav(active, page_links),
        "{{DRAWER_CLASS}}": " lg:drawer-open" if settings.sidebar_open() else "",
        "{{DRAWER_CHECKED}}": " checked" if settings.sidebar_open() else "",
        "{{LIVE_SECTIONS}}": html.escape(",".join(sections), quote=True),
        "{{REFRESH_NOTE}}": "Live data on this page refreshes every 5 seconds."
        if live_pages else "",
        "{{NOTICE}}": _notice(query),
        "{{HOST_OS}}": host.display_name(),
        "{{GENERATED}}": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "{{YEAR}}": str(datetime.now().year),
        "{{BIND_CLASS}}": "badge-soft badge-success" if loopback else "badge-soft badge-warning",
        "{{BIND_TEXT}}": "Local only" if loopback else "Exposed: " + html.escape(bind),
        "{{ACCESS_NOTE}}": access_note,
        "{{AUTH_CONTROLS}}": auth_controls,
    }
    for token, value in values.items():
        shell = shell.replace(token, value)
    return _with_nonce(_render_hooks(shell, query))


def _not_found_page(query: dict[str, list[str]]) -> HTTPResponse:
    """Render a themed 404 for browser navigation; keep APIs plain-text."""
    try:
        page = _render_page(
            TEMPLATES / "not_found.html", {}, active="", query=query,
        )
    except Exception:
        logger.exception("Failed to render the 404 page")
        return _not_found()
    return _response(page.encode("utf-8"), "text/html; charset=utf-8", status=404)


def _not_found_for(request) -> HTTPResponse:
    """Themed 404 for browser navigation, plain text for APIs and other clients."""
    if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
        return _not_found_page(_query(request))
    return _not_found()


# --- widgets -------------------------------------------------------------------

def _render_card(item: dict) -> str:
    key = html.escape(str(item["key"]), quote=True)
    raw_name = str(item["name"])
    name = html.escape(raw_name)
    name_attr = html.escape(raw_name, quote=True)
    description = html.escape(str(item["description"]))
    directory = html.escape(str(item["directory"]))
    address = html.escape(str(item.get("address") or f"{item['host']}:{item['port']}"))
    pid = html.escape(str(item["pid"])) if item["pid"] is not None else "—"
    started = html.escape(str(item["started_at"])) if item["started_at"] else "—"
    running = bool(item["running"])
    badge_class = "badge badge-soft badge-success" if running else "badge badge-soft badge-error"
    badge_text = "Running" if running else "Stopped"
    start_disabled = " disabled" if running else ""
    restart_disabled = "" if running else " disabled"
    stop_disabled = "" if running else " disabled"

    return f"""      <article class="card card-border bg-base-100 min-w-0" data-service="{key}">
        <div class="card-body">
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 class="card-title">{name}</h2>
              <p class="text-sm text-base-content/60">Address: <code class="break-all" data-role="address">{address}</code></p>
            </div>
            <span class="{badge_class}" data-role="badge">{badge_text}</span>
          </div>
          <details class="collapse collapse-arrow bg-base-200" data-role="details">
            <summary class="collapse-title text-sm font-medium">Details</summary>
            <div class="collapse-content text-sm">
              <dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
                <dt class="text-base-content/60">Description</dt><dd>{description}</dd>
                <dt class="text-base-content/60">PID</dt><dd data-role="pid">{pid}</dd>
                <dt class="text-base-content/60">Since</dt><dd data-role="started">{started}</dd>
                <dt class="text-base-content/60">Source</dt><dd class="break-all"><code>{directory}</code></dd>
              </dl>
            </div>
          </details>
          <div class="card-actions flex-wrap">
            <form method="post" action="/service/{key}/start">
              <button type="submit" class="btn btn-sm" data-action="start"{start_disabled}>Start</button>
            </form>
            <form method="post" action="/service/{key}/restart">
              <button type="submit" class="btn btn-sm btn-warning" data-action="restart" data-confirm="Restart {name_attr}?"{restart_disabled}>Restart</button>
            </form>
            <form method="post" action="/service/{key}/stop">
              <button type="submit" class="btn btn-sm btn-error" data-action="stop" data-confirm="Stop {name_attr}?"{stop_disabled}>Stop</button>
            </form>
            <button type="button" class="btn btn-sm btn-ghost" data-log-key="{key}" data-log-name="{name_attr}">View log</button>
            <a class="btn btn-sm btn-ghost" href="/plugins/{key}/configure">Configure</a>
          </div>
        </div>
      </article>"""


def _render_plugin_cards(rows: list[dict], snapshots: dict[str, dict]) -> str:
    if not rows:
        return (
            '<p class="sm:col-span-2 xl:col-span-3">No plugins are installed. '
            '<a class="link" href="/plugins/install">Install one</a>.</p>'
        )
    out: list[str] = []
    for row in rows:
        key = html.escape(str(row["key"]), quote=True)
        name = html.escape(str(row["name"]))
        name_attr = html.escape(str(row["name"]), quote=True)
        description = html.escape(str(row["description"]))
        version = html.escape(str(row["version"]))
        author = html.escape(str(row["author"]))
        is_service = str(row.get("plugin_type", "service")) == "service"
        source = html.escape(str(row["rel_dir"]))
        compatible = plugins.is_compatible(row)
        missing = plugins.missing_requirements(row)
        enabled = bool(row["enabled"]) and compatible
        item = snapshots.get(row["key"], {})
        running = bool(item.get("running")) and enabled

        platform_badges = " ".join(
            '<span class="badge badge-sm '
            + ("badge-soft badge-success" if os_name == host.HOST_OS else "badge-ghost")
            + f'" title="Supported: {html.escape(host.display_name(os_name), quote=True)}">'
            + html.escape(host.display_name(os_name))
            + "</span>"
            for os_name in plugins.supported_platforms(row)
        ) or '<span class="text-xs text-base-content/60">none</span>'

        checks = plugins.host_requirements(row)
        requirement_badges = " ".join(
            f'<span class="badge badge-sm badge-soft '
            f'{"badge-success" if check["satisfied"] else "badge-error"}" '
            f'title="{html.escape(check["command"], quote=True)} — '
            f'{"found on PATH" if check["satisfied"] else "not found on PATH"}">'
            f'{"Yes" if check["satisfied"] else "No"} '
            f'{html.escape(check["name"])}</span>'
            for check in checks
        ) or '<span class="text-xs text-base-content/60">none</span>'

        if not compatible:
            enabled_badge = '<span class="badge badge-sm badge-soft badge-warning">Incompatible</span>'
        elif enabled:
            enabled_badge = '<span class="badge badge-sm badge-soft badge-success">Enabled</span>'
        else:
            enabled_badge = '<span class="badge badge-sm badge-soft badge-ghost">Disabled</span>'
        # Services have a separate running state worth showing. Dashboard plugins
        # do not: the Enabled/Disabled badge above already says everything.
        state_badge = ""
        if is_service:
            state_badge = (
                '<span class="badge badge-sm badge-soft badge-success">Running</span>'
                if running else
                '<span class="badge badge-sm badge-soft badge-error">Stopped</span>'
            )
        warnings = []
        if not compatible:
            warnings.append(
                '<div class="text-xs text-warning">Not compatible with '
                + html.escape(host.display_name()) + '.</div>'
            )
        if missing:
            warnings.append(
                '<div class="text-xs text-warning">Missing: '
                + html.escape(", ".join(missing)) + '.</div>'
            )
        if enabled:
            detail = "Its service will be stopped." if is_service else "Its pages will be hidden."
            toggle = (
                f'<form method="post" action="/plugins/{key}/disable">'
                '<button type="submit" class="btn btn-sm" '
                f'data-confirm="Disable {name_attr}? {detail}">'
                "Disable</button></form>"
            )
        elif compatible and not missing:
            toggle = (
                f'<form method="post" action="/plugins/{key}/enable">'
                '<button type="submit" class="btn btn-sm btn-primary">Enable</button></form>'
            )
        else:
            reason = (
                f"Not compatible with {host.display_name()}."
                if not compatible else "Missing host requirements: " + ", ".join(missing)
            )
            toggle = (
                '<button type="button" class="btn btn-sm" disabled '
                f'title="{html.escape(reason, quote=True)}">Enable</button>'
            )
        builtin = '<span class="badge badge-ghost badge-xs">built-in</span>' if row["builtin"] else ""
        plugin_type = row.get("plugin_type", "service")
        type_badge = (
            "" if plugin_type == "service"
            else f'<span class="badge badge-ghost badge-xs">{html.escape(str(plugin_type))}</span>'
        )
        out.append(f"""      <article class="card card-border bg-base-100" data-plugin="{key}">
        <div class="card-body gap-3">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div class="min-w-0">
              <h3 class="card-title text-base break-words">{name} {builtin}{type_badge}</h3>
              <p class="text-xs text-base-content/60">
                <code>{key}</code> &middot; v{version} &middot; {author or '—'}
              </p>
            </div>
            <div class="flex flex-col items-end gap-1">
              {enabled_badge}
              {state_badge}
            </div>
          </div>
          <p class="text-sm break-words">{description}</p>
          <dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-2 text-sm">
            <dt class="text-base-content/60">Platforms</dt>
            <dd><div class="flex flex-wrap gap-1">{platform_badges}</div></dd>
            <dt class="text-base-content/60">Requirements</dt>
            <dd><div class="flex flex-wrap gap-1">{requirement_badges}</div></dd>
            <dt class="text-base-content/60">Source</dt>
            <dd class="break-all"><code class="text-xs">{source}</code></dd>
          </dl>
          {''.join(warnings)}
          <div class="card-actions flex-wrap gap-2">
            {toggle}
            <a class="btn btn-sm btn-ghost" href="/plugins/{key}/configure">Configure</a>
            <form method="post" action="/plugins/{key}/uninstall">
              <button type="submit" class="btn btn-sm btn-error" data-confirm="Uninstall {name_attr}?">Uninstall</button>
            </form>
          </div>
        </div>
      </article>""")
    return "\n".join(out)


def _render_config_form(row: dict) -> str:
    key = html.escape(str(row["key"]), quote=True)
    name = html.escape(str(row["name"]), quote=True)
    description = html.escape(str(row["description"]))
    config = html.escape(str(row["config"]))
    timeout = html.escape(str(row["start_timeout"]), quote=True)
    source = plugins.source_settings(row)
    source_host = html.escape(str(source["source_host"]), quote=True)
    source_port = html.escape(str(source["source_port"]), quote=True)
    forward = plugins.forward_settings(row)
    target_host = html.escape(str(forward["target_host"]), quote=True)
    target_port = html.escape(str(forward["target_port"]), quote=True)
    launcher = html.escape(str(plugins.platform_entry(row).get("launcher") or "—"))
    checks = plugins.host_requirements(row)
    requirements = ", ".join(
        f"{'Yes' if check['satisfied'] else 'No'}: {check['name']}" for check in checks
    ) or "none"
    json_config_field = (
        '          <label class="form-control w-full">\n'
        '            <span class="label-text">Advanced plugin config (JSON object)</span>\n'
        f'            <textarea class="textarea textarea-sm w-full font-mono" name="config" rows="5">{config}</textarea>\n'
        '          </label>'
        if bool(row.get("show_json_config", 1)) else ""
    )
    is_service = str(row.get("plugin_type", "service")) == "service"
    service_fields = "" if not is_service else f"""          <div class="grid gap-4 sm:grid-cols-2">
            <label class="form-control">
              <span class="label-text">Source host</span>
              <input class="input input-sm w-full" type="text" name="source_host" maxlength="100" placeholder="127.0.0.1" value="{source_host}">
            </label>
            <label class="form-control">
              <span class="label-text">Source port</span>
              <input class="input input-sm w-full" type="number" name="source_port" min="1" max="65535" placeholder="49211" value="{source_port}">
            </label>
          </div>
          <div class="grid gap-4 sm:grid-cols-2">
            <label class="form-control">
              <span class="label-text">Target host</span>
              <input class="input input-sm w-full" type="text" name="target_host" maxlength="100" placeholder="target host" value="{target_host}">
            </label>
            <label class="form-control">
              <span class="label-text">Target port</span>
              <input class="input input-sm w-full" type="number" name="target_port" min="1" max="65535" placeholder="target port" value="{target_port}">
            </label>
          </div>
          <label class="form-control w-full max-w-xs">
            <span class="label-text">Start timeout (s)</span>
            <input class="input input-sm w-full" type="number" name="start_timeout" min="1" max="120" step="0.5" required value="{timeout}">
          </label>"""
    detail_fields = "" if not is_service else (
        f'          <p class="break-all"><span class="text-base-content/60">Launcher ({html.escape(host.display_name())}):</span> <code>{launcher}</code></p>\n'
        f'          <p><span class="text-base-content/60">Requirements:</span> {html.escape(requirements)}</p>\n'
    )
    detail_note = (
        "Source and target addresses are used by proxy plugins; all are empty by default. Set them before starting, then restart the service after a change."
        if is_service else
        "Dashboard plugin: it has no launcher or service state — enable or disable it to show or hide its pages."
    )
    return f"""    <div class="grid gap-6 lg:grid-cols-[1fr_18rem]">
      <form method="post" action="/plugins/{key}/configure" class="card card-border bg-base-100">
        <div class="card-body gap-4">
          <h2 class="card-title">Settings</h2>
          <label class="form-control w-full">
            <span class="label-text">Name</span>
            <input class="input input-sm w-full" type="text" name="name" maxlength="200" required value="{name}">
          </label>
          <label class="form-control w-full">
            <span class="label-text">Description</span>
            <textarea class="textarea textarea-sm w-full" name="description" rows="3" maxlength="1000">{description}</textarea>
          </label>
{service_fields}
{json_config_field}
          <div class="card-actions">
            <button type="submit" class="btn btn-primary btn-sm">Save settings</button>
            <a class="btn btn-sm btn-ghost" href="/plugins">Back to plugins</a>
          </div>
        </div>
      </form>
      <aside class="card card-border bg-base-100 h-fit">
        <div class="card-body text-sm">
          <h2 class="card-title text-base">Plugin details</h2>
          <p><span class="text-base-content/60">Key:</span> <code>{html.escape(str(row['key']))}</code></p>
          <p><span class="text-base-content/60">Version:</span> {html.escape(str(row['version']))}</p>
          <p><span class="text-base-content/60">Author:</span> {html.escape(str(row['author']) or '—')}</p>
          <p><span class="text-base-content/60">Platforms:</span> {html.escape(plugins.compatibility_label(row))}</p>
          <p><span class="text-base-content/60">Type:</span> {html.escape(str(row.get('plugin_type', 'service')))}</p>
{detail_fields}          <p class="break-all"><span class="text-base-content/60">Source:</span> <code>{html.escape(str(row['rel_dir']))}</code></p>
          <p><span class="text-base-content/60">Installed:</span> {html.escape(str(row['installed_at']))}</p>
          <p class="text-base-content/60">{detail_note}</p>
        </div>
      </aside>
    </div>"""


# --- AI Manager -----------------------------------------------------------------

def _ai_url(
    provider: str, sort: str = "", direction: str = "", refresh: bool = False
) -> str:
    params: dict[str, str] = {"provider": provider}
    if sort:
        params["sort"] = sort
    if direction:
        params["dir"] = direction
    if refresh:
        params["refresh"] = "1"
    return html.escape("/ai?" + urlencode(params), quote=True)


def _render_ai_tabs(provider: dict) -> str:
    tabs: list[str] = []
    for info in ai.providers():
        key = str(info["key"])
        active = key == provider["key"]
        css = "btn btn-sm btn-active" if active else "btn btn-sm btn-ghost"
        tabs.append(
            f'<a class="{css}" href="{_ai_url(key)}">'
            f"{html.escape(str(info['label']))}</a>"
        )
    return '<div class="join">' + "".join(tabs) + "</div>"


def _render_ai_key_form(config: dict) -> str:
    provider = html.escape(str(config["provider"]), quote=True)
    label = html.escape(str(config["label"]))
    base_field = ""
    if not config["fixed_base_url"]:
        base = html.escape(str(config["base_url"]), quote=True)
        base_field = f"""          <label class="form-control w-full">
            <span class="label-text">Base URL</span>
            <input class="input input-sm w-full" type="url" name="base_url" maxlength="300" required value="{base}" placeholder="https://api.openai.com/v1">
            <span class="label-text-alt">The panel calls this address from this machine.</span>
          </label>"""
    saved = ""
    if config["has_key"]:
        saved = (
            '<span class="badge badge-soft badge-success">Key saved</span>'
            f'<code class="text-xs break-all">{html.escape(str(config["masked_key"]))}</code>'
        )
        if config["updated_at"]:
            saved += (
                '<span class="text-xs text-base-content/60">Updated '
                + html.escape(str(config["updated_at"]))
                + "</span>"
            )
    else:
        saved = '<span class="badge badge-soft badge-ghost">No key saved</span>'
    remove_disabled = "" if config["has_key"] else " disabled"
    return f"""    <section class="card card-border bg-base-100">
      <div class="card-body gap-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h3 class="card-title text-base">{label} API key</h3>
          <div class="flex flex-wrap items-center gap-2">{saved}</div>
        </div>
        <p class="text-sm text-base-content/60">{html.escape(str(config['hint']))}</p>
        <form method="post" action="/ai/keys" class="grid gap-3">
          <input type="hidden" name="provider" value="{provider}">
{base_field}          <label class="form-control w-full">
            <span class="label-text">API key</span>
            <input class="input input-sm w-full font-mono" type="password" name="api_key" maxlength="4096" autocomplete="off" placeholder="Paste a new key to replace the saved one">
            <span class="label-text-alt">Leave blank to keep the current key. Keys are masked after saving.</span>
          </label>
          <div class="card-actions">
            <button type="submit" class="btn btn-sm btn-primary">Save key</button>
          </div>
        </form>
        <form method="post" action="/ai/keys/clear">
          <input type="hidden" name="provider" value="{provider}">
          <button type="submit" class="btn btn-sm btn-error"{remove_disabled} data-confirm="Remove the saved {label} API key?">Remove key</button>
        </form>
      </div>
    </section>"""


def _render_ai_models(
    result: dict, provider: dict, sort: str, descending: bool
) -> tuple[str, str]:
    provider_key = str(provider["key"])
    if not result["ok"]:
        status = (
            '<div role="alert" class="alert alert-error text-sm">Could not load '
            'models: ' + html.escape(str(result["error"])) + "</div>"
        )
        return status, ""
    count = len(result["models"])
    fetched = html.escape(str(result["fetched_at"]))
    base_url = html.escape(str(result["base_url"]))
    status = (
        f'<p class="text-sm text-base-content/60">{count} models '
        f'{"cached" if result["cached"] else "fetched"} at {fetched} from '
        f"<code>{base_url}</code>.</p>"
    )
    if not result["pricing"]:
        status += (
            '<p class="text-xs text-base-content/60">This API does not publish '
            'prices, so price cells show a dash.</p>'
        )

    def header(label: str, field: str) -> str:
        if sort == field:
            next_dir = "asc" if descending else "desc"
            arrow = " \u2193" if descending else " \u2191"
        else:
            next_dir, arrow = "desc", ""
        return (
            f'<a class="link link-hover" '
            f'href="{_ai_url(provider_key, field, next_dir)}">{label}{arrow}</a>'
        )

    rows: list[str] = []
    for model in result["models"]:
        dynamic = bool(model.get("dynamic"))
        name = html.escape(str(model["name"]))
        model_id = html.escape(str(model["id"]))
        prices = "".join(
            f'<td>{html.escape(ai.format_price(model.get(field), dynamic))}</td>'
            for field in ("input", "output", "cache")
        )
        rows.append(
            f'<tr><td class="break-all">{name}'
            f'<br><code class="text-xs text-base-content/60">{model_id}</code>'
            f"</td>{prices}</tr>"
        )
    body = "\n".join(rows) or (
        '<tr><td colspan="4" class="text-base-content/60">No models returned.</td></tr>'
    )
    table = f"""    <div class="overflow-x-auto rounded-box border border-base-300 bg-base-100">
      <table class="table table-sm table-zebra">
        <thead><tr>
          <th>{header('Model', 'name')}</th>
          <th>{header('Input /M', 'input')}</th>
          <th>{header('Output /M', 'output')}</th>
          <th>{header('Cache /M', 'cache')}</th>
        </tr></thead>
        <tbody>{body}</tbody>
      </table>
    </div>
    <p class="mt-2 text-xs text-base-content/60">
      Prices are USD per million tokens. Click a heading to sort, click again to
      reverse; rows without a price always stay at the bottom.
    </p>"""
    return status, table


# --- Scheduler -------------------------------------------------------------------

def _job_id(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _render_job_form(job: dict | None, error: str = "") -> str:
    """Create/edit form for a scheduled job (config stays editable as JSON)."""
    types = scheduler.available_job_types()
    intervals = scheduler.interval_options()
    editing = job is not None
    job = job or {}
    name = html.escape(str(job.get("name") or ""), quote=True)
    selected_type = str(job.get("job_type") or "service_action")
    if selected_type not in types:
        selected_type = next(iter(types), "service_action")
    selected_interval = int(job.get("interval_seconds") or 300)
    if all(value != selected_interval for value, _ in intervals):
        intervals = [(selected_interval, scheduler.format_interval(selected_interval)), *intervals]
    type_options = "\n".join(
        f'            <option value="{html.escape(str(key), quote=True)}"'
        f'{" selected" if key == selected_type else ""}>'
        f'{html.escape(str(info["label"]))}</option>'
        for key, info in types.items()
    )
    interval_options = "\n".join(
        f'            <option value="{value}"'
        f'{" selected" if value == selected_interval else ""}>{html.escape(label)}</option>'
        for value, label in intervals
    )
    config_value = job.get("config") or "{}"
    if isinstance(config_value, str):
        try:
            config_value = json.dumps(json.loads(config_value), indent=2, ensure_ascii=False)
        except ValueError:
            pass
    else:
        config_value = json.dumps(config_value, indent=2, ensure_ascii=False)
    config_text = html.escape(str(config_value))
    enabled = bool(job.get("enabled", 1))
    action = f"/scheduler/{int(job['id'])}/edit" if editing else "/scheduler"
    descriptions = " · ".join(
        f"{info['label']}: {info['description']}" for info in types.values() if info.get("description")
    )
    error_html = (
        f'<div role="alert" class="alert alert-error mb-4">{html.escape(error)}</div>'
        if error else ""
    )
    return f"""    {error_html}
    <section class="card card-border bg-base-100 max-w-3xl">
      <form method="post" action="{action}" class="card-body gap-4">
        <h3 class="card-title text-base">{'Edit' if editing else 'New'} scheduled job</h3>
        <label class="form-control w-full">
          <span class="label-text">Name</span>
          <input class="input input-sm w-full" type="text" name="name" maxlength="80" required value="{name}" placeholder="Nightly maintenance">
        </label>
        <div class="grid gap-4 sm:grid-cols-2">
          <label class="form-control">
            <span class="label-text">Job type</span>
            <select class="select select-sm w-full" name="job_type" id="job-type">
{type_options}
            </select>
          </label>
          <label class="form-control">
            <span class="label-text">Run every</span>
            <select class="select select-sm w-full" name="interval">
{interval_options}
            </select>
          </label>
        </div>
        <label class="form-control w-full">
          <span class="label-text">Config (JSON object)</span>
          <textarea class="textarea textarea-sm w-full font-mono" name="config" rows="6">{config_text}</textarea>
          <span class="label-text-alt">Job config is passed to the handler as a dict — never as a command.</span>
        </label>
        <label class="flex items-center gap-2 text-sm">
          <input class="checkbox checkbox-sm" type="checkbox" name="enabled" value="1"{" checked" if enabled else ""}>
          Enabled
        </label>
        <p class="text-xs text-base-content/60">{html.escape(descriptions)}</p>
        <div class="card-actions">
          <button type="submit" class="btn btn-sm btn-primary">Save job</button>
          <a class="btn btn-sm btn-ghost" href="/scheduler">Back to scheduler</a>
        </div>
      </form>
    </section>"""


def _render_jobs(
    query: dict[str, list[str]], job_id: int | None = None, error: str = ""
) -> dict[str, str]:
    jobs = db.list_scheduled_jobs()
    types = scheduler.available_job_types()
    cards: list[str] = []
    for job in jobs:
        key = html.escape(str(job["id"]), quote=True)
        name = html.escape(str(job["name"]))
        name_attr = html.escape(str(job["name"]), quote=True)
        type_label = html.escape(str(types.get(job["job_type"], {}).get("label") or job["job_type"]))
        last_run = html.escape(str(job["last_run_at"] or "—"))
        result = str(job["last_result"] or "n/a")
        result_class = {"success": "badge-success", "failed": "badge-error"}.get(result, "badge-ghost")
        last_result = html.escape(result)
        message = html.escape(str(job["last_message"] or ""))
        enabled_badge = (
            '<span class="badge badge-sm badge-soft badge-success">Enabled</span>'
            if job["enabled"] else
            '<span class="badge badge-sm badge-soft badge-ghost">Disabled</span>'
        )
        toggle_label = "Disable" if job["enabled"] else "Enable"
        cards.append(f"""      <article class="card card-border bg-base-100" data-job="{key}">
        <div class="card-body gap-2">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div class="min-w-0">
              <h3 class="card-title text-base break-words">{name}</h3>
              <p class="text-xs text-base-content/60"><code>{type_label}</code> &middot; {html.escape(scheduler.format_interval(int(job['interval_seconds'])))}</p>
            </div>
            <div class="flex flex-col items-end gap-1">
              {enabled_badge}
              <span class="badge badge-sm badge-soft {result_class}" data-role="result">{last_result}</span>
            </div>
          </div>
          <dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
            <dt class="text-base-content/60">Last run</dt><dd data-role="last-run">{last_run}</dd>
            <dt class="text-base-content/60">Last result</dt><dd class="break-words" data-role="message">{message or '—'}</dd>
          </dl>
          <div class="card-actions flex-wrap gap-2">
            <form method="post" action="/scheduler/{key}/run"><button type="submit" class="btn btn-sm">Run now</button></form>
            <button type="button" class="btn btn-sm btn-ghost" data-scheduler-log="{key}" data-scheduler-name="{name_attr}">Run log</button>
            <a class="btn btn-sm btn-ghost" href="/scheduler/{key}/edit">Edit</a>
            <form method="post" action="/scheduler/{key}/toggle"><button type="submit" class="btn btn-sm">{toggle_label}</button></form>
            <form method="post" action="/scheduler/{key}/delete"><button type="submit" class="btn btn-sm btn-error" data-confirm="Delete {name_attr} and its run log?">Delete</button></form>
          </div>
        </div>
      </article>""")
    listing = "\n".join(cards) or (
        '<p class="text-base-content/60">No jobs yet. <a class="link" href="/scheduler/new">Create one</a>.</p>'
    )
    return {
        "{{JOBS}}": listing,
        "{{JOB_COUNT}}": str(len(jobs)),
        "{{FORM}}": _render_job_form(db.get_scheduled_job(job_id), error) if job_id else "",
    }


def _job_log_payload(job_id: int, lines: int) -> dict[str, Any]:
    job = db.get_scheduled_job(job_id)
    if job is None:
        return {"ok": False, "message": "Job not found.", "runs": []}
    result = scheduler.run_log(job_id, lines)
    runs = [
        {
            "id": int(run["id"]),
            "started_at": str(run["started_at"]),
            "finished_at": str(run["finished_at"] or "—"),
            "result": str(run["result"]),
            "message": str(run["message"] or ""),
            "output": str(run["output"] or ""),
        }
        for run in result["runs"]
    ]
    return {"ok": True, "job_id": job_id, "name": job["name"], "runs": runs}


INSTALL_HELP = """    <details class="collapse collapse-arrow bg-base-100" open>
      <summary class="collapse-title font-medium">How to write a plugin</summary>
      <div class="collapse-content space-y-3 text-sm">
        <p>This host is <strong>{{HOST_OS}}</strong>. Make a <code>.zip</code> containing
        <code>plugin.json</code> at its root and any files your launcher needs.
        Install it here, enable it, then start it from the homepage. Status is derived from the listening port.</p>
        <pre class="overflow-auto rounded-box bg-base-200 p-3 font-mono text-xs">plugin.zip
├── plugin.json
├── main.py          (any files your launcher uses)
└── ...</pre>
        <pre class="overflow-auto rounded-box bg-base-200 p-3 font-mono text-xs">{
  "key": "my_plugin",
  "name": "My plugin",
  "description": "What it does.",
  "version": "1.0.0",
  "author": "Your name",
  "platforms": {
    "windows": {
      "launcher": "python main.py",
      "requirements": ["python"]
    },
    "linux": {
      "launcher": "python3 main.py",
      "requirements": ["python3"]
    },
    "macos": {
      "launcher": "python3 main.py",
      "requirements": ["python3"]
    }
  },
  "requirements": [],
  "type": "service",
  "host": "127.0.0.1",
  "port": 49999,
  "start_timeout": 12,
  "config": {},
  "show_json_config": true
}</pre>
        <p><code>platforms</code> maps each supported OS to a <code>launcher</code>. A launcher is either a
        path relative to the plugin folder (e.g. <code>run.bat</code> or <code>run.sh</code>) or a plain
        command line such as <code>python3 main.py</code> — no batch or shell script is required.
        The panel splits it into arguments and starts it without a shell; HTTP input never becomes a command.</p>
        <p><code>requirements</code> lists executables that must be on the host PATH. They can be declared
        globally or per platform. The Plugins page marks each one as found or missing, and a service
        with missing requirements cannot be enabled or started.</p>
        <p><code>show_json_config</code> (default <code>true</code>) controls whether the Configure
        page shows the advanced raw JSON config textarea. Set it to <code>false</code> when all
        settings already have their own fields; the config is still stored and editable by the plugin.</p>
        <p><a class="link" href="/plugins/sample.zip">Download a working sample archive</a> — it launches
        <code>http.server</code> directly, with no script files.</p>
      </div>
    </details>"""


def _render_update_card(check: dict[str, Any]) -> str:
    """Maintenance card with local/remote versions and update actions."""
    current = html.escape(str(check.get("current") or "unknown"))
    latest = html.escape(str(check.get("latest") or "unknown"))
    if not check.get("ok"):
        alert = (
            '<div role="alert" class="alert alert-warning">'
            + html.escape(str(check.get("error") or "Update check failed."))
            + "</div>"
        )
    elif check.get("update_available"):
        alert = (
            '<div role="status" class="alert alert-info">'
            f"Update available: <strong>v{latest}</strong> (you have v{current})."
            + "</div>"
        )
    else:
        alert = (
            '<div role="status" class="alert alert-success">'
            f"You are up to date (v{current})."
            + "</div>"
        )
    notes = str(check.get("notes") or "").strip()
    notes_html = (
        f'<p class="text-sm text-base-content/70">{html.escape(notes)}</p>'
        if notes else ""
    )
    checked = html.escape(str(check.get("checked_at") or "never"))
    source = html.escape(str(check.get("source") or "unavailable"))
    git_form = ""
    if check.get("is_git_checkout"):
        git_form = """          <form method="post" action="/maintenance/update/git">
            <button type="submit" class="btn btn-sm btn-warning"
                    data-confirm="Run git pull --ff-only in the app folder? Restart the panel afterwards.">Update via git</button>
          </form>"""
    return f"""    <section class="card card-border bg-base-100">
      <div class="card-body gap-3">
        <h3 class="card-title text-base">App updates</h3>
        <dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
          <dt class="text-base-content/60">Installed version</dt><dd><code>v{current}</code></dd>
          <dt class="text-base-content/60">Latest version</dt><dd><code>v{latest}</code></dd>
          <dt class="text-base-content/60">Checked</dt><dd>{checked} ({source})</dd>
        </dl>
        {alert}
        {notes_html}
        <p class="text-xs text-base-content/60">
          Versions are compared with the <code>version.json</code> published in the main app
          repository. After updating, restart the panel to load the new code.
        </p>
        <div class="card-actions flex-wrap gap-2">
          <form method="post" action="/maintenance/version/check">
            <button type="submit" class="btn btn-sm btn-primary">Check for updates</button>
          </form>
          <a class="btn btn-sm btn-ghost" href="{html.escape(str(check.get('release_url') or '#'), quote=True)}" target="_blank" rel="noopener noreferrer">Release page</a>
          <a class="btn btn-sm btn-ghost" href="{html.escape(str(check.get('download_url') or '#'), quote=True)}" target="_blank" rel="noopener noreferrer">Download source</a>
{git_form}
        </div>
      </div>
    </section>"""


def _render_marketplace_items(items: list[dict[str, Any]]) -> str:
    """Cards for catalog entries, annotated with install/update state."""
    if not items:
        return (
            '<div role="status" class="alert alert-info">'
            "No plugins are published yet. Check the plugin repository catalog."
            "</div>"
        )
    cards: list[str] = []
    for item in items:
        name = html.escape(str(item.get("name") or item["key"]))
        key = html.escape(str(item["key"]), quote=True)
        description = html.escape(str(item.get("description") or ""))
        catalog_version = str(item.get("version") or "").strip()
        installed_version = str(item.get("installed_version") or "").strip()
        badges: list[str] = []
        if item.get("update_available"):
            badges.append('<span class="badge badge-warning">Update available</span>')
        elif item.get("installed"):
            badges.append('<span class="badge badge-success">Installed</span>')
        else:
            badges.append('<span class="badge badge-info">New</span>')
        official = bool(item.get("official"))
        badges.append(
            '<span class="badge badge-sm badge-soft badge-primary">Official</span>'
            if official else
            '<span class="badge badge-sm badge-soft badge-secondary">'
            + html.escape(str(item.get("repository") or "Custom"))
            + "</span>"
        )
        repository_id = html.escape(str(item.get("repository_id") or ""), quote=True)
        if catalog_version:
            badges.append(
                '<span class="badge badge-ghost">v'
                + html.escape(catalog_version)
                + "</span>"
            )
        if installed_version:
            badges.append(
                '<span class="badge badge-ghost">Installed v'
                + html.escape(installed_version)
                + "</span>"
            )
        incompatible = item.get("compatible") is False
        if incompatible:
            badges.append('<span class="badge badge-error">Incompatible host</span>')
        disabled = ' disabled title="Not compatible with this host"' if incompatible else ""
        action = "Update" if item.get("update_available") else (
            "Reinstall" if item.get("installed") else "Install"
        )
        cards.append(f"""      <article class="card card-border bg-base-100">
        <div class="card-body gap-2">
          <h3 class="card-title text-base">{name}</h3>
          <div class="flex flex-wrap gap-1">{''.join(badges)}</div>
          <p class="text-sm text-base-content/70">{description}</p>
          <div class="card-actions justify-end">
            <form method="post" action="/plugins/marketplace/install">
              <input type="hidden" name="key" value="{key}">
              <input type="hidden" name="repository" value="{repository_id}">
              <button type="submit" class="btn btn-sm btn-primary"{disabled}>{action}</button>
            </form>
          </div>
        </div>
      </article>""")
    return "\n".join(cards)


def _render_repositories(result: dict[str, Any]) -> str:
    """Repository list with validation state and the add-repository form."""
    rows: list[str] = []
    for repo in result.get("repositories", []):
        identifier = html.escape(str(repo.get("id") or ""), quote=True)
        name = html.escape(str(repo.get("name") or ""))
        url = html.escape(str(repo.get("url") or ""), quote=True)
        origin = (
            '<span class="badge badge-sm badge-soft badge-primary">Official</span>'
            if repo.get("official") else
            '<span class="badge badge-sm badge-soft badge-secondary">Custom</span>'
        )
        health = (
            '<span class="badge badge-sm badge-soft badge-success">Valid</span>'
            if repo.get("ok") else
            '<span class="badge badge-sm badge-soft badge-error">Unreachable</span>'
        )
        detail = ""
        if repo.get("error"):
            detail = f'<p class="text-xs text-error">{html.escape(str(repo["error"]))}</p>'
        elif repo.get("checked_at"):
            detail = (
                '<p class="text-xs text-base-content/60">'
                f'{int(repo.get("count") or 0)} plugins · checked {html.escape(str(repo["checked_at"]))}</p>'
            )
        remove = ""
        if not repo.get("official"):
            remove = (
                '<form method="post" action="/plugins/marketplace/repositories/remove">'
                f'<input type="hidden" name="id" value="{identifier}">'
                '<button type="submit" class="btn btn-xs btn-error">Remove</button></form>'
            )
        rows.append(f"""        <article class="card card-border bg-base-100">
          <div class="card-body gap-1 py-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="min-w-0"><h3 class="card-title text-sm">{name}</h3>
                <code class="block break-all text-xs text-base-content/60">{url}</code></div>
              <div class="flex flex-wrap items-center gap-1">{origin}{health}{remove}</div>
            </div>
            {detail}
          </div>
        </article>""")
    return (
        '<section class="card card-border bg-base-100 mb-4"><div class="card-body gap-3">'
        '<h3 class="card-title text-base">Repositories</h3>'
        '<p class="text-sm text-base-content/60">'
        "Plugins from the official repository and every custom repository appear below. "
        "A custom repository must serve an HTTPS <code>marketplace.json</code> catalog; "
        "it is fetched and validated before being added."
        "</p>"
        '<div class="grid grid-cols-1 gap-2">' + "\n".join(rows) + "</div>"
        '<form method="post" action="/plugins/marketplace/repositories/add" '
        'class="grid gap-2 sm:grid-cols-3">'
        '<input class="input input-sm w-full" type="text" name="name" maxlength="80" '
        'placeholder="Repository name" required>'
        '<input class="input input-sm w-full" type="url" name="url" maxlength="500" '
        'placeholder="https://example.com/zerrkit_plugins/marketplace.json" required>'
        '<button type="submit" class="btn btn-sm btn-primary">Add and test repository</button>'
        "</form></div></section>"
    )


# --- middleware ---------------------------------------------------------------

@app.middleware("request")
async def _log_request(request):
    logger.info("HTTP {} {}", request.method, request.path)


@app.middleware("request")
async def _security_context(request):
    nonce = secrets.token_urlsafe(18)
    request.ctx.csp_nonce = nonce
    _CSP_NONCE.set(nonce)
    return None


@app.middleware("request")
async def _cors_preflight(request):
    if request.method != "OPTIONS":
        return None
    if not await _work(settings.cors_enabled):
        return None
    origin = request.headers.get("origin", "")
    if origin not in await _work(settings.cors_origins):
        return None
    response = _response(b"", "text/plain", status=204)
    _apply_cors(response, origin)
    return response


@app.middleware("request")
async def _auth_guard(request):
    """Guard every route when optional authentication is enabled."""
    if not await _work(auth.enabled):
        return None
    path = request.path
    if path in {"/health", "/auth/login", "/auth/logout", "/auth/setup"} or path.startswith("/static/"):
        return None
    # Signed worker calls use a fixed shared secret, never a browser session.
    if path.startswith("/api/node/") or path == "/api/nodes/result":
        node = await _work(
            nodes.authenticate_request,
            request.headers.get("x-zkit-node-key", ""),
            request.headers.get("x-zkit-node-token", ""),
        )
        if node:
            request.ctx.node = node
            return None
    token = request.cookies.get(auth.SESSION_COOKIE, "")
    user = await _work(auth.read_session, token)
    if user:
        request.ctx.auth_user = user
        return None
    accepts_json = "application/json" in request.headers.get("accept", "").lower()
    if path.startswith("/api/") or accepts_json:
        return _json({"error": "Authentication required."}, status=401)
    target = request.path
    if request.query_string:
        target += "?" + request.query_string
    return _redirect("/auth/login?next=" + quote(target, safe=""))


@app.middleware("response")
async def _security_response(request, response):
    nonce = getattr(request.ctx, "csp_nonce", "") or _CSP_NONCE.get()
    if nonce:
        response.headers["Content-Security-Policy"] = _content_security_policy(nonce)
    if await _work(settings.cors_enabled):
        origin = request.headers.get("origin", "")
        if origin in await _work(settings.cors_origins):
            _apply_cors(response, origin)
    return response


@app.exception(PayloadTooLarge)
async def _payload_too_large(request, exception):
    return _too_large()


# --- sync helpers (run in worker threads) --------------------------------------

def _live_payload(query: dict[str, list[str]]) -> dict[str, Any]:
    """One response for the backend check and every auto-updating widget."""
    requested = {
        part.strip() for part in query.get("sections", [""])[0].split(",")
    }
    sections = requested & {"status", "usage", "processes", "log"}
    payload: dict[str, Any] = {
        "ok": True,
        "time": datetime.now().strftime("%H:%M:%S"),
        "nav_alerts": plugins.nav_alerts(),
    }
    if "status" in sections:
        items = statuses()
        payload["status"] = {
            "services": items,
            "running": sum(1 for item in items if item["running"]),
            "total": len(items),
        }
    if "log" in sections:
        raw = query.get("lines", ["200"])[0]
        try:
            lines = min(max(int(raw), 1), 10000)
        except ValueError:
            lines = 200
        text, total, truncated = logging_setup.read_app_log_tail(lines)
        current = logging_setup.current_log_file()
        payload["app_log"] = {
            "name": current.name if current else "not started",
            "lines": lines,
            "total": total,
            "truncated": truncated,
            "text": text,
        }
    if sections & {"usage", "processes"}:
        for key in plugins.live_contributors():
            try:
                module = plugins.load_page_module(key)
                handler = getattr(module, "live_data", None)
                if not callable(handler):
                    continue
                payload.update(handler(sections, query) or {})
            except Exception:
                logger.exception("Live data from plugin {} failed", key)
    return payload


def _app_log_payload(query: dict[str, list[str]]) -> dict[str, Any]:
    raw = query.get("lines", ["200"])[0]
    try:
        lines = min(max(int(raw), 1), 10000)
    except ValueError:
        lines = 200
    text, total, truncated = logging_setup.read_app_log_tail(lines)
    current = logging_setup.current_log_file()
    return {
        "name": current.name if current else "not started",
        "lines": lines,
        "total": total,
        "truncated": truncated,
        "text": text,
    }


def _ai_page_html(query: dict[str, list[str]]) -> str:
    provider = ai.selected_provider(query)
    key = str(provider["key"])
    result = ai.fetch_models(key, force="refresh" in query)
    sort, descending = ai.sort_options(query)
    result["models"] = ai.sort_models(result["models"], sort, descending)
    status, table = _render_ai_models(result, provider, sort, descending)
    return _render_page(
        TEMPLATES / "ai.html",
        {
            "{{TABS}}": _render_ai_tabs(provider),
            "{{PROVIDER_LABEL}}": html.escape(str(provider["label"])),
            "{{PROVIDER_HINT}}": html.escape(str(provider["hint"])),
            "{{KEY_FORM}}": _render_ai_key_form(ai.config(key)),
            "{{MODEL_STATUS}}": status,
            "{{MODEL_TABLE}}": table,
            "{{REFRESH_LINK}}": _ai_url(
                key, sort, "desc" if descending else "asc", refresh=True
            ),
        },
        active="ai",
        query=query,
    )


def _ai_models_payload(query: dict[str, list[str]]) -> dict[str, Any]:
    provider = ai.selected_provider(query)
    result = ai.fetch_models(str(provider["key"]), force="refresh" in query)
    sort, descending = ai.sort_options(query)
    result["models"] = ai.sort_models(result["models"], sort, descending)
    result["sort"] = sort
    result["dir"] = "desc" if descending else "asc"
    return result


def _plugin_page_result(page: dict, query: dict[str, list[str]]) -> tuple[str, Any]:
    """Render a plugin-contributed page; returns ``("json"|"html"|"missing", data)``."""
    module = plugins.load_page_module(str(page["key"]))
    handler = getattr(module, str(page["handler"]), None)
    if not callable(handler):
        return "missing", None
    result = handler(query)
    if page.get("kind") == "json":
        if not isinstance(result, dict):
            raise ValueError("JSON page handler must return an object.")
        return "json", result
    template = plugins.page_template_path(
        str(page["key"]), str(page.get("template") or "")
    )
    replacements = {
        str(token): str(value) for token, value in (result or {}).items()
    }
    content = _render_page(
        template, replacements,
        active=f"plugin:{page['key']}:{page['name']}", query=query,
        live_sections=str(page.get("live") or ""),
    )
    return "html", content


def _plugin_page_response(page: dict, query: dict[str, list[str]]) -> HTTPResponse:
    try:
        kind, data = _plugin_page_result(page, query)
    except (plugins.PluginError, OSError, ValueError) as exc:
        logger.warning("Plugin page {} failed: {}", page.get("path"), exc)
        return _not_found()
    except Exception:
        logger.exception("Unexpected error in plugin page {}", page.get("path"))
        return _response(
            b"Plugin page error", "text/plain; charset=utf-8", status=500
        )
    if kind == "json":
        return _json(data)
    if kind == "html":
        return _html_page(data)
    return _not_found()


def _install_marketplace_plugin(key: str, repository: str = "") -> HTTPResponse:
    """Install or replace a plugin resolved through the marketplace catalog."""
    try:
        existing = plugins.get_plugin(key)
        if existing:
            spec = get_service(key)
            if spec is not None and (status(spec.key) or {}).get("running"):
                ok, message = stop(spec)
                if not ok:
                    raise MarketplaceError(f"Could not stop {spec.name}: {message}")
        row = marketplace.install(key, repository or None)
        verb = "Updated" if existing else "Installed"
        logger.info("Marketplace {} plugin {} (repository {})",
                    verb.lower(), row["key"], repository or "official")
        return _flash(
            True,
            f"{verb} plugin '{row['name']}' from the marketplace.",
            "/plugins/marketplace",
        )
    except (MarketplaceError, PluginError) as exc:
        logger.warning("Marketplace install rejected for {}: {}", key, exc)
        return _flash(False, str(exc)[:300], "/plugins/marketplace")
    except Exception as exc:
        logger.exception("Unexpected error while installing marketplace plugin")
        return _flash(False, f"Unexpected error: {exc}"[:300], "/plugins/marketplace")


def _set_enabled(row: dict, enabled: bool) -> HTTPResponse:
    if not enabled:
        spec = get_service(row["key"])
        if spec is not None and status(spec.key):
            item = status(spec.key)
            if item and item["running"]:
                stop(spec)
    plugins.set_enabled(row["key"], enabled)
    return _flash(True, f"{'Enabled' if enabled else 'Disabled'} {row['name']}.")


def _remove_plugin(row: dict) -> HTTPResponse:
    spec = get_service(row["key"])
    if spec is not None and status(spec.key):
        item = status(spec.key)
        if item and item["running"]:
            stop(spec)
    plugins.uninstall_plugin(row["key"])
    return _flash(True, f"Uninstalled {row['name']}.")


def _save_config(row: dict, form: dict[str, list[str]]) -> HTTPResponse:
    changes = {
        field: _field(form, field)
        for field in (
            "name", "description", "host", "port", "start_timeout", "config",
            "source_host", "source_port", "target_host", "target_port",
        )
        if field in form
    }
    plugins.update_config(row["key"], changes)
    return _flash(True, f"Saved settings for {row['name']}.")


def _save_ai_key(provider: dict, form: dict[str, list[str]], location: str) -> HTTPResponse:
    try:
        ai.save_key(
            str(provider["key"]), _field(form, "api_key"), _field(form, "base_url")
        )
    except ValueError as exc:
        logger.warning("AI key save rejected for {}: {}", provider["key"], exc)
        return _flash(False, str(exc), location)
    # Never log the key itself — only which provider was updated.
    logger.info("Saved AI provider settings for {}", provider["key"])
    return _flash(True, f"Saved {provider['label']} API settings.", location)


def _save_sidebar(form: dict[str, list[str]], accept: str) -> HTTPResponse:
    raw = _field(form, "open").strip().lower()
    opened = settings.set_sidebar_open(raw in {"1", "true", "yes", "on"})
    logger.info("Navigation sidebar default set to {}", "open" if opened else "collapsed")
    if "json" in accept.lower():
        return _json({"ok": True, "open": opened})
    return _flash(
        True,
        f"Sidebar now starts {'open' if opened else 'collapsed'}.",
        "/settings",
    )


def _save_bind_host(
    form: dict[str, list[str]], bound_host: str, port: int
) -> HTTPResponse:
    try:
        host_value = settings.set_bind_host(_field(form, "bind_host"))
    except ValueError as exc:
        return _flash(False, str(exc), "/settings")
    logger.warning("Control panel bind IP set to {}", host_value)
    if _same_host(host_value, bound_host):
        return _flash(
            True,
            f"Server is already bound to {bound_host}; no restart needed.",
            "/settings",
        )
    if _restart_callback is None:
        return _flash(
            True,
            f"Bind IP set to {host_value}; restart the server to apply it.",
            "/settings",
        )
    url_host = host_value if ":" not in host_value else f"[{host_value}]"
    location = f"http://{url_host}:{port}/settings"
    response = _flash(True, f"Bind IP set to {host_value}; server restarted.", location)
    _schedule_restart(host_value)
    return response


def _safe_next(value: str) -> str:
    """Local redirect target after login; never an open redirect."""
    target = str(value or "")
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    if any(char in target for char in ("\r", "\n")):
        return "/"
    return target


def _render_login(query: dict[str, list[str]], next_url: str) -> str:
    template = _cached_text(str((TEMPLATES / "login.html").resolve()))
    return _with_nonce(
        template
        .replace("{{NOTICE}}", _notice(query))
        .replace("{{NEXT}}", html.escape(next_url, quote=True))
        .replace("{{USERNAME}}", html.escape(auth.username(), quote=True))
    )


def _save_auth(form: dict[str, list[str]]) -> HTTPResponse:
    raw = _field(form, "enabled").strip().lower()
    enabled = raw in {"1", "true", "yes", "on"}
    duration_raw = _field(form, "session")
    if duration_raw:
        try:
            auth.set_session_duration(int(duration_raw))
        except (ValueError, TypeError) as exc:
            return _flash(False, str(exc), "/settings")
    if not enabled:
        auth.disable()
        logger.warning("Authentication disabled")
        return _flash(True, "Authentication disabled.", "/settings")
    user = _field(form, "username")
    try:
        auth.set_credentials(user, _field(form, "password"), enable=True)
    except ValueError as exc:
        return _flash(False, str(exc), "/settings")
    # Never log the password — only which account was configured.
    logger.warning("Authentication enabled for {}", user)
    return _flash(True, f"Authentication enabled for {user}.", "/settings")


def _save_cache(form: dict[str, list[str]]) -> HTTPResponse:
    raw = _field(form, "enabled").strip().lower()
    enabled = raw in {"1", "true", "yes", "on"}
    try:
        ttl = int(_field(form, "ttl") or cache.DEFAULT_TTL)
        state = cache.save_settings(enabled, _field(form, "url"), ttl)
    except (ValueError, TypeError) as exc:
        logger.warning("Cache settings rejected: {}", exc)
        return _flash(False, str(exc), "/settings")
    if not enabled:
        message = "Cache saved; using in-memory cache."
    elif state["reachable"]:
        message = f"Cache saved; connected to {state['backend']}."
    else:
        message = "Cache saved; Redis/Valkey unavailable, using in-memory cache."
    return _flash(True, message, "/settings")


def _save_cors(form: dict[str, list[str]]) -> HTTPResponse:
    raw = _field(form, "enabled").strip().lower()
    enabled = raw in {"1", "true", "yes", "on"}
    try:
        origins = settings.set_cors(enabled, _field(form, "origins"))
    except ValueError as exc:
        logger.warning("CORS settings rejected: {}", exc)
        return _flash(False, str(exc), "/settings")
    message = (
        f"CORS enabled for {len(origins)} origin(s)." if enabled
        else "CORS disabled; no cross-origin requests are allowed."
    )
    logger.info("{}", message)
    return _flash(True, message, "/settings")


def _save_central_logger(form: dict[str, list[str]]) -> HTTPResponse:
    raw = _field(form, "enabled").strip().lower()
    enabled = raw in {"1", "true", "yes", "on"}
    try:
        state = central_logger.save(
            raw,
            _field(form, "host"),
            _field(form, "port"),
            _field(form, "token"),
            _field(form, "source"),
        )
    except ValueError as exc:
        logger.warning("Central logger settings rejected: {}", exc)
        return _flash(False, str(exc), "/settings")
    message = (
        f"Central logger enabled: {state['host']}:{state['port']} "
        f"(source {state['source']})." if enabled
        else "Central logger disabled; loguru local file only."
    )
    logger.info("{}", message)
    return _flash(True, message, "/settings")


def _test_central_logger(form: dict[str, list[str]]) -> HTTPResponse:
    try:
        ok, message = central_logger.test_connection(
            _field(form, "host"), _field(form, "port"), _field(form, "token")
        )
    except ValueError as exc:
        return _flash(False, str(exc), "/settings")
    logger.info("Central logger test: {}", message)
    return _flash(ok, message, "/settings")


def _save_spider(form: dict[str, list[str]]) -> HTTPResponse:
    try:
        state = spider.save(
            _field(form, "api_key"),
            _field(form, "return_format", "markdown"),
            _field(form, "timeout", "30"),
            _field(form, "readability") not in {"", "0"},
            _field(form, "cache") not in {"", "0"},
            _field(form, "max_chars", "20000"),
        )
    except ValueError as exc:
        logger.warning("Spider settings rejected: {}", exc)
        return _flash(False, str(exc), "/settings")
    # Never log the key itself — only whether a key is now saved.
    logger.info(
        "Saved Spider settings ({})",
        "key present" if state["configured"] else "no key",
    )
    return _flash(True, "Saved Spider API settings.", "/settings")


def _test_spider(_form_data: dict[str, list[str]]) -> HTTPResponse:
    ok, message = spider.test_connection()
    logger.info("Spider test: {}", message)
    return _flash(ok, message, "/settings")


def _clear_spider(_form_data: dict[str, list[str]]) -> HTTPResponse:
    spider.clear_key()
    logger.info("Removed the saved Spider API key")
    return _flash(True, "Removed the saved Spider API key.", "/settings")


# --- GET routes ---------------------------------------------------------------

@app.get("/auth/setup")
async def setup_page(request):
    """First-run credential creation; only reachable while no password exists."""
    if not await _work(auth.needs_setup):
        return _redirect("/auth/login" if await _work(auth.enabled) else "/")
    query = _query(request)
    template = _cached_text(str((TEMPLATES / "setup.html").resolve()))
    return _html_page(
        _with_nonce(
            template.replace("{{NOTICE}}", _notice(query))
            .replace("{{NEXT}}", html.escape(_safe_next(_field(query, "next", "/")), quote=True))
        )
    )


@app.get("/auth/login")
async def login_page(request):
    if not await _work(auth.enabled):
        return _redirect("/")
    if await _work(auth.needs_setup):
        return _redirect("/auth/setup")
    query = _query(request)
    next_url = _safe_next(_field(query, "next", "/"))
    token = request.cookies.get(auth.SESSION_COOKIE, "")
    if await _work(auth.read_session, token):
        return _redirect(next_url)
    return _html_page(await _work(_render_login, query, next_url))


@app.get("/")
async def homepage(request):
    query = _query(request)

    def build() -> str:
        items = statuses()
        hook_only = {
            row["key"] for row in plugins.all_plugins() if row.get("home_widget_only")
        }
        cards = "\n".join(
            _render_card(item) for item in items if item["key"] not in hook_only
        )
        if not cards and not plugins.plugin_hooks("home_widgets"):
            cards = (
                '<p class="empty">No plugins are enabled yet. '
                '<a class="link" href="/plugins">Manage plugins</a>.</p>'
            )
        return _render_page(
            TEMPLATES / "index.html",
            {
                "{{CARDS}}": cards,
                "{{RUNNING}}": str(sum(1 for item in items if item["running"])),
                "{{TOTAL}}": str(len(items)),
            },
            active="home", query=query, live_sections="status",
        )

    return _html_page(await _work(build))


@app.get("/api/status")
async def api_status(request):
    payload = await _work(lambda: {
        "services": statuses(),
        "plugins": plugins.all_plugins(),
        "host_os": host.HOST_OS,
        "now": datetime.now().isoformat(timespec="seconds"),
    })
    return _json(payload)


@app.get("/api/live")
async def api_live(request):
    return _json(await _work(_live_payload, _query(request)))


@app.get("/api/log/<key>")
async def api_log(request, key):
    spec = await _work(get_service, key)
    if spec is None:
        return _not_found()
    raw = _query(request).get("lines", ["50"])[0]
    try:
        lines = min(max(int(raw), 1), 5000)
    except ValueError:
        lines = 50
    text, truncated = await _work(read_log, spec, lines=lines)
    return _json({
        "key": spec.key,
        "name": spec.name,
        "lines": lines,
        "truncated": truncated,
        "text": text,
    })


@app.get("/health")
async def health(request):
    return _json({"ok": True})


@app.get("/api/version")
async def api_version(request):
    return _json(await _work(version.check, force="refresh" in _query(request)))


@app.get("/api/app-log")
async def api_app_log(request):
    query = _query(request)
    payload = await _work(_app_log_payload, query)
    if "download" in query:
        return _download(payload["text"], payload["name"])
    return _json(payload)


@app.get("/applog")
async def app_log_page(request):
    query = _query(request)

    def build() -> str:
        text, total, truncated = logging_setup.read_app_log_tail(200)
        current = logging_setup.current_log_file()
        count, size = logging_setup.old_log_stats()
        return _render_page(
            TEMPLATES / "applog.html",
            {
                "{{LOG_TEXT}}": html.escape(text),
                "{{LOG_NAME}}": html.escape(current.name if current else "not started"),
                "{{TOTAL}}": str(total),
                "{{MORE_HIDDEN}}": "" if truncated else " hidden",
                "{{CURRENT_LOG}}": html.escape(current.name if current else "not started"),
                "{{OLD_COUNT}}": str(count),
                "{{OLD_SIZE}}": _human_size(size),
            },
            active="applog", query=query, live_sections="log",
        )

    return _html_page(await _work(build))


@app.get("/ai")
async def ai_page(request):
    return _html_page(await _work(_ai_page_html, _query(request)))


@app.get("/api/ai/models")
async def api_ai_models(request):
    return _json(await _work(_ai_models_payload, _query(request)))


@app.get("/settings")
async def settings_page(request):
    query = _query(request)

    def build() -> str:
        auth_state = auth.status()
        cache_state = cache.status()
        db_info = db.backend_info()
        db_ok, db_detail = db.check_connection()
        enabled_options = (
            '<option value="1" selected>Enabled</option><option value="0">Disabled</option>'
            if auth_state["enabled"] else
            '<option value="1">Enabled</option><option value="0" selected>Disabled</option>'
        )
        cache_options = (
            '<option value="1" selected>Enabled</option><option value="0">Disabled</option>'
            if cache_state["enabled"] else
            '<option value="1">Enabled</option><option value="0" selected>Disabled</option>'
        )
        session_options = "\n".join(
            f'          <option value="{seconds}"'
            f'{" selected" if seconds == auth_state["session_seconds"] else ""}>{label}</option>'
            for label, seconds in auth.SESSION_OPTIONS
        )
        cors_options = (
            '<option value="1" selected>Enabled</option><option value="0">Disabled</option>'
            if settings.cors_enabled() else
            '<option value="1">Enabled</option><option value="0" selected>Disabled</option>'
        )
        central = central_logger.config()
        central_options = (
            '<option value="1" selected>Enabled</option><option value="0">Disabled</option>'
            if central["enabled"] else
            '<option value="1">Enabled</option><option value="0" selected>Disabled</option>'
        )
        if central["enabled"]:
            central_status = (
                f"Enabled - sending to {central['host']}:{central['port']} "
                f"as source '{central['source']}'"
            )
            if central["has_token"]:
                central_status += f" (token {central['token_masked']})"
            else:
                central_status += " (no ingest token saved)"
        else:
            central_status = "Disabled - loguru local file only"
        spider_state = spider.config()
        if spider_state["configured"]:
            spider_status = (
                f"Configured - key {spider_state['masked_key']}"
                + (f", updated {spider_state['updated_at']}" if spider_state["updated_at"] else "")
            )
        else:
            spider_status = "Not configured - add an API key to scrape pages through Spider"
        spider_formats = "".join(
            f'<option value="{name}"'
            f'{" selected" if name == spider_state["return_format"] else ""}>'
            f"{name}</option>"
            for name in spider.FORMATS
        )
        spider_readability = " checked" if spider_state["readability"] else ""
        spider_cache = " checked" if spider_state["cache"] else ""
        disable_form = (
            '<form method="post" action="/settings/auth/disable">'
            '<button type="submit" class="btn btn-sm btn-outline btn-error w-fit">'
            'Disable authentication</button></form>'
            if auth_state["enabled"] else ""
        )
        auth_warning = (
            "First-run setup: create an administrator account before using the panel."
            if auth_state["needs_setup"] else
            "Authentication is enabled — this panel is protected by a login."
            if auth_state["enabled"] else
            "No authentication: binding to a non-loopback address or domain exposes "
            "this panel to the network. Enable authentication below before exposing it."
        )
        cache_backend = html.escape(str(cache_state["backend"]))
        if not cache_state["reachable"]:
            cache_backend += " (in-memory fallback)"
        node_rows = []
        for node in nodes.public_nodes():
            node_rows.append(
                '<tr class="border-b border-base-300">'
                f'<td>{html.escape(node["name"])}</td>'
                f'<td class="font-mono">{html.escape(node["key"])}</td>'
                f'<td class="font-mono text-xs">{html.escape(node["url"])}</td>'
                f'<td>{"Yes" if node["enabled"] else "No"}</td>'
                '<td><button type="button" class="btn btn-xs" '
                f'data-node-ping="{html.escape(node["key"], quote=True)}">Ping</button> '
                '<button type="button" class="btn btn-xs" '
                f'data-node-command="{html.escape(node["key"], quote=True)}">Command</button> '
                '<button type="button" class="btn btn-xs btn-error" '
                f'data-node-delete="{html.escape(node["key"], quote=True)}">Remove</button></td></tr>'
            )
        nodes_html = (
            '<div class="overflow-x-auto"><table class="table table-sm w-full">'
            '<thead><tr><th>Display name</th><th>Key</th><th>Worker URL</th><th>Enabled</th><th></th></tr></thead>'
            '<tbody>' + "".join(node_rows) + '</tbody></table></div>'
            if node_rows else '<p class="text-sm opacity-70">No Docker nodes registered yet.</p>'
        )
        ssh_rows = node_deploy.ssh_connections()
        if ssh_rows:
            ssh_options = ['<option value="">Choose a saved connection…</option>'] + [
                f'<option value="{html.escape(item["name"], quote=True)}">'
                f'{html.escape(item["name"])} — {html.escape(item["host"])}</option>'
                for item in ssh_rows
            ]
        else:
            ssh_options = ['<option value="">No SSH Toolkit connections saved</option>']
        return _render_page(
            TEMPLATES / "settings.html",
            {
                "{{SSH_OPTIONS}}": "".join(ssh_options),
                "{{BIND_HOST}}": html.escape(settings.bind_host(), quote=True),
                "{{SIDEBAR_OPTIONS}}": (
                    '<option value="1" selected>Open</option><option value="0">Collapsed</option>'
                    if settings.sidebar_open() else
                    '<option value="1">Open</option><option value="0" selected>Collapsed</option>'
                ),
                "{{LAN_ATTRS}}": _bind_suggestion_attrs(settings.lan_ip()),
                "{{TAILSCALE_ATTRS}}": _bind_suggestion_attrs(settings.tailscale_ip()),
                "{{AUTH_STATUS}}": "Enabled" if auth_state["enabled"] else "Disabled",
                "{{AUTH_OPTIONS}}": enabled_options,
                "{{AUTH_USERNAME}}": html.escape(str(auth_state["username"]), quote=True),
                "{{DISABLE_AUTH_FORM}}": disable_form,
                "{{AUTH_WARNING}}": html.escape(auth_warning),
                "{{SESSION_OPTIONS}}": session_options,
                "{{CORS_OPTIONS}}": cors_options,
                "{{CORS_ORIGINS}}": html.escape(", ".join(settings.cors_origins()), quote=True),
                "{{CENTRAL_OPTIONS}}": central_options,
                "{{CENTRAL_HOST}}": html.escape(central["host"], quote=True),
                "{{CENTRAL_PORT}}": html.escape(str(central["port"]), quote=True),
                "{{CENTRAL_SOURCE}}": html.escape(central["source"], quote=True),
                "{{CENTRAL_TOKEN_PLACEHOLDER}}": html.escape(
                    central["token_masked"] or "new ingest token", quote=True
                ),
                "{{CENTRAL_STATUS}}": html.escape(central_status),
                "{{SPIDER_STATUS}}": html.escape(spider_status),
                "{{SPIDER_FORMATS}}": spider_formats,
                "{{SPIDER_TIMEOUT}}": str(spider_state["timeout"]),
                "{{SPIDER_MAX_CHARS}}": str(spider_state["max_chars"]),
                "{{SPIDER_READABILITY}}": spider_readability,
                "{{SPIDER_CACHE}}": spider_cache,
                "{{SPIDER_KEY_PLACEHOLDER}}": html.escape(
                    spider_state["masked_key"] or "sk-...", quote=True
                ),
                "{{SPIDER_REMOVE_DISABLED}}": "" if spider_state["configured"] else " disabled",
                "{{CACHE_STATUS}}": cache_backend,
                "{{CACHE_OPTIONS}}": cache_options,
                "{{CACHE_URL}}": html.escape(str(cache_state["url"]), quote=True),
                "{{CACHE_TTL}}": str(cache_state["ttl"]),
                "{{DB_INFO}}": html.escape(
                    f"{db_info['label']} - {db_info['detail']}"
                ),
                "{{DB_STATUS}}": html.escape(
                    "Connected." if db_ok else f"Unavailable: {db_detail}"
                ),
                "{{NODES_HTML}}": nodes_html,
            },
            active="settings", query=query,
        )

    return _html_page(await _work(build))


@app.get("/maintenance")
async def maintenance_page(request):
    query = _query(request)

    def build() -> str:
        return _render_page(
            TEMPLATES / "maintenance.html",
            {
                "{{UPDATE_CARD}}": _render_update_card(
                    version.check(force="refresh" in query)
                ),
            },
            active="maintenance", query=query,
        )

    return _html_page(await _work(build))


@app.get("/logs/<key>")
async def service_log(request, key):
    spec = await _work(get_service, key)
    if spec is None:
        return _not_found()
    text, _ = await _work(read_log, spec, limit=20000)
    return _text(text)


@app.get("/logs/<key>/download")
async def service_log_download(request, key):
    spec = await _work(get_service, key)
    if spec is None:
        return _not_found()
    text, _ = await _work(read_log, spec)
    return _download(text, f"{spec.key}.log")


@app.get("/static/<path:path>")
async def static_file(request, path):
    name = Path(path).name  # ignore any path components
    static_files = {
        "daisyui.css", "theme.css", "style.css", "tailwind-browser.js", "live.js"
    }
    is_font = name.startswith("JetBrainsMono-") and name.endswith(".woff2")
    if name not in static_files and not is_font:
        return _not_found()
    target = STATIC_DIR / name
    if not target.is_file():
        return _not_found()
    mime = mimetypes.guess_type(name)[0] or "text/plain"
    content_type = mime + ("; charset=utf-8" if mime.startswith("text/") else "")
    # Only static assets get a cache lifetime; _SECURE_HEADERS still supplies
    # X-Content-Type-Options and dynamic responses keep their no-store default.
    return _response(
        await _work(_cached_static_bytes, str(target.resolve())),
        content_type,
        headers={"Cache-Control": "public, max-age=600"},
    )


@app.get("/plugins")
async def plugins_page(request):
    query = _query(request)

    def build() -> str:
        rows = plugins.all_plugins()
        snapshots = {item["key"]: item for item in statuses()}
        return _render_page(
            TEMPLATES / "plugins.html",
            {
                "{{CARDS}}": _render_plugin_cards(rows, snapshots),
                "{{PLUGIN_COUNT}}": str(len(rows)),
                "{{ENABLED_COUNT}}": str(sum(1 for row in rows if row["enabled"])),
            },
            active="plugins", query=query,
        )

    return _html_page(await _work(build))


@app.get("/plugins/install")
async def install_page(request):
    query = _query(request)
    return _html_page(await _work(lambda: _render_page(
        TEMPLATES / "install.html", {"{{HELP}}": INSTALL_HELP},
        active="install", query=query,
    )))


@app.get("/plugins/marketplace")
async def marketplace_page(request):
    query = _query(request)
    force = "refresh" in query

    def build() -> str:
        result = marketplace.available(force=force)
        note = (
            f"Catalog: {result['source']} &middot; checked {html.escape(str(result['checked_at']))}"
            f" &middot; {len(result.get('repositories', []))} repositories."
            if result["ok"] else html.escape(str(result["error"]))
        )
        return _render_page(
            TEMPLATES / "marketplace.html",
            {
                "{{NOTE}}": note,
                "{{REPOSITORIES}}": _render_repositories(result),
                "{{CARDS}}": _render_marketplace_items(result["items"]),
                "{{HELP_URL}}": html.escape(str(result["help_url"]), quote=True),
            },
            active="marketplace", query=query,
        )

    return _html_page(await _work(build))


@app.get("/plugins/sample.zip")
async def sample_zip(request):
    data = await _work(plugins.sample_zip)
    return _download_bytes(data, "sample-plugin.zip", "application/zip")


@app.get("/plugins/<key>/configure")
async def configure_page(request, key):
    row = await _work(plugins.get_plugin, key)
    if row is None:
        return _not_found()

    def build() -> str:
        return _render_page(
            TEMPLATES / "configure.html",
            {
                "{{PLUGIN_NAME}}": html.escape(str(row["name"])),
                "{{FORM}}": _render_config_form(row),
            },
            active="plugins", query=_query(request),
        )

    return _html_page(await _work(build))


@app.get("/scheduler")
async def scheduler_page(request):
    query = _query(request)
    return _html_page(await _work(lambda: _render_page(
        TEMPLATES / "scheduler.html", _render_jobs(query),
        active="scheduler", query=query,
    )))


@app.get("/scheduler/new")
async def scheduler_new_page(request):
    query = _query(request)

    def build() -> str:
        values = _render_jobs(query)
        values["{{FORM}}"] = _render_job_form(None)
        return _render_page(
            TEMPLATES / "scheduler.html", values,
            active="scheduler", query=query,
        )

    return _html_page(await _work(build))


@app.get("/scheduler/<job_id>/edit")
async def scheduler_edit_page(request, job_id):
    parsed = _job_id(job_id)
    if parsed is None or db.get_scheduled_job(parsed) is None:
        return _not_found()
    query = _query(request)
    return _html_page(await _work(lambda: _render_page(
        TEMPLATES / "scheduler.html", _render_jobs(query, parsed),
        active="scheduler", query=query,
    )))


@app.get("/api/scheduler/runs/<job_id>")
async def scheduler_runs(request, job_id):
    parsed = _job_id(job_id)
    if parsed is None:
        return _not_found()
    raw = _query(request).get("lines", ["50"])[0]
    try:
        lines = min(max(int(raw), 1), 200)
    except ValueError:
        lines = 50
    return _json(await _work(_job_log_payload, parsed, lines))


# --- POST routes --------------------------------------------------------------

@app.post("/ai/keys")
async def save_ai_key(request):
    form = _form(request)
    provider = await _work(ai.get_provider, _field(form, "provider"))
    if provider is None:
        return _flash(False, "Unknown AI provider.", "/ai")
    location = "/ai?" + urlencode({"provider": str(provider["key"])})
    return await _work(_save_ai_key, provider, form, location)


@app.post("/ai/keys/clear")
async def clear_ai_key(request):
    form = _form(request)
    provider = await _work(ai.get_provider, _field(form, "provider"))
    if provider is None:
        return _flash(False, "Unknown AI provider.", "/ai")
    location = "/ai?" + urlencode({"provider": str(provider["key"])})
    await _work(ai.clear_key, str(provider["key"]))
    logger.info("Removed AI API key for {}", provider["key"])
    return _flash(True, f"Removed the {provider['label']} API key.", location)


@app.post("/maintenance/logs/clear")
async def clear_app_logs(request):
    removed, freed = await _work(logging_setup.clean_old_logs)
    return _flash(
        True,
        f"Removed {removed} old log file(s) ({_human_size(freed)}).",
        "/maintenance",
    )


@app.post("/maintenance/version/check")
async def check_version(request):
    check = await _work(version.check, force=True)
    if check["ok"]:
        message = (
            f"Update available: {check['latest']}."
            if check["update_available"] else f"You are up to date: {check['current']}."
        )
    else:
        message = str(check["error"])
    return _flash(check["ok"], message[:300], "/maintenance")


@app.post("/maintenance/update/git")
async def update_via_git(request):
    ok, message = await _work(version.update_via_git)
    logger.info("Update via git: ok={} | {}", ok, message)
    return _flash(ok, message[:300], "/maintenance")


@app.post("/auth/setup")
async def setup_submit(request):
    if not await _work(auth.needs_setup):
        return _redirect("/auth/login")
    form = _form(request)
    try:
        await _work(
            auth.set_credentials, _field(form, "username"), _field(form, "password")
        )
    except ValueError as exc:
        return _flash(
            False, str(exc),
            "/auth/setup?next=" + quote(_safe_next(_field(form, "next", "/")), safe=""),
        )
    logger.warning("Initial administrator credentials created for {}", auth.username())
    return _flash(True, "Administrator account created; sign in to continue.", "/auth/login")


@app.post("/auth/login")
async def login_submit(request):
    if not await _work(auth.enabled):
        return _redirect("/")
    form = _form(request)
    next_url = _safe_next(_field(form, "next", "/"))
    ip = request.ip or request.remote_addr or "unknown"
    if await _work(auth.too_many_attempts, ip):
        logger.warning("Login throttled for {}", ip)
        return _flash(
            False, "Too many attempts; try again shortly.",
            "/auth/login?next=" + quote(next_url, safe=""),
        )
    ok = await _work(
        auth.authenticate, _field(form, "username"), _field(form, "password")
    )
    if not ok:
        await _work(auth.record_failure, ip)
        logger.warning("Failed login from {}", ip)
        return _flash(
            False, "Invalid username or password.",
            "/auth/login?next=" + quote(next_url, safe=""),
        )
    await _work(auth.clear_attempts, ip)
    logger.info("Successful sign-in from {}", ip)
    response = _redirect(next_url)
    token = await _work(auth.issue_session, auth.username())
    # Sanic defaults secure=True; a Secure cookie would be dropped on the plain
    # HTTP loopback this panel uses by default.
    response.add_cookie(
        auth.SESSION_COOKIE, token, max_age=auth.SESSION_SECONDS,
        httponly=True, samesite="Lax", path="/",
        secure=request.scheme == "https",
    )
    return response


@app.post("/auth/logout")
async def logout(request):
    response = _redirect("/auth/login")
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


@app.post("/settings/auth")
async def save_auth(request):
    return await _work(_save_auth, _form(request))


@app.post("/settings/auth/disable")
async def disable_auth(request):
    auth.disable()
    logger.warning("Authentication disabled")
    return _flash(True, "Authentication disabled.", "/settings")


@app.post("/settings/cache")
async def save_cache(request):
    return await _work(_save_cache, _form(request))


@app.post("/settings/cors")
async def save_cors(request):
    return await _work(_save_cors, _form(request))


@app.post("/settings/central-logger")
async def save_central_logger(request):
    return await _work(_save_central_logger, _form(request))


@app.post("/settings/central-logger/test")
async def test_central_logger(request):
    return await _work(_test_central_logger, _form(request))


@app.post("/settings/spider")
async def save_spider(request):
    return await _work(_save_spider, _form(request))


@app.post("/settings/spider/test")
async def test_spider(request):
    return await _work(_test_spider, _form(request))


@app.post("/settings/spider/clear")
async def clear_spider(request):
    return await _work(_clear_spider, _form(request))


@app.post("/settings/bind-host")
async def save_bind_host(request):
    form = _form(request)
    return await _work(
        _save_bind_host, form,
        str(app.ctx.bound_host), int(app.ctx.bound_port),
    )


@app.post("/settings/sidebar")
async def save_sidebar(request):
    return await _work(
        _save_sidebar, _form(request), request.headers.get("accept", "")
    )


@app.post("/plugins/install")
async def install_plugin(request):
    upload = request.files.get("archive") if request.files else None
    if upload is None:
        return _flash(False, "Choose a .zip file to upload.", "/plugins/install")
    try:
        def install():
            row = plugins.install_from_zip(upload.body, upload.name)
            logger.info("Installed plugin {} from {}", row["key"], upload.name)
            return row

        row = await _work(install)
    except PluginError as exc:
        logger.warning("Plugin install rejected: {}", exc)
        return _flash(False, str(exc), "/plugins/install")
    except (ValueError, UnicodeDecodeError) as exc:
        logger.warning("Could not read plugin upload: {}", exc)
        return _flash(False, f"Could not read the upload: {exc}", "/plugins/install")
    except Exception as exc:
        logger.exception("Unexpected error while installing plugin")
        return _flash(False, f"Unexpected error: {exc}", "/plugins/install")
    return _flash(
        True, f"Installed plugin '{row['name']}'. Enable it to use it."
    )


@app.post("/plugins/marketplace/refresh")
async def refresh_marketplace(request):
    result = await _work(marketplace.available, force=True)
    return _flash(
        result["ok"],
        "Marketplace catalog refreshed." if result["ok"] else str(result["error"])[:300],
        "/plugins/marketplace",
    )


@app.post("/plugins/marketplace/install")
async def install_marketplace(request):
    form = _form(request)
    key = _field(form, "key")
    repository = _field(form, "repository")
    return await _work(_install_marketplace_plugin, key, repository)


@app.post("/plugins/marketplace/repositories/add")
async def add_marketplace_repository(request):
    form = _form(request)
    result = await _work(
        marketplace.add_repository, _field(form, "name"), _field(form, "url")
    )
    return _flash(result["ok"], result["message"], "/plugins/marketplace")


@app.post("/plugins/marketplace/repositories/remove")
async def remove_marketplace_repository(request):
    result = await _work(
        marketplace.remove_repository, _field(_form(request), "id")
    )
    return _flash(result["ok"], result["message"], "/plugins/marketplace")


# POST must be registered on the exact configure URI as well as the <action>
# pattern: Sanic resolves the static GET-only /plugins/<key>/configure route
# first and raises 405 before ever trying the dynamic POST routes.
@app.post("/plugins/<key>/configure", name="plugin_configure_action")
@app.post("/plugins/<key>/<action>", name="plugin_action")
async def plugin_action(request, key, action="configure"):
    if action not in PLUGIN_ACTIONS:
        return _not_found()
    row = await _work(plugins.get_plugin, key)
    if row is None:
        return _not_found()
    try:
        if action == "configure":
            return await _work(_save_config, row, _form(request))
        if action == "enable":
            return await _work(_set_enabled, row, True)
        if action == "disable":
            return await _work(_set_enabled, row, False)
        return await _work(_remove_plugin, row)
    except PluginError as exc:
        logger.warning("Plugin action {} on {} failed: {}", action, key, exc)
        return _flash(False, str(exc))
    except Exception as exc:
        logger.exception("Unexpected error in plugin action {} on {}", action, key)
        return _flash(False, f"Unexpected error: {exc}")


@app.post("/service/<key>/<action>")
async def service_action(request, key, action):
    spec = await _work(get_service, key)
    if spec is None or action not in ACTIONS:
        return _not_found()
    try:
        ok, message = await _work(ACTIONS[action], spec)
    except Exception as exc:
        logger.exception("Unexpected error during {} on {}", action, spec.key)
        ok, message = False, f"Unexpected error: {exc}"
    logger.info(
        "Service action {} on {}: ok={} | {}", action, spec.key, ok, message
    )
    return _flash(ok, message, "/")


@app.post("/logs/<key>/clear")
async def clear_service_log(request, key):
    spec = await _work(get_service, key)
    if spec is None:
        return _not_found()
    try:
        await _work(clear_log, spec)
        ok, message = True, f"Cleared the log for {spec.name}."
    except Exception as exc:
        logger.exception("Unexpected error while clearing the log for {}", spec.key)
        ok, message = False, f"Unexpected error: {exc}"
    logger.info(
        "Service action clear-log on {}: ok={} | {}", spec.key, ok, message
    )
    return _flash(ok, message, "/")


def _save_job(form: dict[str, list[str]], query: dict[str, list[str]], job_id: int | None) -> HTTPResponse:
    try:
        values = scheduler.validate_job(
            _field(form, "name"), _field(form, "job_type"),
            _field(form, "interval"), _field(form, "config", "{}"),
        )
        values["enabled"] = _field(form, "enabled") in {"1", "true", "yes", "on"}
        if job_id is None:
            scheduler.create_job(values)
            message = f"Created job '{values['name']}'."
        else:
            scheduler.update_job(job_id, values)
            message = f"Saved job '{values['name']}'."
    except ValueError as exc:
        logger.warning("Scheduler form rejected: {}", exc)
        return _html_page(_render_page(
            TEMPLATES / "scheduler.html", _render_jobs(query, job_id, str(exc)),
            active="scheduler", query=query,
        ))
    return _flash(True, message, "/scheduler")


@app.post("/scheduler")
async def create_scheduler_job(request):
    form = _form(request)
    return await _work(_save_job, form, _query(request), None)


@app.post("/scheduler/<job_id>/edit")
async def edit_scheduler_job(request, job_id):
    parsed = _job_id(job_id)
    if parsed is None or db.get_scheduled_job(parsed) is None:
        return _not_found()
    form = _form(request)
    return await _work(_save_job, form, _query(request), parsed)


@app.post("/scheduler/<job_id>/delete")
async def delete_scheduler_job(request, job_id):
    parsed = _job_id(job_id)
    if parsed is None or db.get_scheduled_job(parsed) is None:
        return _not_found()
    await _work(db.delete_scheduled_job, parsed)
    logger.info("Deleted scheduled job {}", parsed)
    return _flash(True, "Deleted the scheduled job.", "/scheduler")


@app.post("/scheduler/<job_id>/toggle")
async def toggle_scheduler_job(request, job_id):
    parsed = _job_id(job_id)
    if parsed is None:
        return _not_found()
    job = await _work(db.get_scheduled_job, parsed)
    if job is None:
        return _not_found()
    enabled = not bool(job["enabled"])
    await _work(scheduler.set_enabled, parsed, enabled)
    return _flash(True, f"Job {'enabled' if enabled else 'disabled'}.", "/scheduler")


@app.post("/scheduler/<job_id>/run")
async def run_scheduler_job(request, job_id):
    parsed = _job_id(job_id)
    if parsed is None:
        return _not_found()
    try:
        queued = await _work(scheduler.run_now, parsed)
    except ValueError:
        return _not_found()
    if not queued:
        return _flash(False, "That job is already running.", "/scheduler")
    return _flash(True, "Job queued; check Run log for the result.", "/scheduler")


# Catch-all MUST stay last: core routes always win over plugin page paths.
@app.get("/<catchall:path>")
async def plugin_page(request, catchall):
    path = "/" + catchall.lstrip("/")
    pages = await _work(plugins.plugin_pages)
    page = next((item for item in pages if item["path"] == path), None)
    if page is None:
        return _not_found_for(request)
    return await _work(_plugin_page_response, page, _query(request))


def _plugin_post_response(
    page: dict, query: dict[str, list[str]], form: dict[str, list[str]]
) -> HTTPResponse:
    """POST bridge for plugin JSON handlers: form fields arrive as query-style lists.

    Plugin pages are matched by the same registry as GET pages. Only ``json``
    pages accept POST; the declared handler receives the merged dict-of-lists,
    so existing handlers that take a single ``query`` argument keep working.
    """
    try:
        module = plugins.load_page_module(str(page["key"]))
        handler = getattr(module, str(page["handler"]), None)
        if not callable(handler):
            return _not_found()
        payload = {key: list(values) for key, values in query.items()}
        for key, values in form.items():
            payload[key] = payload.get(key, []) + list(values)
        result = handler(payload)
        if not isinstance(result, dict):
            raise ValueError("JSON page handler must return an object.")
        return _json(result)
    except (plugins.PluginError, OSError, ValueError) as exc:
        logger.warning("Plugin POST {} failed: {}", page.get("path"), exc)
        return _json({"ok": False, "message": str(exc)[:300]})
    except Exception:
        logger.exception("Unexpected error in plugin POST {}", page.get("path"))
        return _json({"ok": False, "message": "Plugin action failed."})


@app.post("/<catchall:path>")
async def plugin_page_post(request, catchall):
    """Dispatch form POSTs to enabled plugin JSON pages (POST bridge)."""
    path = "/" + catchall.lstrip("/")
    pages = await _work(plugins.plugin_pages)
    page = next(
        (item for item in pages if item["path"] == path and item.get("kind") == "json"),
        None,
    )
    if page is None:
        return _not_found()
    return await _work(_plugin_post_response, page, _query(request), _form(request))


@app.websocket("/ws/plugin/<key>/<path:path>")
async def plugin_websocket(request, ws, key, path):
    """Trusted plugin bridge for WebSockets (used by SSH Toolkit's terminal).

    The plugin key is resolved through the DB registry: only enabled plugins
    may attach a handler, and request data never selects a module or command.
    """
    try:
        if auth.enabled() and auth.read_session(request.cookies.get(auth.SESSION_COOKIE, "")) is None:
            await ws.close()
            return
        row = await _work(plugins.get_plugin, key)
        if row is None or not row.get("enabled"):
            await ws.close()
            return
        module = await _work(plugins.load_page_module, key)
        handler = getattr(module, "ws_handler", None)
        if not asyncio.iscoroutinefunction(handler):
            await ws.close()
            return
        await handler(request, ws, path)
    except Exception:
        logger.exception("Plugin WebSocket {} failed", key)
        try:
            await ws.close()
        except Exception:
            pass


@app.get("/api/nodes")
async def api_nodes(request):
    """Registered nodes with display names; secrets are never returned."""
    return _json(await _work(nodes.public_nodes))


@app.post("/api/nodes")
async def api_nodes_save(request):
    form = dict(_form(request))
    action = _field(form, "action")
    if action == "save":
        try:
            node = await _work(nodes.upsert, {
                "key": _field(form, "key"), "name": _field(form, "name"),
                "url": _field(form, "url"), "token": _field(form, "token"),
                "enabled": _field(form, "enabled", "1") != "0",
            })
        except ValueError as exc:
            return _json({"ok": False, "message": str(exc)})
        stored = nodes.find_node(node["key"]) or node
        url = _PANEL_URL or node_deploy.panel_url(
            settings.bind_host(), int(os.environ.get("CONTROL_PANEL_PORT", "8765"))
        )
        bootstrap = node_deploy.bootstrap_command(stored, url)
        message = f"Saved node {node['name']}."
        if _field(form, "deploy") == "1":
            connection = _field(form, "ssh_connection")
            deploy_ok = False
            if not connection:
                message += " Choose a saved SSH connection to deploy automatically."
            else:
                result = await _work(node_deploy.deploy_via_ssh, stored, connection, url, 180)
                deploy_ok = bool(result["ok"])
                message += (" " if deploy_ok else " Deployment failed: ") + result["message"]
            return _json({"ok": True, "message": message, "bootstrap": bootstrap,
                          "node": node, "deploy_ok": deploy_ok})
        return _json({"ok": True, "message": message, "node": node, "bootstrap": bootstrap})
    if action == "command":
        stored = nodes.find_node(_field(form, "key"))
        if stored is None:
            return _json({"ok": False, "message": "Node not found."})
        url = _PANEL_URL or node_deploy.panel_url(
            settings.bind_host(), int(os.environ.get("CONTROL_PANEL_PORT", "8765"))
        )
        return _json({"ok": True, "message": "Copy this command onto the node.",
                      "bootstrap": node_deploy.bootstrap_command(stored, url)})
    if action == "delete":
        removed = await _work(nodes.delete, _field(form, "key"))
        return _json({"ok": removed,
                      "message": "Node removed." if removed else "Node not found."})
    if action == "ping":
        result = await _work(nodes.ping, _field(form, "key"))
        return _json(result)
    return _json({"ok": False, "message": "Unknown action."})


@app.post("/api/node/ping")
async def api_node_ping(request):
    """Signed health check a Docker worker can use to verify the panel link."""
    node = getattr(request.ctx, "node", None) or {}
    return _json({"ok": True, "node": {k: v for k, v in node.items() if k != "token"}})


@app.post("/api/nodes/result")
async def api_node_result(request):
    """Go worker reports a finished job run into the shared run log."""
    try:
        payload = json.loads((await request.body()).decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return _json({"ok": False, "message": "Invalid JSON."})
    if not isinstance(payload, dict):
        return _json({"ok": False, "message": "Expected an object."})
    try:
        run_id = int(payload.get("run_id"))
    except (TypeError, ValueError):
        return _json({"ok": False, "message": "Missing run_id."})
    ok = await _work(db.finish_job_run, run_id, bool(payload.get("ok")),
                     str(payload.get("message") or "")[:500],
                     str(payload.get("output") or "")[:20000])
    return _json({"ok": ok, "message": "Result recorded." if ok else "Run not found."})


@app.exception(NotFound)
async def not_found(request, exception):
    """Unmatched browser routes get the themed page; APIs stay plain text."""
    return _not_found_for(request)


# --- in-process server ---------------------------------------------------------

class SanicServer:
    """Run the Sanic app in a background thread with its own event loop.

    The TUI starts/stops this in-process so service and bind-IP actions are
    immediate and never leave an orphan server process. Sanic's router can only
    be finalized once, so ``server.startup()`` runs on the first start only.
    """

    _startup_done = False

    def __init__(self, host: str, port: int, workers: int = 1) -> None:
        self.host = host
        self.port = port
        # Kept on the instance for diagnostics. create_server() itself is
        # single-process; --workers > 1 uses Sanic's multiprocess runner in
        # main() (server-only launches), which keeps the TUI/GUI in-process.
        self.workers = workers
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.server = None
        self._ready = threading.Event()
        self._error: Exception | None = None
        self._stop_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.thread is not None and self.server is not None

    def start(self) -> None:
        if self.thread is not None:
            raise RuntimeError("Server is already running.")
        # Storage and cache settings must exist before any route (or plugin)
        # reads them, in server-only, TUI and GUI launches alike.
        db.init_db()
        cache.configure()
        auth.log_disabled_warning()
        self._ready.clear()
        self._error = None
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(
            target=self._run, name="sanic-server", daemon=True
        )
        self.thread.start()
        if not self._ready.wait(timeout=15):
            self._cleanup()
            raise TimeoutError("Sanic server did not start within 15 seconds.")
        if self._error is not None:
            error, self._error = self._error, None
            logger.error("Sanic startup failed: {}", error)
            self._cleanup()
            raise error

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._serve())
        except RuntimeError as exc:
            if "Event loop stopped before Future completed" in str(exc):
                logger.debug("Sanic server loop stopped during shutdown")
            else:
                logger.exception("Sanic server thread failed")
        except Exception:
            logger.exception("Sanic server thread failed")

    async def _serve(self) -> None:
        try:
            server = await app.create_server(
                host=self.host, port=self.port, access_log=False
            )
            if not SanicServer._startup_done:
                await server.startup()
                SanicServer._startup_done = True
            app.ctx.bound_host = self.host
            app.ctx.bound_port = self.port
            self.server = server
            # Jobs run only while the web server is up (TUI, GUI and server-only
            # launches all use this class). In dedicated-worker mode the panel
            # enqueues jobs but does not consume them.
            if scheduler.should_run_in_panel():
                scheduler.start()
        except Exception as exc:
            self._error = exc
            self._ready.set()
            scheduler.stop()
            return
        self._ready.set()
        try:
            await server.serve_forever()
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Sanic server stopped unexpectedly")
        finally:
            if scheduler.should_run_in_panel():
                scheduler.stop()
            self.server = None
            try:
                await server.after_stop()
            except Exception:
                logger.exception("Sanic server shutdown listener failed")

    @staticmethod
    def _drain(loop: asyncio.AbstractEventLoop) -> None:
        """Cancel leftover tasks on a loop whose thread has already exited."""
        pending = list(asyncio.all_tasks(loop))
        for task in pending:
            task.cancel()
        if pending:
            # gather() binds to the calling thread's current loop, so make
            # this (stopped) loop current before awaiting it.
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            finally:
                asyncio.set_event_loop(None)

    def stop(self) -> None:
        with self._stop_lock:
            loop, thread, server = self.loop, self.thread, self.server
            if loop is None or thread is None:
                return

            async def shutdown() -> None:
                if server is None:
                    return
                try:
                    server.close()
                    # asyncio's serve_forever() waits for every connection to
                    # finish. Browsers keep idle keep-alive sockets open, so
                    # close idle ones and abort stragglers; otherwise the
                    # server thread never exits and the loop stays running.
                    connections = list(getattr(server, "connections", ()))
                    for connection in connections:
                        close_if_idle = getattr(connection, "close_if_idle", None)
                        if callable(close_if_idle):
                            close_if_idle()
                    if connections:
                        await asyncio.sleep(0.2)
                    for connection in connections:
                        abort = getattr(connection, "abort", None)
                        if callable(abort):
                            abort()
                except Exception:
                    logger.exception("Error while shutting down the Sanic server")

            try:
                loop.call_soon_threadsafe(lambda: loop.create_task(shutdown()))
            except RuntimeError:
                pass
            thread.join(timeout=6)
            if thread.is_alive():
                # Last resort: force the loop to stop so stop() cannot hang.
                try:
                    loop.call_soon_threadsafe(loop.stop)
                except RuntimeError:
                    pass
                thread.join(timeout=5)
            if thread.is_alive():
                logger.warning("Sanic server thread did not stop within 11 seconds")
            else:
                self._drain(loop)
            if not loop.is_running() and not loop.is_closed():
                loop.close()
            self.loop = None
            self.thread = None
            self.server = None

    def _cleanup(self) -> None:
        loop, thread = self.loop, self.thread
        if thread is not None and thread.is_alive() and loop is not None:
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                pass
            thread.join(timeout=5)
        if loop is not None and not loop.is_closed() and (thread is None or not thread.is_alive()):
            self._drain(loop)
        if loop is not None and not loop.is_closed() and not loop.is_running():
            loop.close()
        self.loop = None
        self.thread = None
        self.server = None


# Module-level so Sanic's spawned workers can resolve them by reference.
async def _multiprocess_jobs_start(current_app, loop) -> None:
    if scheduler.should_run_in_panel():
        await asyncio.to_thread(scheduler.start)


async def _multiprocess_jobs_stop(current_app, loop) -> None:
    await asyncio.to_thread(scheduler.stop)


_MULTIPROCESS_LISTENERS = False


def _register_multiprocess_listeners() -> None:
    global _MULTIPROCESS_LISTENERS
    if _MULTIPROCESS_LISTENERS:
        return
    app.listener("main_process_start")(_multiprocess_jobs_start)
    app.listener("main_process_stop")(_multiprocess_jobs_stop)
    _MULTIPROCESS_LISTENERS = True


def _run_multiprocess(host: str, port: int, workers: int) -> int:
    """Server-only launch with Sanic's worker manager (research.md stage 1).

    The TUI/GUI keep using the in-process :class:`SanicServer` so bind-IP
    restarts stay local. Only job dispatch is gated to the primary process;
    with the Redis Streams transport the consumer group gives each job to one
    worker exactly once.
    """
    db.init_db()
    cache.configure()
    auth.log_disabled_warning()
    plugins.ensure_seeded()
    app.ctx.bound_host = host
    app.ctx.bound_port = port

    _register_multiprocess_listeners()
    logger.info("Starting {} Sanic workers on {}:{}", workers, host, port)
    app.run(host=host, port=port, workers=workers, access_log=False, motd=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ZerrKit - Power User Toolkit (local web server)")
    parser.add_argument(
        "--host", default=None,
        help="Bind address (default: saved bind IP or 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CONTROL_PANEL_PORT", "8765")),
        help="Bind port (default: 8765 or CONTROL_PANEL_PORT)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=int(os.environ.get("ZKIT_WORKERS", "1")),
        help="Sanic worker processes, 1-16 (default: 1 or ZKIT_WORKERS); server-only",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Mirror logs to the console (or set ZBCP_VERBOSE=1)",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.workers <= 16:
        parser.error("--workers must be between 1 and 16")
    args.host = args.host or settings.bind_host()
    global _PANEL_URL
    _PANEL_URL = node_deploy.panel_url(args.host, args.port)
    logging_setup.configure(verbose=args.verbose or None)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _interrupt)

    if args.workers > 1:
        try:
            return _run_multiprocess(args.host, args.port, args.workers)
        except KeyboardInterrupt:
            logger.info("Server stopped")
            return 0

    bind = args.host
    next_host: str | None = None
    runner: SanicServer | None = None

    def request_restart(new_host: str) -> None:
        """Called from the restart thread when the bind IP changes in the UI."""
        nonlocal next_host
        next_host = new_host
        if runner is not None:
            runner.stop()

    set_restart_callback(request_restart)
    try:
        plugins.ensure_seeded()
        first_start = True
        while True:
            runner = SanicServer(bind, args.port)
            try:
                runner.start()
            except OSError as exc:
                logger.error("Cannot bind {}:{}: {}", bind, args.port, exc)
                print(f"Cannot bind {bind}:{args.port}: {exc}", flush=True)
                print("Choose another port with --port or CONTROL_PANEL_PORT.", flush=True)
                return 1
            except Exception as exc:
                logger.exception("Could not start the Sanic server")
                print(f"Could not start the server: {exc}", flush=True)
                return 1
            if first_start:
                print(f"Host control panel: http://{bind}:{args.port} (Ctrl+C to stop)", flush=True)
                print(f"Detected host OS: {host.display_name()}", flush=True)
                first_start = False
            else:
                print(f"Server restarted on http://{bind}:{args.port}", flush=True)
            if auth.enabled():
                print("Authentication enabled — sign in at /auth/login.", flush=True)
            elif settings.is_loopback(bind):
                print("No authentication — keep this bound to localhost.", flush=True)
            else:
                logger.warning("Binding to {} without authentication", bind)
                print(
                    f"WARNING: no authentication and bound to {bind} — enable authentication "
                    "in Settings before exposing this panel.",
                    flush=True,
                )
            logger.info(
                "Server listening on {}:{} (host OS: {})", bind, args.port, host.display_name()
            )
            try:
                while runner.running:
                    time.sleep(0.3)
            except KeyboardInterrupt:
                runner.stop()
                break
            runner.stop()
            if not next_host:
                break
            bind, next_host = next_host, None
    finally:
        set_restart_callback(None)
        if runner is not None:
            runner.stop()
        logger.info("Server stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
