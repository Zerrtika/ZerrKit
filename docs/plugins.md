# Plugins

A plugin is a folder `plugins/<key>/` under the app root — beside
`control_panel/` in a source checkout, beside the executable in a packaged
build and `/app/plugins` in the container — with a `plugin.json` manifest.
The folder is created on start when it is missing; `ZBCP_PLUGINS_ROOT`
overrides its parent for custom layouts, and a Docker volume or bind mount can
replace it. Installing a plugin registers the folder in SQLite. There are no
built-in plugins: `plugins.ensure_seeded()` only initialises the DB and runs
legacy migrations, once per process and database.
`plugins.plugin_directory()` resolves a DB `rel_dir` safely under that plugin
root.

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
  refuses to start until the addresses are saved. Version 0.0.3 sets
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
- **Credentials Toolkit** (`credentials_toolkit`): cross-platform dashboard
  plugin that saves a credential name, username, optional password and optional
  SSH-style key (RSA, Ed25519 or ECDSA). It can generate strong passwords and
  key pairs with `ssh-keygen`. See its section below.
- **Bookmarks** (`bookmarks`): cross-platform dashboard plugin that saves links
  with title, description, tags and an icon, fetches metadata (optionally with
  AI and Spider), and searches a compiled index. See its section below.
- **Wiki** (`wiki`): cross-platform dashboard plugin with a Markdown editor,
  live preview, AI-assisted editing with per-run prompts, local or S3-compatible
  page storage and a compiled search index. See its section below.
- **SSH Toolkit** (`ssh_toolkit`): cross-platform dashboard plugin with a
  browser terminal backed by Sanic WebSockets, saved connections and sessions
  that survive tab refresh/re-login. See its section below.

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
declaration and a `powershell` PATH requirement. Declared platforms are
authoritative for widget plugins too: install and enable are rejected on
non-Windows hosts (only legacy widget rows with no `platforms` at all are
host-independent). Handlers still check `host.IS_WINDOWS` and show a
"Windows-only" notice. System-wide changes
(HKLM keys, `sc`, `powercfg`, `netsh`, `winget`) and GPU/thermal counters need
the panel to run as Administrator; the pages display that state.

`pages.py` loads three isolated modules (`pages_tweaks.py`, `pages_dns.py`,
`pages_performance.py`) and re-exports their handlers. The performance module
adds `collect.ps1`; the user's PID, interval and on/off state live in
`runtime/plugin_data/win11gamingtoolkit/monitor.json` (`ZBCP_DATA_DIR`
override), and the DNS module keeps custom resolvers in `dns_settings.json` in
the same folder (older in-folder files are migrated on first load, so
marketplace updates preserve them).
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

### Docker Toolkit (`docker_toolkit`, 0.0.21)

Pages: `/docker/containers`, `/docker/compose`, `/docker/volumes`,
`/docker/networks`, `/docker/settings`, plus `/api/docker/*` handlers. Every
list is a responsive card grid with one card per row; no HTML tables remain.

- **Containers**: start, stop, restart, remove and on-demand logs. Containers
  owned by the proxy plugin — identified by the `zerrkit.managed_by` label, the
  `zbc-proxy-*` name or the Compose project label `caddy`/`haproxy` — are listed
  read-only with a badge beside the status badge and a bottom-right **Manage
  proxy** link to `/proxy/caddy` or `/proxy/haproxy`. Database Toolkit
  containers (`zerrkit.managed_by: database_toolkit` or a `zbc-db-*` name) are
  listed the same way with a **Manage databases** link to `/database/engines`.
  The JSON actions reject both, and they are excluded from homepage counts.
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
- **Remote nodes**: a Compose page picker lists the Docker nodes registered in
  Settings → Nodes. The **Single container on node** form deploys one container
  from a name, image, port mappings and `KEY=value` env lines — this is the
  default deployment mode. The per-project **Deploy Compose to node** /
  **Down Compose on node** buttons are the advanced path: they copy the
  project's Compose file, `.env` and extra files to the worker and run
  `docker compose`. Only registered keys are accepted and both sides validate
  names and paths.
- **Persistence**: settings, volumes and Compose projects live in
  `runtime/plugin_data/docker_toolkit/` (override with
  `ZBCP_DATA_DIR` in frozen builds), outside the plugin folder, so marketplace
  updates keep them; older in-folder files are migrated on first load.
- A `home_widgets` hook adds a homepage card with daemon state and container
  counts, refreshed every five seconds.

### Reverse Proxy Toolkit (`reverse_proxy_toolkit`, 0.1.4)

Pages: `/proxy/caddy`, `/proxy/haproxy`, `/proxy/settings`, plus
`/api/proxy/{config,files,deploy,container,settings}`. Nginx and Traefik are not
implemented. The manifest declares `dependencies: ["docker_toolkit"]`, so that
plugin must be installed and enabled first.

- Both proxy pages have a bind IP field for the published ports (default
  `0.0.0.0`, which publishes on every host interface; a host address such as
  `10.99.0.2` restricts publishing to that address and is written into the
  Compose mappings as `ip:host:container`), a port selector, an env editor, an
  additional-file browser (`extra/` mounted read-only into the container) and a
  native config editor (`Caddyfile` / `haproxy.cfg`) with highlighting, advisory
  lint and autocomplete. The HAProxy keyword list covers `resolvers` sections.
- Caddy plugins are Go module paths (optionally `@version`) turned into
  `xcaddy build --with` lines in a generated Dockerfile; without plugins the
  stock `caddy:2` image is used.
- Saving regenerates the Compose project in the persistent
  `runtime/plugin_data/reverse_proxy_toolkit/projects/` folder;
  Deploy runs `docker compose up -d`, and status polls every five seconds. All
  Compose calls go through a cached command probe that uses the standalone
  `docker-compose` binary when the Compose plugin is absent (common on Alpine).
  With a Docker node selected, the generated Compose file uses paths relative
  to the project folder and is sent to that node's worker together with the
  config, env and extra files; the worker runs it on the remote daemon. This
  replaces the old peer-panel proxy deploy call.
- When the control panel itself runs in Docker with a mounted daemon socket,
  generated Compose bind sources are translated from the panel's mount paths to
  the host's paths (found by inspecting the panel container). Without that
  translation the daemon created empty config directories and proxies such as
  HAProxy exited immediately. `env_file` and build contexts stay panel-side,
  because the Compose CLI reads those before talking to the daemon. Current
  project membership is compared using short 12-character IDs on both sides;
  `compose ps -aq` prints full IDs and made every current container look like
  a leftover from a previous install.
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

## DDNS Toolkit (`ddns_toolkit`, 0.0.7)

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
  `runtime/plugin_data/ddns_toolkit/settings.json`
  (`ZBCP_DATA_DIR` override), outside the plugin folder so marketplace updates
  preserve them; older in-folder files are migrated on load.

## Networking Toolkit (`networking_toolkit`, 0.0.1)

A cross-platform dashboard plugin (`type: widget`, `port: 0`, no launcher, no
homepage widget) with two pages in one **Networking Toolkit** sidebar dropdown:

- **Ports** (`/network/ports`) lists every active TCP/UDP socket with its bind
  address, state, PID, process name and container (if any).
- **Port map** (`/network/map`) shows the same inventory as colour-coded boxes:
  blue for Docker-published ports, red for ports with a host firewall block
  rule, orange for sockets occupied by a process, grey for other active
  sockets. A legend and counts summarize the current snapshot.

Both pages poll `/api/network/ports` every ten seconds and have a **Refresh**
button (`?action=refresh` bypasses the three-second collector cache). Discovery
stays dependency-free: Windows uses `netstat -ano` plus `tasklist` and reads
block rules from PowerShell `Get-NetFirewallRule`/`Get-NetFirewallPortFilter`
(falling back to `netsh`); Linux parses `/proc/net/{tcp,tcp6,udp,udp6}` and maps
socket inodes to PIDs via `/proc/<pid>/fd`, with block rules from `iptables`,
`ip6tables` or `nft`; macOS uses `lsof -nP -iTCP -iUDP` and `pfctl -sr`. Docker
ownership comes from `docker ps --format` when the CLI is present. All helper
commands are fixed argv lists with `shell=False` and `CREATE_NO_WINDOW` on
Windows. State is transient (there is nothing to persist), so updates cannot
lose configuration.

## Database Toolkit (`database_toolkit`, 0.0.1)

A cross-platform dashboard plugin (`type: widget`, `port: 0`, no launcher) that
declares `dependencies: ["docker_toolkit"]` and requires `docker` on PATH. It
must be enabled after Docker Toolkit, and its pages check that the daemon is
actually running. Four pages form one **Database Toolkit** dropdown:

- **Engines** (`/database/engines`) deploys and controls one Compose container
  per engine: MySQL (`mysql:8.0`), MariaDB (`mariadb:11`), PostgreSQL
  (`postgres:16`) and MongoDB (`mongo:7`). Each engine has its own host port,
  image and root password, plus a Start / Stop / Restart / Remove / Logs action
  and a per-engine concurrent-backup limit. Container names start with
  `zbc-db-`, use a named data volume and carry
  `zerrkit.managed_by: database_toolkit`, so they are managed here rather than
  from Docker Toolkit's container page.
- **Schemas** (`/database/schemas`) creates, edits and deletes schemas and their
  users through validated identifiers (no request text is ever shell input).
  Each schema can be included in scheduled backups; editing rotates its user
  password and updates that flag.
- **SQL executor** (`/database/sql`) runs a statement against a managed schema,
  lints it live and on the server (unbalanced quotes, multiple statements,
  missing semicolon, `DELETE`/`UPDATE` without `WHERE`, and blocked
  server-level statements such as `DROP DATABASE`) and saves queries for reuse.
  Large SQL goes through the core POST bridge.
- **Backups** (`/database/backups`) lists backup points with size/date, runs a
  backup manually, restores a selected point, deletes files and sets the
  schedule. Saving the schedule creates a managed `db_backup` scheduler job
  (see [architecture.md](architecture.md#scheduler)) that respects each
  engine's concurrency limit.

Backups use `mysqldump`/`mariadb-dump`, `pg_dump` and `mongodump --archive`
inside the container and stream straight to a file; restore pipes the saved
file back into the matching client. Settings, Compose projects, saved queries
and backup files live in
`runtime/plugin_data/database_toolkit/` (`ZBCP_DATA_DIR`
override), so marketplace updates preserve them. Its `home_widgets` hook adds
a homepage card with the schema count and storage size per enabled engine,
refreshed every five seconds from `/api/database/status`.

## Firewall Toolkit (`firewall_toolkit`, 0.0.1)

A **Linux-only** dashboard plugin (`type: widget`, `port: 0`, no launcher) for
iptables, UFW and nftables. Declaring only the `linux` platform means the
marketplace rejects install/enable on Windows and macOS; Debian, Ubuntu and
Alpine are supported through each engine's own command-line tool. Its four
pages form one **Firewall Toolkit** dropdown:

- **Engines** (`/firewall/engines`) shows whether each engine is installed and
  whether this toolkit is allowed to manage it. A missing engine gets a fixed
  install command (`apt-get install -y <package>` on Debian/Ubuntu, `apk add
  <package>` on Alpine, prefixed with passwordless `sudo` when not root). An
  "enabled" engine only unlocks its page — it never starts or stops the host
  firewall service.
- **iptables** (`/firewall/iptables`) lists IPv4/IPv6 chains as zones with their
  policies and all `-A` rules. New rules are built from a chain, target
  (ACCEPT/DROP/REJECT), protocol, validated source/destination IP or CIDR and
  optional port/range.
- **UFW** (`/firewall/ufw`) shows the default incoming/outgoing/routed policies
  as zones, numbered rules and an allow/deny/reject/limit form with direction,
  addresses, protocol and port.
- **nftables** (`/firewall/nftables`) parses tables/chains from `nft -a list
  ruleset` into zones and rules with their handles. New rules are added to an
  existing table/chain selected from the live listing.

On every engine page **Disable** removes the live rule and keeps a validated
copy in the disabled list so it can be restored; **Remove** deletes it outright.
All operations are fixed argv lists with `shell=False`, addresses go through
`ipaddress`, ports and identifiers are range-checked, and rules are resolved
against the current snapshot — request text never reaches a shell. State
(managed flags and disabled rules) lives in
`runtime/plugin_data/firewall_toolkit/` (`ZBCP_DATA_DIR`
override). The `home_widgets` card shows each enabled engine and its active
rule count, refreshed every five seconds from `/api/firewall/status`.

## Credentials Toolkit (`credentials_toolkit`, 0.1.0)

A platform-independent dashboard plugin (`type: widget`, `port: 0`, empty
launchers on Windows/Linux/macOS). Its single **Vault** page
(`/credentials/vault`, group **Credentials Toolkit**) lists saved credentials
and offers forms to add/edit them and to generate values. Each credential has
a name, an optional username, an optional password and an optional private key
with a declared type (`ed25519`, `rsa` or `ecdsa`). Passwords use `secrets` and
keys use fixed `ssh-keygen` argv (`shell=False`); if `ssh-keygen` is missing the
page reports it instead of failing. `/api/credentials` accepts fixed actions
`list`, `get`, `save`, `delete`, `generate_password` and `generate_key` through
the POST bridge; list responses never contain secrets. State lives in
`runtime/plugin_data/credentials_toolkit/credentials.json` with owner-only
permissions where supported, so marketplace updates preserve it. It declares no
homepage widget.

## Bookmarks (`bookmarks`, 0.1.0)

A platform-independent dashboard plugin (`type: widget`, `port: 0`, empty
launchers) that saves links with a title, short description, tags, an icon and
timestamps. It renders one **Bookmarks** dropdown directly below **Plugins**
through the `sidebar` hook; the pages themselves declare no `nav` so they do
not also appear as flat links. Declaring `group` would put them inside
Toolkits, which is not where a bookmark manager belongs.

- **List** (`/bookmarks/list`) shows one card per bookmark with its icon,
  clickable title, URL, description and tags. Creation and editing share one
  form; each card has **Edit** and **Delete**. The form accepts an icon as an
  image URL, a CSS class (rendered inside a theme `<i>`) or a local image
  upload (read as a data URI in the browser, 200 KB maximum). Tags are stored
  as typed and compared case-insensitively.
- **Metadata fetch**: **Fetch data** reads the page title, description,
  keywords, icon and Open Graph tags. When a Spider API key is configured and
  the plugin setting is on, it goes through the core `spider` module; otherwise
  (or when Spider fails) it uses a plain HTTP fetch with the same parser.
  **Fetch data via AI** sends the page text to the model configured on the
  settings page and fills title, description and 3–6 tags. Its button is
  disabled while no model is selected or the chosen AI provider has no key.
- **Settings** (`/bookmarks/settings`) selects an AI provider from the core AI
  Manager and a model id, with a catalogue datalist and a hint table of three
  tiers (budget, general, most accurate) showing input/output prices and an
  approximate USD cost per fetch. It also toggles Spider scraping and shows
  whether a Spider key exists (managed on the core Settings page). The search
  index card shows document/term counts and can rebuild `index.json`.
- **Search and sort**: the list sorts by last update, creation date or name in
  either direction and filters by any number of tag checkboxes (all selected
  tags must match). Free-text search uses the compiled index over title,
  description, tags and URL with exact and prefix term matches; the index is
  rebuilt after every save, delete or id-set change, and on demand.
- **AI and Spider credentials are not duplicated.** The plugin reads the AI
  endpoint/key from the AI Manager and the Spider key/settings from the core
  `spider` module, so a key is saved once for the whole panel. Only the
  provider id, model id and Spider on/off flag live in
  `runtime/plugin_data/bookmarks/settings.json`.
- **Persistence**: `bookmarks.json`, `settings.json` and `index.json` live in
  `runtime/plugin_data/bookmarks/` (`ZBCP_DATA_DIR` override), outside the
  plugin folder, so marketplace updates keep them. Bookmark count is capped at
  5000.

## Wiki (`wiki`, 0.1.0)

A platform-independent dashboard plugin (`type: widget`, `port: 0`, empty
launchers) for Markdown documentation. Its `sidebar` hook declares
`"order": 0`, so the **Wiki** dropdown renders directly below **Plugins**; its
pages declare no `nav`, so they do not also appear as flat links.

- **Pages** (`/wiki/pages`) shows a searchable page list beside the selected
  page rendered from Markdown, with **Edit** and **Delete**. `?mode=new` and
  `?mode=edit&id=…` open the editor: a Markdown textarea with a debounced live
  preview and an AI panel. The preview is rendered server-side by a small,
  dependency-free Markdown engine (headings, lists, tables, block quotes,
  fenced code, links, images and inline emphasis). Raw HTML is escaped and
  unsafe URL schemes such as `javascript:` are not turned into links.
- **AI editing**: **Enhance with AI** sends the page and a prompt to the model
  chosen on the settings page, then replaces the editor text; **Undo AI edit**
  restores the previous text. The prompt box is prefilled from the default
  prompt but is never saved: edits there apply to that run only. The presets
  fill the run prompt with readability, shortening, humanizer and ADHD-friendly
  instructions. The button is disabled when no model is selected or the chosen
  AI Manager provider has no key. AI edits are capped at 80,000 characters per
  run and return only Markdown.
- **Settings** (`/wiki/settings`) chooses the AI provider/model, default prompt
  and storage. The model catalogue comes from the AI Manager with budget,
  general and most-accurate hints plus an approximate cost for a typical
  8,000-character page.
- **Storage**: pages and the index live locally in
  `runtime/plugin_data/wiki/` (`pages.json`, `index.json`), or in an
  S3-compatible bucket as `<prefix>/pages.json` and `<prefix>/index.json`.
  Endpoint, region, bucket, access key, secret key, prefix and path-style
  addressing are configured on the settings page; settings and the secret stay
  local in `settings.json` with owner-only permissions. The plugin implements
  SigV4 in the standard library (no third-party client), supports path-style and
  virtual-host addressing, and offers **Test storage** (PUT/GET/DELETE probe)
  and **Copy local pages to S3** (only when the bucket has no `pages.json`).
- **Search**: `/wiki/pages?q=…` uses a compiled index over titles, Markdown
  headings and page content with exact and prefix matches. It is rebuilt after
  every save or delete and can be rebuilt from the settings page.

## SSH Toolkit (`ssh_toolkit`, 0.2.1)

A platform-independent dashboard plugin (`type: widget`, `port: 0`, empty
launchers). Two pages form one **SSH Toolkit** sidebar dropdown:
**Connections** (`/ssh/connections`) saves host, port, username, a per-connection
shell (blank = the host's login shell) and an auth source (none, a saved
credential, a password or a private key), **Settings** (`/ssh/settings`) sets the
terminal theme, and **Terminal** (`/ssh/terminal`) opens a browser terminal in a 75%-width,
75%-height container. A tab bar manages several independent SSH sessions: pick
a saved connection and press **New session**, switch with the session buttons,
or end the active one with **End session**. Session ids are kept in the browser
and the URL, so a refresh reattaches to the same panel-owned ssh process. The
renderer answers DA/DSR/XTGETTCAP queries with minimal xterm-like replies, so
fish and other shells don't wait 10 seconds for terminal identity, and it
defers repainting while text is selected so output can be copied. The ssh
process gets `TERM=xterm-256color` / `COLORTERM=truecolor`, and the renderer
handles basic, 256-colour and RGB SGR sequences so prompts are coloured. The
reader pushes output to the browser as soon as it arrives (no 100ms poll), and
the renderer keeps a fixed viewport plus a 5000-line scrollback with
frame-coalesced repaints, so even heavy output stays responsive. The header
shows the live cursor position as `Ln <row>, Col <column>`, counting scrolled
lines, and a blinking block cursor marks that position in the output.

The core registers a generic WebSocket bridge, `/ws/plugin/<key>/<path>`,
which resolves the plugin key through the DB registry and calls an async
`ws_handler(request, ws, path)` in the enabled plugin's trusted `pages.py`.
SSH Toolkit starts `ssh -tt` with `shell=False` and keeps the process owned by
the panel, not by the tab. The `ssh` client must be on the panel's PATH: the
published container image includes `openssh-client`; on other hosts install the
OpenSSH client (or declare `ssh` in the manifest's `requirements`); a session id stored in the browser reattaches to the
same process after a refresh or a new login. POSIX hosts get a real PTY and
honour terminal resize; Windows uses `ssh -tt` over pipes. The local terminal
renders common ANSI colour/cursor sequences and forwards Tab, Ctrl+C, Ctrl+D,
Ctrl+A, Ctrl+V, arrow keys and paste events, so shells and full-screen editors
work without a third-party JavaScript dependency. If Credentials Toolkit is
installed, the connection form offers its saved credentials as an auth source
and the panel resolves password/key values server-side. Connections live in
`runtime/plugin_data/ssh_toolkit/connections.json`; temporary private keys are
written under the same data root with owner-only permissions. End a session
from the terminal's **End session** button or `POST /api/ssh` with `action=kill`.

## Adding a plugin

Start from the sample at `/plugins/sample.zip`, edit `plugin.json`, keep all
launcher files inside the archive, and upload it. If it declares `pages` or
`hooks`, include `pages.py` and every referenced template. A trusted plugin may
also expose `async def ws_handler(request, ws, path)` in `pages.py`; the core
makes it reachable at `/ws/plugin/<key>/<path>` only while the plugin is enabled.
