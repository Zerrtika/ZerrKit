# Plugins

A plugin is a folder `plugins/<key>/` in the sibling `zerrkit_plugins/`
repository, with a `plugin.json` manifest. Installing it registers the folder in
SQLite. There are no built-in plugins: `plugins.ensure_seeded()` only initialises
the DB and runs legacy migrations, once per process and database.
`plugins.plugin_directory()` resolves a DB `rel_dir` safely under the plugin
repository root.

## Manifest fields

| Field | Meaning |
| --- | --- |
| `key` | 2–32 lowercase letters/digits/underscores, starting with a letter; unique; folder is `plugins/<key>/` |
| `name`, `description`, `version`, `author` | Display metadata |
| `platforms` | Object keyed by `windows`, `linux`, `macos`; each value `{ "launcher": ..., "requirements": [...] }` |
| `requirements` | Global list of executable names (or `{name, command}` objects) checked on PATH, then in standard binary directories (useful on Alpine/minimal PATH) |
| `type` | `service` (controllable homepage widget) or `widget` (dashboard/non-service plugin) |
| `host`, `port` | Listen address for services; dashboard plugins use `port: 0` |
| `start_timeout` | Seconds to wait for the listening port (1–120) |
| `config` | JSON object of plugin-specific settings |
| `show_json_config` | Default `true`; set `false` to hide the raw JSON textarea on Configure |
| `pages` | Plugin-contributed pages (up to 20); entries may declare `live` sections — see [pages.md](pages.md) |
| `hooks` | Template insertion points — see [hooks.md](hooks.md) |
| `dependencies` | Optional list of plugin keys (max 10) that must be installed first and enabled before this plugin can be enabled |
| `home_widget_only` | For a service plugin, skip the core-generated homepage card; the plugin renders its own card through the `home_widgets` hook instead |

Service plugins need at least one platform with a launcher. Dashboard plugins
may list platforms with an empty `launcher`, but those declared platforms are
authoritative: install and enable are rejected on any host not listed. Only
legacy dashboard rows with no `platforms` at all are host-independent.
Proxy-style services may omit top-level `host` / `port` and keep
`source_host` / `source_port` in `config` instead; empty values mean port 0 and
a service that shows "not configured" until its addresses are saved.

A launcher is either a relative path inside the plugin (`.bat`, `.cmd`, `.sh`,
`.py`, `.exe`, `.bin`) or a plain command line such as `python3 main.py`. The
panel splits it into argv tokens and runs it with `shell=False`; HTTP input
never becomes a command. Path launchers must exist in the archive.

## Install and lifecycle

Upload a `.zip` at `/plugins/install`, or install one from the community
catalog at `/plugins/marketplace`. Validation rejects bad paths, symlinks,
missing `plugin.json`, a host not in the manifest's declared platforms,
duplicate keys/ports and archives over 20 MB (300 entries, 60 MB uncompressed).
The archive is
extracted into `plugins/<key>/` and inserted into the DB. Marketplace updates
stop a running service first, then replace the folder and keep the saved
configuration when the new manifest accepts it. The catalog format is described
in [updates.md](updates.md).

- **Enable**: checks OS compatibility, PATH requirements and declared plugin
  dependencies (a dependency must be installed and enabled first). Install only
  requires the dependency to be present, so either plugin can be installed first.
- **Disable**: stops a running service, then clears `enabled`.
- **Configure**: edits name, description and (for services) listen/forward
  addresses and timeout. Forward settings live in `config.target_host` /
  `config.target_port`.
- **Uninstall**: removes the DB row and state and deletes the plugin folder.
  Reinstall from the marketplace to restore files.

## Featured marketplace plugins

- **SimpleReverseProxy** (`simplereverseproxy`, formerly `localhostrouter`):
  reverse proxy. Launcher is `python main.py` (Windows) / `python3 main.py`
  (POSIX); no run scripts. `config` holds `source_host`, `source_port`,
  `target_host` and `target_port`, all empty by default. They are written to
  `zerrkit_plugins/plugins/simplereverseproxy/.panel-config.json` on each start;
  `main.py` uses the same `source_*` / `target_*` names and accepts CLI
  overrides for manual runs and tests. An unconfigured proxy has port 0 and
  refuses to start until the addresses are saved. Version 0.0.2 sets
  `home_widget_only` and contributes its homepage card through the
  `home_widgets` hook (`pages.py` + `home_widget.html`), reusing the core card's
  data attributes so Start/Stop/Restart, details and the log modal still work.
- **System Monitor** (`system_monitor`): dashboard plugin with `port: 0`, no
  launcher. It provides pages and the navbar hook; disabling it removes them.
  Its `/processes` page declares `live: "processes"` and its `live_data()`
  handler supplies both the process list and navbar usage to `/api/live`.
  It samples Windows via CIM, Linux (Debian, Ubuntu, Fedora, Alpine and others)
  via `/proc`, and macOS via `ps` / `sysctl` / `vm_stat`, so host CPU, memory,
  uptime and the OS/distro label are available on every supported platform.

## Optional plugins

One Windows-only dashboard plugin is published in `zerrkit_plugins/` and installs
from the marketplace or at `/plugins/install`.

| Plugin | Key | Source | Archive | Pages |
| --- | --- | --- | --- | --- |
| Win11GamingToolkit | `win11gamingtoolkit` | `zerrkit_plugins/plugins/win11gamingtoolkit/` | `zerrkit_plugins/archives/Win11GamingToolkit.zip` | `/win11-gaming`, `/win11-gaming/settings`, `/win11-gaming/libraries`, `/win11-gaming/services`, `/win11-gaming/telemetry`, `/win11-gaming-dns`, `/win11-gaming-performance`, `/api/gaming-tweaks/apply`, `/api/gaming-performance/{processes,sample,settings}` |

Earlier installs of Win11GamingTweaker, Win11DNSChecker and
Win11GamingPerformaneMeter are merged into this one plugin automatically: the
old rows and folders are removed, saved DNS/monitor state is preserved, and the
new row inherits the enabled flag.

It is `type: widget`, `port: 0`, with no launcher, a Windows-only platform
declaration and a `powershell` PATH requirement. Widget plugins are treated as
host-independent by the core installer, so handlers check `host.IS_WINDOWS`,
show a "Windows-only" notice and reject actions elsewhere. System-wide changes
(HKLM keys, `sc`, `powercfg`, `netsh`, `winget`) and GPU/thermal counters need
the panel to run as Administrator; the pages display that state.

`pages.py` loads three isolated modules (`pages_tweaks.py`, `pages_dns.py`,
`pages_performance.py`) and re-exports their handlers. The performance module
adds `collect.ps1`; the user's PID, interval and on/off state live in
`runtime/plugin_data/win11gamingtoolkit/monitor.json`, and the DNS module keeps
custom resolvers in `dns_settings.json` in the same folder (older in-folder
files are migrated on first load, so marketplace updates preserve them).
Readings live in memory (last 60 samples) and reset when a setting changes; the
page draws its own inline SVG graphs, so it needs no JavaScript dependency.

All seven navigable pages declare `group: "Win11GamingToolkit"`, so the core
renders one sidebar dropdown (see [pages.md](pages.md)). Page details are in
[pages.md](pages.md) and [endpoints.md](endpoints.md). Content uses compact
cards (one settings card per row); missing libraries can be installed through a
fixed winget command with a copyable terminal-command alternative. The archive
keeps `plugin.json` at its root plus `pages.py`, its modules, templates and
`collect.ps1`.

## Docker plugins

Two cross-platform dashboard plugins manage Docker from the host. Both require
the `docker` executable on PATH, open no port and launch no service of their own.
Their helper commands pass `CREATE_NO_WINDOW` on Windows, so the windowless GUI
never flashes a console during the five-second polls (System Monitor's PowerShell
sampling is hidden for the same reason).

### Docker Toolkit (`docker_toolkit`, 0.0.18)

Pages: `/docker/containers`, `/docker/compose`, `/docker/volumes`,
`/docker/networks`, `/docker/settings`, plus `/api/docker/*` handlers. Every
list is a responsive card grid with one card per row; no HTML tables remain.

- **Containers**: start, stop, restart, remove and on-demand logs. Containers
  owned by the proxy plugin — identified by the `zerrkit.managed_by` label, the
  `zbc-proxy-*` name or the Compose project label `caddy`/`haproxy` — are listed
  read-only with a badge beside the status badge and a bottom-right **Manage
  proxy** link to `/proxy/caddy` or `/proxy/haproxy`. The JSON actions reject
  them, and they are excluded from homepage counts.
- **Compose CRUD**: projects are discovered under the configured Compose root;
  proxy-owned projects are skipped via the `zerrkit.managed_by` marker. The
  editor has a file tree for `compose.yaml`, `.env` and extra files, and a
  synchronised syntax-highlight layer with a linter and autocomplete. YAML is
  checked for a `services:` block, obsolete `version:`, two-space indentation,
  tabs, duplicate keys and unbalanced quotes; `.env` files are checked for
  `KEY=value` form and duplicates. Compose keys autocomplete while typing or on
  Ctrl+Space (Tab/click to accept). Saves use the POST bridge, so other form
  values are never lost.
- **Volumes and networks**: create, remove and prune. Volume creation has a
  driver selector (local/tmpfs/nfs/cifs/vfs) and an **Advanced options**
  collapse with labels, driver `key=value` options and an optional absolute
  host path (local driver only), sent as repeated `--label` / `--opt` flags.
  Bound paths are remembered in `settings.json` and shown on the card.
- **Daemon check**: `docker info` (cached three seconds) drives a warning banner
  and **Start Docker** button on every page when the service is offline. The
  button uses a fixed per-OS command: Docker Desktop's known executable on
  Windows; OpenRC `rc-service docker start` on Alpine, then non-interactive
  `sudo systemctl/service start docker` on Debian/Ubuntu/Fedora; and
  `open -a Docker` / `open -a OrbStack` (or `colima start`) on macOS. Compose
  operations use `docker compose` when the plugin is installed and fall back to
  the standalone `docker-compose` binary on Alpine and older installs.
- **Persistence**: settings, volumes and Compose projects live in
  `zerrkit_plugins/runtime/plugin_data/docker_toolkit/` (override with
  `ZBCP_DATA_DIR` in frozen builds), outside the plugin folder, so marketplace
  updates keep them; older in-folder files are migrated on first load.
- A `home_widgets` hook adds a homepage card with daemon state and container
  counts, refreshed every five seconds.

### Reverse Proxy Toolkit (`reverse_proxy_toolkit`, 0.0.14)

Pages: `/proxy/caddy`, `/proxy/haproxy`, `/proxy/settings`, plus
`/api/proxy/{config,files,deploy,container,settings}`. Nginx and Traefik are not
implemented. The manifest declares `dependencies: ["docker_toolkit"]`, so that
plugin must be installed and enabled first.

- Both proxy pages have a port selector, an env editor, an additional-file
  browser (`extra/` mounted read-only into the container) and a native config
  editor (`Caddyfile` / `haproxy.cfg`) with highlighting, advisory lint and
  autocomplete. The HAProxy keyword list covers `resolvers` sections.
- Caddy plugins are Go module paths (optionally `@version`) turned into
  `xcaddy build --with` lines in a generated Dockerfile; without plugins the
  stock `caddy:2` image is used.
- Saving regenerates the Compose project in the persistent
  `zerrkit_plugins/runtime/plugin_data/reverse_proxy_toolkit/projects/` folder;
  Deploy runs `docker compose up -d`, and status polls every five seconds. All
  Compose calls go through a cached command probe that uses the standalone
  `docker-compose` binary when the Compose plugin is absent (common on Alpine).
- Containers left running by an update are detected by labels/name regardless
  of `docker compose ps`, listed as **From previous install** with Stop /
  Remove / Redeploy actions. Stopped containers in the current project are not
  flagged (`ps -aq`). Legacy config/project files found in the plugin folder are
  listed with size and modification time and can be copied into the persistent
  root with a warning that they may be incompatible. Each proxy page shows only
  its own files; Global settings shows all.
- Save actions are AJAX-only, so edits in other fields survive. Generated
  Compose files carry a `zerrkit.managed_by` marker that hides them from Docker
  Toolkit. A `home_widgets` card shows deployed/running counts and offers
  **Deploy all enabled**.

## DDNS Toolkit (`ddns_toolkit`, 0.0.6)

A cross-platform dashboard plugin (`type: widget`, `port: 0`, no launcher,
empty platform launchers) that manages dynamic-DNS endpoints. It declares the
`home_widgets` hook and four pages (`/ddns/endpoints`, `/ddns/settings`, `/api/ddns`,
`/api/ddns/status`). `pages.py` loads its sibling `ddns_core.py` through importlib.

- **Endpoints**: each has **Domain**, **Address**, **TTL** and a **DNS resolver**
  selector. Domain is a full hostname (`home.example.com`, or `example.com` for
  the apex); the core splits off the record and infers A/AAAA from Address.
  Address is an IPv4/IPv6 literal, a `${NAME}` variable, or blank to detect this
  host's public IP. TTL is a number (60–86400 seconds) or a `${NAME}` reference.
  The resolver dropdown lists the four providers, each marked *configured* or
  *not configured* from the variables currently on the Settings page; choosing
  an unconfigured resolver shows a warning, and the endpoint card flags it too.
  TTL is sent to Spaceship and Cloudflare; DuckDNS and No-IP do not expose a TTL
  in their APIs.
- **Provider and secrets**: every endpoint has an explicit resolver
  (`spaceship`, `cloudflare`, `duckdns` or `noip`); there is no global provider
  setting or inference. Existing endpoints without a choice get the first
  configured provider (or Spaceship) when settings are loaded. The Settings
  page has a card per provider with fields
  for `SPACESHIP_API_KEY` / `SPACESHIP_API_SECRET`, `CLOUDFLARE_TOKEN` plus
  `CLOUDFLARE_ZONE_ID`, `DUCKDNS_TOKEN`, or `NOIP_USERNAME` / `NOIP_PASSWORD`,
  and a **Test** button for each. Tests use read-only API calls where the
  provider offers one (Spaceship and Cloudflare); DuckDNS and No-IP only confirm
  the variables are present. Legacy `LIBDNS_*` names are accepted as aliases.
  Older endpoints with per-endpoint credentials, record and zone ID are migrated
  into the env map on load, so no settings are lost.
- **Providers** use fixed HTTPS URLs and stdlib `urllib`: Spaceship
  `PUT /v1/dns/records/{domain}` with `X-API-Key`/`X-API-Secret` upserts A/AAAA
  records; Cloudflare `/zones/{zone_id}/dns_records` with a bearer token;
  DuckDNS `www.duckdns.org/update`; No-IP `dynupdate.no-ip.com/nic/update` with
  basic auth. Before writing, Spaceship/Cloudflare list records to skip an
  unchanged update. Public IP comes from ipify, or from the `DDNS_IPV4` /
  `DDNS_IPV6` environment variables.
- **Sync**: the interval selector offers 1/3/5/10/15/30 minutes and 1/3/6/12/24
  hours. The single **Save settings** button stores the schedule and every
  environment-variable edit together, then creates/updates a managed
  `ddns_sync` scheduler job (see [architecture.md](architecture.md#scheduler)).
  **Add variable** only appends client-side fields; nothing is saved until that
  button is pressed. **Sync all now** runs the job immediately. Results are
  persisted and shown on the homepage card (enabled endpoint count and last
  sync/result) and in the job's run log.
- **Persistence**: settings, endpoints and environment variables live in
  `zerrkit_plugins/runtime/plugin_data/ddns_toolkit/settings.json`
  (`ZBCP_DATA_DIR` override), outside the plugin folder so marketplace updates
  preserve them; older in-folder files are migrated on load.

## Adding a plugin

Start from the sample at `/plugins/sample.zip`, edit `plugin.json`, keep all
launcher files inside the archive, and upload it. If it declares `pages` or
`hooks`, include `pages.py` and every referenced template.
