# HTTP endpoints

Routes are served by Sanic (`app.py`); dynamic responses carry `Cache-Control:
no-store` and `X-Content-Type-Options: nosniff`, while `/static/*` is cached
publicly for ten minutes. Keys in paths are resolved
through DB-backed registries; request data never becomes a command or filesystem
path. Plugin-contributed paths exist only while the owning plugin is enabled
(see [pages.md](pages.md)). A final catch-all POST route dispatches form bodies
to enabled plugin JSON pages; every other POST route above wins over it.
Authentication is on by default; `_auth_guard` runs before every route:
pages redirect to `/auth/login?next=…`, while `/api/*` and JSON requests return
`401`. `/health`, `/static/*`, `/auth/setup`, `/auth/login` and `/auth/logout`
stay public; signed worker routes (`/api/node/*`, `/api/nodes/result`)
authenticate via `X-ZKIT-NODE-KEY` / `X-ZKIT-NODE-TOKEN` headers instead.

An unknown path returns a themed HTML 404 page (`templates/not_found.html`
inside the normal page shell) when the client accepts `text/html`; API and
non-browser requests keep the short plain-text `404 Not found` response. This
also covers plugin pages whose plugin has been disabled or uninstalled.

## Pages

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/` | Homepage widgets for enabled service plugins |
| GET | `/plugins` | Installed plugin cards and actions |
| GET | `/plugins/marketplace?refresh=1` | Official plus custom repository catalogs with per-entry origin badges, installed versions and Install / Update actions (incompatible entries are badged with a disabled button) |
| GET | `/plugins/install` | Zip upload form and format guide |
| GET | `/plugins/sample.zip` | Downloadable example plugin archive |
| GET | `/plugins/<key>/configure` | Plugin settings form |
| GET | `/auth/setup?next=/path` | First-run administrator setup (only while no password exists) |
| GET | `/auth/login?next=/path` | Sign-in form (authentication is enabled by default) |
| GET | `/settings` | Bind address, authentication, CORS, central logger, Spider scraping, cache, storage, named nodes (Nodes card) and sidebar settings |
| GET | `/maintenance?refresh=1` | App version/update card only (linked as "Update" in the Maintenance menu) |
| GET | `/applog` | App log viewer (last 200 lines + Load more) plus log housekeeping (current/old logs, clear old logs) |
| GET | `/scheduler` | Scheduler: job CRUD and task list (last run + result per job) |
| GET | `/scheduler/new` | New scheduled job form |
| GET | `/scheduler/<id>/edit` | Edit scheduled job form |
| GET | `/ddns/endpoints` | DDNS endpoint list and CRUD (DDNS Toolkit plugin, when enabled) |
| GET | `/ddns/settings` | DDNS sync interval and environment variables (DDNS Toolkit plugin, when enabled) |
| GET | `/network/ports` | Active TCP/UDP socket list with addresses, states and owners (Networking Toolkit plugin) |
| GET | `/network/map` | The same inventory as colour-coded boxes (Networking Toolkit plugin) |
| GET | `/database/engines` | Deploy/control engine containers and their settings (Database Toolkit plugin) |
| GET | `/database/schemas` | Schema/user CRUD per engine (Database Toolkit plugin) |
| GET | `/database/sql` | Linted SQL executor and saved queries (Database Toolkit plugin) |
| GET | `/database/backups` | Backup points, manual runs, restore and schedule (Database Toolkit plugin) |
| GET | `/firewall/engines` | Engine availability, management switches and install actions (Firewall Toolkit plugin, Linux only) |
| GET | `/firewall/iptables\|ufw\|nftables` | Zones/chains, rules, add form and disabled-rule list per engine (Firewall Toolkit plugin, Linux only) |
| GET | `/credentials/vault` | Credential list, add/edit forms and password/key generators (Credentials Toolkit plugin, when enabled) |
| GET | `/bookmarks/list?q=&tag=&sort=&dir=` | Bookmark cards, tag filters, search and the create/edit form (Bookmarks plugin, when enabled) |
| GET | `/bookmarks/settings?provider=` | AI provider/model, Spider toggle, model cost hints and search-index tools (Bookmarks plugin, when enabled) |
| GET | `/wiki/pages?q=&id=&mode=` | Page list, search, rendered Markdown viewer and Markdown/AI editor (Wiki plugin, when enabled) |
| GET | `/wiki/settings?provider=` | AI model/prompt, local or S3 storage and search-index tools (Wiki plugin, when enabled) |
| GET | `/ssh/connections` | Saved SSH connections and the add/edit form (SSH Toolkit plugin, when enabled) |
| GET | `/ssh/settings` | Default remote shell and terminal theme settings (SSH Toolkit plugin, when enabled) |
| GET | `/ssh/terminal?connection=<name>` | Browser terminal; reuses the session id in local storage (SSH Toolkit plugin, when enabled) |
| GET | `/ai?provider=&sort=&dir=&refresh=1` | AI Manager: saved keys and sortable model catalogue |
| GET | `/resources` | System/app/per-plugin usage (System Monitor plugin) |
| GET | `/processes?sort=cpu&dir=desc` | Sortable process list (System Monitor plugin) |
| GET | `/win11-gaming` | Host overview (Win11GamingToolkit plugin) |
| GET | `/win11-gaming/settings` | Tweak values, recommendations and risks (Win11GamingToolkit plugin) |
| GET | `/win11-gaming/libraries` | Runtime checks and winget install/copy (Win11GamingToolkit plugin) |
| GET | `/win11-gaming/services` | Service states and actions (Win11GamingToolkit plugin) |
| GET | `/win11-gaming/telemetry` | Telemetry services and registry tweaks (Win11GamingToolkit plugin) |
| GET | `/win11-gaming-dns` | DNS latency checker, custom servers, apply/restore (Win11GamingToolkit plugin) |
| GET | `/win11-gaming-performance` | Performance meter: toggle, process/interval controls, bottleneck, eight graphs (Win11GamingToolkit plugin) |
| GET | `/docker/containers` | Container list with start/stop/restart/remove/logs (Docker Toolkit plugin) |
| GET | `/docker/compose` | Compose projects plus a file tree/editor for Compose, `.env` and extra files (Docker Toolkit plugin) |
| GET | `/docker/volumes` | Volume list, create/remove/prune (Docker Toolkit plugin) |
| GET | `/docker/networks` | Network list, create/remove/prune (Docker Toolkit plugin) |
| GET | `/docker/settings` | Compose projects path, volumes path and timeout (Docker Toolkit plugin) |
| GET | `/proxy/caddy\|haproxy` | Port selector, env editor, linted/highlighted config editor, additional files and deployment controls (Reverse Proxy Toolkit plugin) |
| GET | `/proxy/settings` | Global proxy network, data path, ACME email and bulk deploy (Reverse Proxy Toolkit plugin) |

Sort fields: `pid`, `name`, `cpu`, `memory`, `started`; direction `asc` or
`desc`. `?refresh=1` forces a new resource sample instead of the 2-second cache.

### AI Manager sorting

`/ai` and `/api/ai/models` accept `provider` (`openrouter` by default, or
`openai_compatible`), `sort` (`name`, `input`, `output`, `cache`) and `dir`
(`asc` or `desc`). Prices are USD per million tokens; models with no published
price always sort last, regardless of direction. OpenRouter uses `-1` as a
dynamic-router sentinel and displays it as **Dynamic** rather than treating it
as free. `?refresh=1` bypasses the five-minute model cache. Keys are read from
the local DB on the server; they are masked in HTML and absent from JSON.

## JSON and text

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/status` | Services, plugins, detected `host_os`, timestamp |
| GET | `/api/live?sections=status,usage,processes,log` | Shared live payload: `ok`, `time`, `nav_alerts` (plugin navbar badges) plus only the requested sections |
| GET | `/health` | `{"ok": true}` |
| GET | `/api/version?refresh=1` | `ok`, `current`, `latest`, `update_available`, `notes`, `error`, `source`, `checked_at`, `release_url`, `download_url`, `is_git_checkout` |
| GET | `/api/log/<key>?lines=N` | Service log tail, `N` capped at 5000 (default 50) |
| GET | `/api/app-log?lines=N` | Current app-log tail (default 200; `download=1` returns plain text) |
| GET | `/api/ai/models?provider=&sort=&dir=&refresh=1` | AI model catalogue; JSON with `ok`, `error`, `models`, `sort`, `dir` (never includes API keys) |
| GET | `/api/app-usage` | Control panel PID, CPU%, RAM bytes (System Monitor plugin) |
| GET | `/api/scheduler/runs/<id>?lines=N` | Job run log: `ok`, `runs` with `started_at`, `finished_at`, `result`, `message`, `output` (`N` capped at 200, default 50) |
| GET | `/api/ddns/status` | DDNS widget snapshot: `total`, `enabled`, `last_sync`, `last_result`, `last_message`, `sync_interval` (DDNS Toolkit plugin) |
| GET | `/api/network/ports` | Port inventory: `ok`, `os`, `generated`, `ports` (`proto`, `address`, `port`, `state`, `pid`, `process`, `container`, `blocked`, `kind`), `total`, `counts`; `?action=refresh` bypasses the cache (Networking Toolkit plugin) |
| GET | `/api/database/status` | Database widget snapshot: `daemon`, `engines` (state, schema count, size), `total_schemas`, `total_size`, `backup_count`, `backup_size` (Database Toolkit plugin) |
| GET | `/api/firewall/status` | Firewall widget snapshot: `distro`, `engines` (`enabled`, `available`, `version`, `rule_count`, `zone_count`, `disabled`), `total_rules` (Firewall Toolkit plugin, Linux only) |
| GET | `/api/ssh/credentials` | Credential names/usernames offered as SSH auth sources: `available`, `credentials` (SSH Toolkit plugin) |
| GET | `/api/ssh/settings` | Terminal settings, theme names and font choices (SSH Toolkit plugin) |
| GET/POST | `/api/bookmarks` | Bookmarks actions: `list`, `get`, `save`, `delete`, `fetch_metadata`, `fetch_ai`, `compile_index`, `save_settings`, `status`; JSON `ok`, optional `bookmarks`/`bookmark`/`data`/index stats (Bookmarks plugin) |
| GET/POST | `/api/wiki` | Wiki actions: `list`, `get`, `save`, `delete`, `preview`, `enhance`, `save_settings`, `test_storage`, `migrate_storage`, `compile_index`, `status`; JSON `ok`, optional `pages`/`page`/`html`/index stats (Wiki plugin) |
| GET | `/api/gaming-performance/processes?refresh=1` | Running processes as `{pid, name}`; JSON `ok`, `processes` (Win11GamingToolkit plugin) |
| GET | `/api/gaming-performance/sample` | Latest sample, history, settings and `presentmon` flag; JSON `ok`, `monitoring` (Win11GamingToolkit plugin) |
| GET | `/api/gaming-performance/settings?action=toggle\|process\|interval\|install_presentmon\|presence\|leave&...` | Save on/off, PID/name or interval, start PresentMon's fixed winget install, or keep/stop page-scoped monitoring via a heartbeat; JSON `ok`, `message` (Win11GamingToolkit plugin) |
| GET | `/api/gaming-tweaks/apply?action=tweak&key=&value=on\|off` | Apply/restore a tweak; JSON `ok`, `message`, `current`, `state`, `state_kind` (Win11GamingToolkit plugin) |
| GET | `/api/docker/service?action=status` | Docker CLI/daemon status: `state` (`running`, `stopped`, `cli_missing`), `version`, `running`/`total` containers (Docker Toolkit plugin) |
| POST | `/api/docker/service` | `action=start` runs a fixed per-OS Docker startup command (Docker Desktop path, `systemctl`/`service` via non-interactive sudo, or `open -a Docker`) and waits for the daemon; JSON `ok`, `message`, `state` |
| GET | `/api/docker/containers?action=logs&target=` | Container logs (`text`); start/stop/restart/remove use POST |
| GET | `/api/docker/compose?action=files&project=&file=` | Compose project file tree/selection and file `content` |
| POST | `/api/docker/containers\|volumes\|networks` | `action=start\|stop\|restart\|remove\|logs\|prune\|create` on a validated target; JSON `ok`, `message`, optional `text` (Docker Toolkit plugin) |
| POST | `/api/docker/compose` | `action=up\|down\|restart\|stop\|logs\|new\|save\|new_file\|delete_file\|delete_project`; form fields `project`, `file`, `content`, `name`; JSON `ok`, `message` |
| POST | `/api/docker/settings` | `action=save` with `compose_root`, `volumes_root`, `timeout`; JSON `ok`, `message`, `settings` |
| GET | `/api/proxy/deploy?action=logs\|status&proxy=` | Proxy log/status text (Reverse Proxy Toolkit plugin) |
| GET | `/api/proxy/deploy?action=summary` | Page-wide proxy status: `enabled`, `deployed`, `running` key lists and display `names` (no `proxy` parameter needed) |
| GET | `/api/proxy/files?action=list&proxy=` | Additional project files (JSON `files` map) |
| POST | `/api/proxy/config` | `action=save\|reset` with `proxy`, `image`, `plugin` (Caddy xcaddy modules, repeatable), `env_key`, `env_value` (repeatable), `config`, `port_host`/`port_container`/`port_protocol` (repeatable), `enabled`, `generate` (load starter config); JSON `ok`, `message` |
| POST | `/api/proxy/files` | `action=save\|new\|delete` with `proxy`, `file`, `content`; edits additional files under the project's `extra/` folder |
| POST | `/api/proxy/deploy` | `action=up\|down\|restart\|logs\|status` with a fixed proxy key; JSON `ok`, `message`, optional `text` |
| GET | `/api/proxy/container?action=list&proxy=` | Proxy containers found by labels/name, including leftovers from updates |
| POST | `/api/proxy/container` | `action=stop\|remove\|redeploy` with `proxy` and a validated `target` container ID; redeploy removes stale containers then deploys the current Compose project |
| POST | `/api/proxy/settings` | `action=save\|create_network\|deploy_all\|stop_all\|import_legacy`; `import_legacy` copies previous-version state/config/project files into the persistent data root; JSON `ok`, `message` |
| GET | `/logs/<key>` | Service log tail (~20 KB) |
| GET | `/logs/<key>/download` | Full service log as plain text |
| GET | `/static/<file>` | Vendored CSS/JS assets and JetBrains Mono `.woff2` fonts only |
| POST | `/service/<key>/start\|stop\|restart` | Service action; redirect to `/` |
| POST | `/logs/<key>/clear` | Empty service log; redirect to `/` |
| POST | `/plugins/install` | Upload and install a `.zip` plugin |
| POST | `/plugins/marketplace/refresh` | Force a catalog refresh; redirect to `/plugins/marketplace` |
| POST | `/plugins/marketplace/install` | Install/update the catalog plugin named by `key`; optional `repository` selects the custom entry when a key exists in several catalogs |
| POST | `/plugins/marketplace/repositories/add` | Add a custom HTTPS catalog: `name`, `url`; the URL is fetched and validated before saving; redirect to `/plugins/marketplace` |
| POST | `/plugins/marketplace/repositories/remove` | Remove a custom catalog by `id` and clear its cache; redirect to `/plugins/marketplace` |
| POST | `/plugins/<key>/enable\|disable\|uninstall\|configure` | Plugin actions; redirect to `/plugins` |
| POST | `/maintenance/logs/clear` | Delete old app logs, keep current session |
| POST | `/maintenance/version/check` | Force a version check; redirect to `/maintenance` |
| POST | `/maintenance/update/git` | Fixed `git pull --ff-only` for git checkouts; redirect to `/maintenance` |
| POST | `/ai/keys` | Save AI provider `api_key` (blank keeps the current one) and `base_url`; redirect to `/ai` |
| POST | `/ai/keys/clear` | Remove the saved key but keep the base URL; redirect to `/ai` |
| POST | `/auth/setup` | `username`, `password`, optional local `next`; creates the first administrator, then redirects to sign-in |
| POST | `/auth/login` | `username`, `password`, optional local `next`; sets the signed session cookie on success |
| POST | `/auth/logout` | Delete the session cookie; redirect to `/auth/login` |
| POST | `/settings/auth` | Save `enabled`, `username`, optional new `password` and session duration (`session` seconds); redirect to `/settings` |
| POST | `/settings/auth/disable` | Keep credentials but stop enforcing login; redirect to `/settings` |
| POST | `/settings/cache` | Save `enabled`, Redis/Valkey `url` and `ttl`, then reconnect; redirect to `/settings` |
| POST | `/settings/cors` | Save `enabled` and a comma-separated `origins` allowlist; redirect to `/settings` |
| POST | `/settings/central-logger` | Save `enabled`, `host` (IP/domain), `port`, `source` and `token` (blank keeps the saved one), then reconfigure the loguru sink; redirect to `/settings` |
| POST | `/settings/central-logger/test` | Send one test entry to the submitted host/port/token without saving; redirect to `/settings` with the result |
| POST | `/settings/spider` | Save the Spider `api_key` (blank keeps the saved one), `return_format`, `timeout`, `max_chars`, `readability` and `cache`; redirect to `/settings` |
| POST | `/settings/spider/test` | Scrape `https://example.com` with the saved key and report the result; redirect to `/settings` |
| POST | `/settings/spider/clear` | Remove the saved Spider key and keep the scrape defaults; redirect to `/settings` |
| POST | `/settings/bind-host` | Save bind IP, restart server, redirect to new address |
| POST | `/settings/sidebar` | Save `open=1\|0`; JSON response when `Accept: application/json` |
| GET | `/api/nodes` | Registered Docker nodes with display names and worker URLs (secrets omitted) |
| POST | `/api/nodes` | `action=save\|delete\|ping\|command` with node `key`, `name`, `url`, `token`, `enabled`; `save` also accepts `ssh_connection` and `deploy=1` |
| POST | `/api/node/ping` | Signed health check a Docker worker can use to verify the panel link |
| POST | `/api/nodes/result` | Go worker result (`run_id`, `ok`, `message`, `output`) with node headers |

| POST | `/scheduler` | Create job: `name`, `job_type`, `interval`, `config` (JSON), `enabled`; redirect to `/scheduler` |
| POST | `/scheduler/<id>/edit` | Save a job with the same fields |
| POST | `/scheduler/<id>/delete` | Delete a job and its run log |
| POST | `/scheduler/<id>/toggle` | Toggle `enabled` |
| POST | `/scheduler/<id>/run` | Queue a manual run; result appears in the run log |
| POST | `/api/ddns` | DDNS actions: `sync`, `test_endpoint`, `save_endpoint`, `delete_endpoint`, `toggle_endpoint`, `save_settings`, `add_env` (DDNS Toolkit plugin, JSON response) |
| POST | `/api/network/ports` | `action=refresh` returns a freshly collected port inventory (Networking Toolkit plugin) |
| POST | `/api/database` | Database actions: `run_lint`, `execute_sql`, `save_engine`, `engine_action` (`deploy`/`start`/`stop`/`restart`/`remove`/`logs`), `create_schema`, `update_schema`, `delete_schema`, `save_query`, `delete_query`, `run_backup`, `run_scheduled`, `restore_backup`, `delete_backup`, `save_backup_settings`; JSON `ok`, `message`, optional `issues`/`output`/`lines` (Database Toolkit plugin) |
| POST | `/api/firewall` | `action=toggle_engine\|install_engine\|add_rule\|change_rule\|restore_rule\|remove_disabled` with `engine` and validated rule fields; `change_rule` uses `op=disable\|remove`; JSON `ok`, `message` (Firewall Toolkit plugin, Linux only) |
| POST | `/api/credentials` | `action=list\|get\|save\|delete\|generate_password\|generate_key`; list responses omit secrets, `get` returns the full credential (Credentials Toolkit plugin) |
| POST | `/api/ssh` | `action=list\|get\|save\|delete\|kill`; `kill` ends the panel-owned SSH process for a `sid` (SSH Toolkit plugin) |
| POST | `/api/ssh/settings` | `action=save\|reset\|get` for the terminal theme (SSH Toolkit plugin) |
| WS | `/ws/plugin/<key>/<path>` | Generic trusted-plugin WebSocket bridge; login required when auth is on, 404-like close for disabled/unknown keys. SSH Toolkit uses `/ws/plugin/ssh_toolkit/terminal?sid=&connection=` |

`action=command` returns a ready-to-run `docker run` command for installing the
worker on that host manually. `save` with `deploy=1` and an `ssh_connection`
name (from SSH Toolkit) installs it over SSH instead; both responses include
that command. The panel itself calls a node's worker at `POST /api/node/docker`
with signed headers; that endpoint is served by `zerrkit_worker`, not by the
panel. The default body deploys one container: `action`, `name`, and for
`deploy` an `image`, with optional `ports`, `env_vars`, `volumes`, `network` and
`restart`. With `"mode": "compose"` the body is `action`, `project`, optional
`compose`, `env`, `files` and `lines`.

### Shared live poll

`/api/live` is the single request behind every auto-updating widget. It always
returns `ok` (used by the backend badge instead of a separate `/health` call)
and `time`. The `sections` query value picks what else to include:

| Section | Response key | Content |
| --- | --- | --- |
| `status` | `status` | `services`, `running`, `total` (homepage widgets) |
| `usage` | `app_usage` | Control panel PID/CPU/RAM from a live-data plugin (navbar badge) |
| `processes` | `processes` | `html`, `sort`, `dir` for the System Monitor process list |
| `log` | `app_log` | App-log tail and counters; `lines=N` caps the tail (default 200, max 10000) |

Plugin sections are provided by enabled plugins whose `pages` entries declare
`live`; their `live_data(sections, query)` handler merges values into the
payload. `sort`/`dir` are forwarded for the process section. The frontend client
is `control_panel/static/live.js`; pages register handlers with
`window.zbcLive.on(name, fn)` and set extra query values in
`window.zbcLive.params`.

## Flash messages

User-facing POSTs redirect with `?msg=ok::...` or `?msg=err::...`; the shell
turns that into a daisyUI alert. AJAX callers (navbar sidebar toggle) send
`Accept: application/json` and receive a JSON object instead of a redirect.
