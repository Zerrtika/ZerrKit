# Plugin pages

A plugin can contribute whole pages to the web app without changing core
routes. This is how System Monitor provides `/resources`, `/processes` and
`/api/app-usage`, and how the optional Win11GamingToolkit plugin provides seven
`/win11-gaming*` pages plus the `/api/gaming-tweaks/*` and
`/api/gaming-performance/*` JSON handlers from one install. A
page handler may also perform an
explicit action before rendering: read a fixed `action` key from the query,
resolve a registry key from constants in `pages.py`, then render the refreshed
state. Request values must never become a command or a filesystem path.

## Manifest

```json
"pages": {
  "resources": {
    "path": "/resources",
    "title": "Resources",
    "nav": "Resources",
    "icon": "chip",
    "kind": "html",
    "template": "resources.html",
    "handler": "render_resources"
  },
  "app_usage": {
    "path": "/api/app-usage",
    "kind": "json",
    "handler": "app_usage"
  }
}
```

- `path` must start with `/` and use simple URL characters. Core routes are
  checked first, so a plugin cannot shadow them.
- `kind` is `html` (default) or `json`. HTML entries need a `template` path
  relative to the plugin folder; JSON entries do not.
- `handler` is a function name in the plugin's `pages.py`. It is optional, but
  without it the template receives no values.
- `title`, `nav` and `icon` are optional. Entries with `nav` get a sidebar link.
  Known icons: `chip`, `list`; anything else falls back to the generic activity
  icon.
- `group` is optional. Pages sharing the same `group` string are rendered as one
  nested daisyUI dropdown **inside the sidebar's Toolkits menu** (parent label =
  the group name); the dropdown opens automatically while one of its child pages
  is active. Pages without a group stay as flat links outside Toolkits, except
  System Monitor's `/resources` and `/processes` pages: the core places them in
  the **Maintenance** dropdown as "Resources" and "List processes".
  Win11GamingToolkit uses group `Win11GamingToolkit` for all seven of its pages,
  so they appear in one nested dropdown. Plugins can also add their own items to
  the Toolkits menu through the [`toolkits` hook](hooks.md). The Toolkits dropdown
  is omitted entirely when neither a plugin group nor a `toolkits` hook provides
  items.
- `order` is an optional integer 0–99 controlling the position inside a grouped
  dropdown. Page keys are stored alphabetically, so without `order` the links
  would be sorted by key; Win11GamingToolkit orders Overview (0) through
  Performance Meter (6).
- `live` is an optional comma-separated list of section names this page
  refreshes through the shared `/api/live` poll. The core adds those sections
  to the page's `data-live-sections` attribute; the plugin's `live_data()`
  handler supplies the values. System Monitor sets `live: "processes"` on its
  `/processes` page. Pages without `live` only receive the `usage` section for
  the navbar badge and do not refresh their own content.

Networking Toolkit uses two HTML pages in one group (`/network/ports`,
`/network/map`) plus the `/api/network/ports` JSON handler. Both HTML pages
poll that JSON endpoint themselves every ten seconds, so they do not declare
`live`. Database Toolkit uses four grouped HTML pages (`/database/engines`,
`/database/schemas`, `/database/sql`, `/database/backups`), one JSON action
bridge (`/api/database`) and a widget snapshot (`/api/database/status`); its SQL
editor and all CRUD forms post through that bridge. Its `pages.py` also exports
the `db_backup` scheduler job type without any manifest field. Firewall Toolkit
uses four grouped HTML pages (`/firewall/engines`, `/firewall/iptables`,
`/firewall/ufw`, `/firewall/nftables`) and two JSON pages (`/api/firewall`,
`/api/firewall/status`); it declares only the `linux` platform.

Credentials Toolkit has one HTML page (`/credentials/vault`, group
**Credentials Toolkit**) and one JSON bridge (`/api/credentials`). Its actions
are fixed names (`list`, `get`, `save`, `delete`, `generate_password`,
`generate_key`); password generation uses `secrets`, and key generation calls
`ssh-keygen` with fixed argv. SSH Toolkit has three grouped HTML pages
(`/ssh/connections`, `/ssh/terminal` and `/ssh/settings`) and three JSON pages
(`/api/ssh`, `/api/ssh/credentials` and `/api/ssh/settings`). The settings page stores the terminal theme (font, size, colours) in
`runtime/plugin_data/ssh_toolkit/settings.json`; the shell is set per connection
and passed as a fixed ssh argument. Values are validated before use. It also implements `ws_handler` for the core's
WebSocket bridge (below); the terminal page keeps a session id in local
storage so a browser refresh or a fresh login reattaches to the same remote
process.

Bookmarks has two HTML pages (`/bookmarks/list` and `/bookmarks/settings`) and
one JSON bridge (`/api/bookmarks`). Its pages declare no `nav` and no `group`:
the core would otherwise add "List" and "Settings" as flat links, so the
plugin's `sidebar` hook renders one **Bookmarks** dropdown directly below
**Plugins** and marks its active link itself. The list page is server-rendered
from GET parameters (`q`, repeated `tag`, `sort`, `dir`) and edits post to the
JSON bridge (`list`, `get`, `save`, `delete`, `fetch_metadata`, `fetch_ai`,
`compile_index`, `save_settings`, `status`). The settings page saves the AI
provider/model and the Spider toggle through the same bridge with an AJAX call,
and compiles the search index on demand. See
[plugins.md](plugins.md#bookmarks-bookmarks-010) for the metadata, AI and index
details.

Wiki follows the same pattern with two HTML pages (`/wiki/pages`,
`/wiki/settings`) and one JSON bridge (`/api/wiki`). Its `sidebar` hook declares
`"order": 0`, so the **Wiki** dropdown renders directly below **Plugins** and
before the unordered Bookmarks fragment. `/wiki/pages` has a search bar, a page
list and a rendered-Markdown viewer; `?mode=new` and `?mode=edit&id=…` show the
Markdown editor with a debounced live preview, per-run prompt and AI enhance
buttons. Actions are fixed names (`list`, `get`, `save`, `delete`, `preview`,
`enhance`, `save_settings`, `test_storage`, `migrate_storage`, `compile_index`,
`status`). See [plugins.md](plugins.md#wiki-wiki-010) for storage and AI details.

Win11GamingToolkit keeps its three tool sets in isolated modules loaded by
`pages.py`, but declares them in one manifest: seven HTML pages and four JSON
handlers. Its performance HTML handler builds the controls and eight graph cards
and embeds a polling script;
the JSON handlers return the process list, the latest sample with its history,
and the result of a settings change. The settings handler also accepts
`action=install_presentmon`, which starts a fixed `Intel.PresentMon` winget
package ID in a separate argv list — no request data reaches winget — in its
own console. Settings changes validate a numeric PID
against the current process list and an interval against 1/2/3/5/10 seconds,
then write `monitor.json` in the persistent data root
(`runtime/plugin_data/win11gamingtoolkit/`, `ZBCP_DATA_DIR` override); a legacy
in-folder file is migrated on first load. All four handlers return early with
a Windows-only notice on other hosts.

## Handler contract

`plugins.load_page_module(key)` imports `plugins/<key>/pages.py` via
`importlib.util.spec_from_file_location` and caches it per plugin. Handlers are
called with the request's parsed query dict (`dict[str, list[str]]`).

- HTML handler: return a dict of template tokens, e.g.
  `{"{{RESOURCES}}": "<section>...</section>"}`. The core replaces those tokens
  in the plugin template and then renders it through the shared shell.
- JSON handler: return a dict; the core serializes it with `json.dumps`.
- Live-data handler: a page with `live` may implement
  `live_data(sections, query)` (sections is a set, query the parsed query dict).
  The returned dict is merged into `/api/live`; see
  [endpoints.md](endpoints.md#shared-live-poll). System Monitor returns `usage`
  values for the navbar badge and pre-rendered `html` for the process list.
- Navbar status: `nav_status(query)` is optional and needs no manifest field.
  It returns a list of `{"label", "kind", "title"}` badges; the core calls it on
  every enabled plugin's page module and puts the result in `/api/live` as
  `nav_alerts`, which the shared navbar renders. Win11GamingToolkit uses
  it for its "Perf meter on" warning.
- Scheduler jobs: `SCHEDULER_JOBS` is an optional dict of job types a plugin
  exports to the core scheduler (no manifest field). Each entry has `label`,
  `description`, `handler` (a function name in `pages.py`) and `default_config`.
  The handler is called with the job's validated JSON config and returns a dict
  with `ok`, `message` and optional `lines` for the run log. DDNS Toolkit exports
  `ddns_sync`; see [architecture.md](architecture.md#scheduler).
- Exceptions are logged; HTML failures return 404 and JSON failures are handled
  by the core error path.
- WebSocket handler: a trusted plugin may define
  `async def ws_handler(request, ws, path)`. The core exposes it at
  `/ws/plugin/<key>/<path>` while the plugin is enabled, checks the login
  session when authentication is on, and closes the socket otherwise. SSH
  Toolkit uses this for its terminal. `path` is the suffix after the plugin key;
  request data never selects a module or a command.

### POST bridge

Plugin page paths are also available through a core catch-all POST route. Only
`kind: json` pages accept POST: the declared handler is called with one
dict-of-lists that merges URL query arguments and form fields (form values win
on duplicate names). No manifest change is needed — a handler written for GET
query values works unchanged. This is how the Docker Toolkit editor sends large
file contents without putting them in a URL. Errors return a JSON object with
`ok: false` and a short `message`. HTML handlers stay GET-only; use an AJAX POST
to a JSON page followed by a reload when a form must change page state.

Templates are resolved through `plugins.page_template_path()`, which validates
the path stays inside the plugin folder.

## DDNS Toolkit

**DDNS Toolkit** (`ddns_toolkit`) is a cross-platform dashboard plugin with two
navigable pages in one sidebar dropdown (`/ddns/endpoints` endpoints and `/ddns/settings`)
plus two JSON pages (`/api/ddns` actions, `/api/ddns/status` widget snapshot).
`pages.py` loads its sibling `ddns_core.py` with importlib (the plugin folder is
not on `sys.path` when the core loads `pages.py`), which owns state validation,
IP detection and the four provider adapters. Everything runs through the core's
POST bridge — the HTML pages use one `/api/ddns` action endpoint for endpoint
CRUD, manual sync, settings and environment variables. Endpoint editing has
Domain (full hostname), Address (IP or `${NAME}`, blank = auto-detect), TTL and
a DNS resolver dropdown with an explicit provider for every endpoint (no global
fallback), flagged when that provider's credentials are missing. On `/ddns/settings`,
**Add variable** appends name/value fields in the browser without a request or
reload; the single **Save settings** button posts the sync schedule and all
variable edits (including added rows) together. See
[plugins.md](plugins.md#ddns-toolkit-ddns_toolkit) for the provider details.

## Docker and Reverse Proxy Toolkits

**Docker Toolkit** (`docker_toolkit`, 0.0.19) groups five HTML pages —
`/docker/containers`, `/docker/compose`, `/docker/volumes`, `/docker/networks`
and `/docker/settings` — under `group: "Docker Toolkit"`. Actions and the
Compose file editor post to the `/api/docker/*` JSON bridges (`service`,
`containers`, `compose`, `volumes`, `networks`, `settings`); large file contents
stay in the POST body through the bridge above. See [plugins.md](plugins.md)
for details.

**Reverse Proxy Toolkit** (`reverse_proxy_toolkit`, 0.1.4) groups `/proxy/caddy`,
`/proxy/haproxy` and `/proxy/settings` under `group: "Reverse Proxy Toolkit"`
and uses the `/api/proxy/*` JSON bridges for config, files, deployment,
containers and global settings. It depends on Docker Toolkit and can
**deploy to a remote Docker node** configured in Settings → Nodes: the generated
Compose project (with host-relative bind paths) is sent to that node's worker.
Each proxy page has a **Bind IP** field (default `0.0.0.0`, all host
interfaces; a host IP such as `10.99.0.2` publishes only there).
Docker Toolkit 0.0.21 adds a **Single container on node** form (the default
deployment) and **Deploy Compose to node** / **Down Compose on node** buttons on
each Compose project card.

## Lifecycle

`plugins.plugin_pages()` flattens `pages` from **enabled** plugins only.
Disabling a plugin removes its nav links and makes its paths return 404.
Uploaded archives with `pages` must contain `pages.py` and the referenced
templates; `install_from_zip()` checks this at install time.

Need another endpoint? Add a `kind: json` page entry, implement its handler in
`pages.py`, and document it in [endpoints.md](endpoints.md).
