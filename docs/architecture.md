# Architecture

## Modules

| Module | Responsibility |
| --- | --- |
| `control_panel/app.py` | HTTP routes, HTML assembly, template rendering, hook/page dispatch, server entry point |
| `control_panel/ai.py` | AI Manager: provider definitions, key validation/masking, model fetch, cache and sorting |
| `control_panel/spider.py` | Saved Spider API key/defaults and the fixed-endpoint scrape call used by plugins |
| `control_panel/scheduler.py` | Job-type registry, interval dispatch, local/Redis Streams transport, execution and bounded run logs |
| `control_panel/worker.py` | Dedicated Python job worker: consumes queued job ids without an HTTP server |
| `control_panel/nodes.py` | Docker node registry: display name, key, worker URL, shared secret and signed Compose calls |
| `control_panel/services.py` | DB-backed service specs, port status, start/stop/restart, service logs |
| `control_panel/plugins.py` | Manifest validation, zip install, enable/disable/configure, plugin path resolution, page/hook registries |
| `control_panel/db.py` | SQLite/PostgreSQL/MySQL schema, short-lived connections, portable upserts |
| `control_panel/auth.py` | Login on by default: PBKDF2 hashes, signed session cookies, failed-login throttle |
| `control_panel/cache.py` | Shared TTL cache: in-memory default, optional Redis/Valkey backend plus the scheduler's job stream |
| `control_panel/http_client.py` | Verifying HTTPS helper; adds macOS system CAs for update/marketplace/AI fetches |
| `control_panel/settings.py` | Bind IP and sidebar default state |
| `control_panel/host.py` | Single source of OS detection (`windows`, `linux`, `macos`) |
| `control_panel/logging_setup.py` | loguru sinks: one `logs/` file per session, console only when verbose |
| `control_panel/paths.py` | Persistent data root (DB/logs/plugins) vs bundled resource root (templates/static/version) |
| `control_panel/version.py` | Reads `version.json`, checks the main repository for updates, optional git pull |
| `control_panel/marketplace.py` | Fetches the plugin catalog, downloads and installs/updates marketplace plugins |
| `control_panel/controller.py` | Shared in-process server controller (owns `SanicServer`) |
| `control_panel/tui.py` | Console menu: server/services, update, set IP |
| `control_panel/gui.py` | Tkinter desktop GUI with the same actions as the TUI |
| `launcher.py`, `gui_launcher.py`, `build.bat` | PyInstaller build; exe entry points (TUI/server, GUI) |
| `control_panel/static/live.js` | Single 5-second `/api/live` poller; dispatches backend, navbar and page sections |
| `plugins/<key>/pages.py` | Trusted handler module for a plugin's pages, hooks, `live_data()` and optional `ws_handler()` |

`app.py` contains no process manipulation; `services.py` contains no HTML. Keep
that split.

## Request flow

1. Sanic routes core paths first (`@app.get` / `@app.post` in `app.py`). Handlers
   are `async`, but DB/process/template work is delegated with `asyncio.to_thread`
   so the event loop stays responsive. Core routes always win over plugin paths.
2. `_security_context` creates a per-request CSP nonce; `_cors_preflight`
   answers allowed `OPTIONS` requests. Authentication is on by default;
   `_auth_guard` verifies the signed `zkit_session` cookie before any route
   runs. Pages redirect to `/auth/login`; `/api/*` and JSON requests get `401`.
   `/health`, `/static/*`, `/auth/setup`, `/auth/login` and `/auth/logout` stay
   public; signed worker routes (`/api/node/*`, `/api/nodes/result`)
   authenticate via `X-ZKIT-NODE-KEY` / `X-ZKIT-NODE-TOKEN` headers. A response
   middleware adds the nonce-based CSP plus hardening headers and allowed CORS
   headers.
3. Unknown GET paths fall through to a catch-all route, which checks
   `plugins.plugin_pages()` and dispatches a match to the plugin's `pages.py`.
4. `_render_page()` renders a template into `templates/page.html`, fills the
   shared shell values (including the navbar Log out control), then calls
   `_render_hooks()` on the finished HTML so `{{HOOK:name}}` markers in either
   the page template or the shell are filled.
5. `plugins.plugin_pages()` and `plugins.plugin_hooks()` only return entries
   from **enabled** plugins. `app._nav()` turns pages that declare a `group`
   into one sidebar dropdown, ordered by each page's `order` value; ungrouped
   pages stay flat. Plugin nav items use a
   namespaced active marker (`plugin:<key>:<page>`) so a page named "services"
   cannot also highlight the core Home item.
6. `templates/page.html` loads `static/live.js`, which polls `/api/live` every
   five seconds with only the sections listed in `<body data-live-sections>`.
   The response also carries the backend health flag, so the offline overlay
   needs no separate `/health` request. Only `/`, `/processes` and `/applog`
   request a page section; other pages request `usage` alone for the navbar
   badge. Pages and plugins register handlers with `window.zbcLive.on()`.
7. `templates/page.html` owns the system-wide toast host and `window.zbcToast(message, ok)`.
   Pages and plugins can call it after an AJAX action; the gaming tweaks plugin
   also refreshes its card values from the JSON response without a page reload.
   Its footer carries the copyright notice and external links to GitHub, the
   documentation guide on the public site, and the terms of service; those
   links are fixed HTTPS URLs, not request data.
 8. Browser WebSockets go to `/ws/plugin/<key>/<path>`. The core checks the login
    session (when enabled), resolves the key through the plugin DB registry and
    awaits `ws_handler(request, ws, path)` from that enabled plugin's trusted
    `pages.py`; SSH Toolkit uses it for its persistent terminal.

## Server lifecycle and the executable

`SanicServer` runs the Sanic app in a daemon thread with its own asyncio loop,
so `controller.ServerController` can start/stop/restart it in-process from
either the TUI or the GUI. `app.create_server()`
binds the socket; `server.startup()` finalizes the router once, and later
restarts reuse the finalized app. Stopping schedules `server.close()` on the
server loop, closes idle connections and aborts stragglers (browser keep-alive
sockets would otherwise keep `serve_forever()` waiting), then joins the thread
before closing the loop. Access logs are off; requests are logged to loguru
instead, and Sanic's own info logs are silenced outside `--verbose`.

Server-only launches accept `--workers 1..16` (or `ZKIT_WORKERS`). Values above
one hand the server to Sanic's multiprocess runner; the TUI/GUI stay
single-process so bind-IP restarts remain local, and job start/stop listeners
run only in the primary worker.

## Scheduler transports and the job worker

By default the scheduler dispatches jobs in one in-process thread. Set
`ZKIT_SCHEDULER_TRANSPORT=stream` to publish fixed job ids to the
`zerrkit:jobs` Redis/Valkey stream and consume them from the `zerrkit-workers`
group, or `worker` to publish only. `python control_panel/worker.py` runs a
dedicated consumer with no HTTP server for plugin jobs. The Go worker in the
separate `zerrkit_worker/` repository runs on a remote Docker node: it deploys
Compose projects over signed HTTP (`/api/node/docker`) and optionally consumes
the same stream for scheduled `docker_deploy` jobs. Its projects live on that
host, not on the panel. `docker-compose.worker.example.yml` runs it with
PostgreSQL, Valkey and the panel. A failed broker connection degrades to local
execution instead of breaking the panel, and `job_runs` stays the single source
of truth for results. No new dependency is needed: the stream uses the same
approved redis-py client as the cache.

A published container image lives at `zerrtika/zerrkit` on Docker Hub (`latest`
plus exact `version.json` tags). It is built from the matching committed GitHub
source with OCI metadata labels. The image uses `docker_entrypoint.py` as its
`ENTRYPOINT`: it is CLI-only (no TUI and no GUI), always runs `app.main()`,
defaults to `--host 0.0.0.0` and forwards extra arguments as server flags. TUI
and GUI flags are rejected with a clear error. The container binds `0.0.0.0`
internally and must be published to the host loopback; authentication is on by
default with a first-run setup flow.
The image ships a Docker CLI; mounting `/var/run/docker.sock` lets the Docker
Toolkit manage the host daemon (root-equivalent access, so enable auth first).
See `DOCKER_HUB_README.md` for run/compose examples and volumes. After a version
push, the agent rebuilds and republishes the image (see `AGENTS.md`).

`build.bat` uses PyInstaller (build-only, not in `requirements.txt`) to produce
`dist/Zerrkit.exe` (TUI) and `dist/ZerrkitGUI.exe` (GUI), each with a Desktop
shortcut. `launcher.py` opens the TUI by default, `--server` forwards to
`app.main()` and `--gui` to `gui.main()`; `gui_launcher.py` is the GUI exe entry
point. The GUI exe is built with `--noconsole` so launching it does not open an
extra console window; the TUI exe is a console app. `paths.py` separates two roots: bundled assets (templates, static,
`version.json`) come from `sys._MEIPASS`, while the SQLite DB, logs and plugin
folder live beside the executable. Set `ZBCP_DATA_DIR` to move persisted state
and `ZBCP_PLUGINS_ROOT` to point at the plugin repository when the exe is
installed elsewhere.

## Console TUI and desktop GUI

Both local interfaces use the same `ServerController` and the `services.py`
functions, so they offer the same actions: web server start/stop/restart (plus
open-in-browser in the TUI), service start/stop/restart, check for update,
guarded `git pull --ff-only` when this is a git checkout, and set bind IP (saved
and applied immediately when the server is running). The TUI menu has options
1–9 and 0 (8 Restart app, 9 Restart & start server); the GUI has matching
buttons.

`gui.py` keeps the UI responsive by running server actions, service actions,
version checks and IP restarts in worker threads. Results are passed back
through a `queue.Queue` and applied to widgets by a `root.after()` poll; service
statuses refresh every two seconds. Only the main thread touches tkinter.

## Storage (`runtime/control_panel.db` by default)

With no `ZKIT_DB_TYPE`, PostgreSQL is used when reachable and SQLite is the
fallback; `ZKIT_DB_TYPE=sqlite|postgres|mysql` forces a backend. The other
`ZKIT_DB_*` variables supply the server host, port, database name and
credentials. All backends share the same tables and queries — placeholders,
upserts and `AUTO_INCREMENT`/identity columns are adapted in `db.py`. The
backend is chosen once at startup; switching it does not migrate data.

- `settings`: key/value rows. Known keys: `bind_host`, `sidebar_open`,
  `auth_enabled`, `auth_username`, `auth_password_hash`, `auth_secret`,
  `auth_session_seconds`, `cors_enabled`, `cors_origins`, `cache_enabled`,
  `cache_url`, `cache_ttl`, `plugin_repositories` (JSON list of custom catalogs),
  `node_registry` (named nodes), `scheduler_transport` (`local`, `stream` or
  `worker`), `central_logger_enabled`, `central_logger_host`,
  `central_logger_port`, `central_logger_token`, `central_logger_source`,
  `spider_api_key`, `spider_settings` (JSON scrape defaults) and
  `spider_updated_at`. Legacy `<plugin_key>_seeded` rows are removed by
  `db.init_db()`.
- `ai_keys`: one row per AI provider (`provider`, `api_key`, `base_url`,
  `updated_at`). Keys are plain text in this local DB; `ai.py` masks them for
  display and never puts them in a response or a log line.
- `plugins`: one row per installed plugin. Notable columns: `key`, `name`,
  `rel_dir`, `platforms`, `requirements`, `plugin_type`, `host`, `port`,
  `start_timeout`, `enabled`, `config`, `show_json_config`, `pages`, `hooks`,
  `builtin`, `installed_at`, `version`, `author`, `description`,
  `dependencies`, `home_widget_only`. JSON-in-text columns are decoded by
  `plugins._decode()`.
- `service_state`: persisted launcher PID (`pgid` column, a legacy name) and
  `started_at` per service key.
- `scheduled_jobs`: job definitions (`name`, `job_type`, `interval_seconds`,
  JSON `config`, `enabled`, `next_run_at`, `last_run_at`, `last_result`,
  `last_message`). `job_type` is a registry name, never a command.
- `job_runs`: one row per execution (`started_at`, `finished_at`, `result`,
  `message`, `output`); capped at 100 per job.

`db.init_db()` creates missing columns on older databases and works on all three
backends (column discovery uses `PRAGMA` on SQLite and `information_schema` on
PostgreSQL/MySQL). It runs once per process and database: a process lock plus a
PostgreSQL advisory lock (or MySQL named lock) stop concurrent request threads
from taking the same DDL and cleanup locks. Always add a column there and a
default when extending the schema. See [configuration.md](configuration.md) for
auth, cache and backend details.

## Service control

- Only enabled, compatible `type: service` plugins become services.
- Status is derived from the listening port (`netstat` on Windows, TCP connect
  on POSIX), not from remembered process state.
- Start uses a `subprocess.Popen` argv tuple built from the validated manifest
  launcher with `shell=False`. On Windows it gets a hidden console so it
  survives the panel closing; stop kills the port owner and launcher trees with
  `taskkill /F /T` (SIGTERM to the session on POSIX).
- Short helper commands (`netstat`, `tasklist`, `ipconfig`, `git pull`) use
  `host.hidden_process_kwargs()` so they never flash an empty console window
  when the GUI polls service status or changes the bind IP.
- `plugins.write_runtime_config()` writes `.panel-config.json` next to a
  launcher before start so SimpleReverseProxy reads its `source_*` / `target_*`
  config values. Empty source values mean port 0: status is stopped and Start
  reports "not configured" instead of launching the proxy.

## AI Manager

`/ai` is a core page (not a plugin). `ai.py` knows two providers:
`openrouter` (fixed base URL, public `/models` catalogue with per-token
`prompt`, `completion` and cache prices) and `openai_compatible` (editable
base URL, standard `GET /models` with no pricing). HTTP input selects a
provider only through `ai.get_provider()`; the base URL is validated to
http(s) with no credentials or query string before it is saved. Requests use
`urllib.request` with a fixed timeout and `shell=False` is not involved at all.

Successful model lists are cached for five minutes per provider through the
shared cache (in-memory by default, Redis/Valkey when enabled). The cache
identity includes the base URL and a SHA-256 of the key, so changing either
invalidates it and the key itself is never cached. `?refresh=1` forces a fetch. Prices are converted from
OpenRouter's per-token strings to USD per million tokens; `-1` dynamic-router
sentinels are flagged separately. `ai.sort_models()` keeps unpriced rows last
in both directions. Errors are returned as JSON/HTML alerts, never raised into
the request handler.

## Scheduler

`/scheduler` is a core page (not a plugin). `scheduler.py` runs one daemon thread
while the Sanic server is up, started by `SanicServer._serve()` and stopped by its
`finally` block, so every launch mode (TUI, GUI, server-only) shares the same
lifecycle. Every five seconds it dispatches jobs whose `next_run_at` has passed,
advancing the next run before launching so a slow job cannot run twice at once.
Each run gets its own daemon thread; a set of running job IDs prevents overlap.
Results update `last_run_at` / `last_result` / `last_message` on the job row and
append a `job_runs` record with captured output, then prune to 100 runs.

Job types are resolved through a registry: `service_action` is built in and
starts/stops/restarts a DB-registered service; plugins can export more types by
defining `SCHEDULER_JOBS` in `pages.py` (a dict of `label`, `description`,
`handler` and `default_config`), discovered by `scheduler.available_job_types()`
from enabled plugins. The handler receives the validated JSON config as a plain
dict — HTTP input never becomes a command or a filesystem path. A handler may
return `{"ok", "message", "lines"}`; dict results without `lines` are serialized
as the log output. The DDNS Toolkit exports a `ddns_sync` job this way and
creates its managed job when settings are saved. Database Toolkit exports
`db_backup`, which streams per-schema dumps through the engine's container with
per-engine concurrency limits; its managed job is created when the backup
schedule is saved.

## Updates and plugin marketplace

The local version is the `version` field of `version.json` at the repository
root. `version.check()` fetches the same file from the main repository
(`REPOSITORIES.md`), falling back to the latest GitHub release tag, compares
numeric version parts and caches the result for ten minutes. `/maintenance`
renders the result; a `git` checkout also gets a **Update via git** button that
runs the fixed argv `git pull --ff-only` with `shell=False` and a timeout. Any
update requires a panel restart to load new code. No request data reaches the
subprocess.

`marketplace.catalog()` reads `marketplace.json` from the plugin repository,
then a local `marketplace.json` copied to the app root (a plugin-repository
checkout placed there works offline), and finally lists `.zip` files through the
GitHub contents API. Only HTTPS URLs on
GitHub hosts are followed, downloads are size-capped and the same
`plugins.install_from_zip()` validation applies. `/plugins/marketplace` shows
catalog versions beside installed ones and badges entries whose platforms
exclude this host, disabling their Install/Update button; installing otherwise
stops a running service, replaces the plugin and restores its config and
enabled state when possible.
Both modules use short timeouts and the shared cache; network failures produce
a warning in the UI instead of an exception in the request handler. The
marketplace aggregates the official catalog with user-added custom catalogs
stored as JSON in `settings.plugin_repositories`. Custom catalogs are validated
before saving (HTTPS, no credentials/query/fragment, parseable catalog, at least
one valid entry), archives may only be fetched from the catalog's own host, and
final redirect URLs are rechecked. Each repository has its own ten-minute cache
key so refreshing one does not disturb the others, and a forced refresh
bypasses all of them; duplicate plugin keys are kept and disambiguated by the
repository identifier posted with the install form. See
[updates.md](updates.md) for the catalog format.

## Logging

A new `logs/control_panel_<timestamp>_<PID>.log` is created for each app start.
Service output stays in `runtime/logs/<key>.log`. The app log viewer
(`/applog`) shows the last 200 lines of the current session file, auto-refreshes
through `/api/live`, and loads more lines or downloads via `/api/app-log?lines=N`.

## Resource monitoring

The System Monitor plugin (not core) samples Windows via CIM/PowerShell, Linux
(Debian, Ubuntu, Fedora, Alpine and other distributions) via `/proc`, and macOS
via `ps` plus `sysctl` / `vm_stat`. It caches results for two seconds and exposes
`/resources`, `/processes` and `/api/app-usage`. Its `navbar` hook renders the
CPU/RAM badge. No platform needs extra packages: `sysconf` values fall back to
safe defaults on musl, `MemAvailable` falls back to free+buffers+cache, and
process names are reduced to the executable basename.
