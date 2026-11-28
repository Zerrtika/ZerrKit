# HTTP endpoints

Routes are served by Sanic (`app.py`); every response carries `Cache-Control:
no-store` and `X-Content-Type-Options: nosniff`. Keys in paths are resolved
through DB-backed registries; request data never becomes a command or filesystem
path. Plugin-contributed paths exist only while the owning plugin is enabled
(see [pages.md](pages.md)).

## Pages

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/` | Homepage widgets for enabled service plugins |
| GET | `/plugins` | Installed plugin cards and actions |
| GET | `/plugins/marketplace?refresh=1` | Plugin catalog with installed versions and Install / Update actions |
| GET | `/plugins/install` | Zip upload form and format guide |
| GET | `/plugins/sample.zip` | Downloadable example plugin archive |
| GET | `/plugins/<key>/configure` | Plugin settings form |
| GET | `/settings` | Expose IP and sidebar settings |
| GET | `/maintenance?refresh=1` | App version/update card and app log cleanup |
| GET | `/applog` | App log viewer (last 200 lines + Load more) |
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
| GET | `/api/gaming-performance/processes?refresh=1` | Running processes as `{pid, name}`; JSON `ok`, `processes` (Win11GamingToolkit plugin) |
| GET | `/api/gaming-performance/sample` | Latest sample, history, settings and `presentmon` flag; JSON `ok`, `monitoring` (Win11GamingToolkit plugin) |
| GET | `/api/gaming-performance/settings?action=toggle\|process\|interval\|install_presentmon\|presence\|leave&...` | Save on/off, PID/name or interval, start PresentMon's fixed winget install, or keep/stop page-scoped monitoring via a heartbeat; JSON `ok`, `message` (Win11GamingToolkit plugin) |
| GET | `/api/gaming-tweaks/apply?action=tweak&key=&value=on\|off` | Apply/restore a tweak; JSON `ok`, `message`, `current`, `state`, `state_kind` (Win11GamingToolkit plugin) |
| GET | `/logs/<key>` | Service log tail (~20 KB) |
| GET | `/logs/<key>/download` | Full service log as plain text |
| GET | `/static/<file>` | Vendored CSS/JS assets and JetBrains Mono `.woff2` fonts only |
| POST | `/service/<key>/start\|stop\|restart` | Service action; redirect to `/` |
| POST | `/logs/<key>/clear` | Empty service log; redirect to `/` |
| POST | `/plugins/install` | Upload and install a `.zip` plugin |
| POST | `/plugins/marketplace/refresh` | Force a catalog refresh; redirect to `/plugins/marketplace` |
| POST | `/plugins/marketplace/install` | Install/update the catalog plugin named by the `key` form field |
| POST | `/plugins/<key>/enable\|disable\|uninstall\|configure` | Plugin actions; redirect to `/plugins` |
| POST | `/maintenance/logs/clear` | Delete old app logs, keep current session |
| POST | `/maintenance/version/check` | Force a version check; redirect to `/maintenance` |
| POST | `/maintenance/update/git` | Fixed `git pull --ff-only` for git checkouts; redirect to `/maintenance` |
| POST | `/ai/keys` | Save AI provider `api_key` (blank keeps the current one) and `base_url`; redirect to `/ai` |
| POST | `/ai/keys/clear` | Remove the saved key but keep the base URL; redirect to `/ai` |
| POST | `/settings/bind-host` | Save bind IP, restart server, redirect to new address |
| POST | `/settings/sidebar` | Save `open=1\|0`; JSON response when `Accept: application/json` |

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
