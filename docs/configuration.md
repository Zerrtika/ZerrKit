# Authentication, network exposure, caching and storage

These settings change how the panel is exposed and protected, caches remote data
and stores state. All of them are local to this core app; plugin state is
unchanged.

## Authentication (on by default)

A fresh install redirects to `/auth/setup` to create the first administrator;
the panel is not usable until that account exists. A username (3–32 letters,
digits or `. _ @ -`) and a password (at least 8 characters) are stored as
`pbkdf2_sha256$<iterations>$<salt>$<hash>` values in the main DB — never in
plain text and never in a log line. The **Authentication** card in `/settings`
can change credentials or disable login on a trusted network.

With authentication on:

- Every page and API route except `/health`, `/static/*`, `/auth/setup`,
  `/auth/login` and `/auth/logout` requires a signed session cookie
  (`zkit_session`, HTTP-only, `SameSite=Lax`, `Secure` only when the request
  itself is HTTPS). Signed worker routes (`/api/node/*`, `/api/nodes/result`)
  instead authenticate with `X-ZKIT-NODE-KEY` / `X-ZKIT-NODE-TOKEN` headers.
- Unauthenticated page requests redirect to `/auth/login?next=…`; JSON requests
  (anything under `/api/` or with `Accept: application/json`) get `401` with
  `{"error": "Authentication required."}`.
- The **Save session for** selector offers 12h, 24h, 3d, 7d, 14d and 31d. It
  applies to new logins only; existing tokens keep the expiry they were signed
  with. Saving credentials rotates the signing secret, which signs out every
  existing session immediately. The **Log out** button in the navbar deletes
  the cookie.
- Five failed attempts from one IP within a minute are throttled with a short
  message on the login page. Failed logins are logged without the password.
- `/health` deliberately stays public for container health checks; the
  navbar's backend badge uses `/api/live` instead.

Disabling authentication keeps the saved credentials so it can be turned back
on without retyping them; the current session cookie simply stops being
required. The TUI and GUI call `services.py` in-process and therefore do not
ask for a password.

Security note: authentication is a convenience for a trusted network, not a
substitute for keeping the panel local. Serve it through HTTPS if you enable it
on a non-loopback address.

## Bind address, CORS and response headers

The **Bind address** setting accepts an IP address, `localhost` or a plain DNS
hostname (for example `panel.example.com`); the hostname is resolved when the
server starts. Changing it restarts the in-process server and redirects the
browser to the new address. Loopback addresses keep the no-auth warning; any
other bind target should be protected by authentication and HTTPS.

**Cross-origin requests (CORS)** are disabled by default. When enabled, only
exact origins from the comma-separated allowlist are accepted, such as
`https://app.example.com` or `http://localhost:3000`. Wildcards, paths, queries
and credentials in origins are rejected. Preflight `OPTIONS` requests are
answered for allowed origins with `GET, POST, OPTIONS` and
`Content-Type, Authorization`; browser cookie login across origins is not
supported.

Every response carries `Cache-Control: no-store`, `X-Content-Type-Options:
nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer`. HTML pages
also get a per-request Content-Security-Policy: scripts must be same-origin or
carry a fresh nonce (injected into every inline `<script>`), while existing
inline event attributes remain allowed through `script-src-attr 'unsafe-inline'`
until plugins are refactored. Styles need `unsafe-inline` because the vendored
Tailwind browser build injects them at runtime. Images may come from this
origin, a `data:` URI or HTTP/HTTPS, so plugins can render remote bookmark
icons and previews.

## Central logging (optional, loguru by default)

`logging_setup.configure()` always installs the local loguru file sink in
`zerrkit/logs/`. The **Central logging (ZerrKit Logger)** card on `/settings` can
add a second sink that sends INFO-and-higher records to a
[ZerrKit Logger](../../zerrkit_logger/README.md) server:

| Setting | Meaning |
| --- | --- |
| Enabled | Off by default; local loguru logging is unaffected either way |
| IP address or domain | `127.0.0.1`, `localhost`, a LAN IP or a DNS hostname (no scheme or path) |
| Logger port | Usually `8080` |
| Source name | Stable key used to group entries in the Logger UI (default `zerrkit`) |
| Ingest token | Bearer token from the Logger's Settings page |

`central_logger.py` keeps a bounded queue and posts batches from one daemon
thread with a short timeout. An unreachable Logger, bad token or full queue
only drops remote copies; the local log file and the panel keep working, and
no `logger` call is made from the sink (so there is no feedback loop). The token
is stored in the `settings` table, masked on the page and never returned by an
API. "Test connection" sends one real entry using the values currently in the
form without saving them.

Changing the settings reconfigures the sink immediately; a restart is not
needed. Disabling the bridge removes the sink but keeps the saved token.

## Spider web scraping (optional)

The **Spider web scraping** card on `/settings` stores one
[Spider](https://spider.cloud/) API key plus the scrape defaults used by
plugins that fetch page metadata (Bookmarks today):

| Setting | Meaning |
| --- | --- |
| API key | Saved in the `settings` table, masked on the page and never returned by an API or written to a log; blank keeps the current key |
| Return format | `markdown`, `text` or `raw`; metadata fetching overrides it per request |
| Request timeout | 5–120 seconds passed to Spider as `request_timeout` |
| Max content | 1,000–200,000 characters kept from each response |
| Readability / cache | Spider's `readability` and `cache` flags |

The endpoint is fixed to `https://api.spider.cloud/scrape`; no request value can
change the host. `spider.py` calls it with the saved key, returns errors instead
of raising, and caps the response at 8 MB. "Test connection" scrapes
`https://example.com` so a bad key or an empty credit balance shows up
immediately. Removing the key keeps the scrape defaults; plugins then fall back
to a plain HTTP fetch.

Plugins never copy the key into their own state: they import the core
`spider` module and read `config()`/`scrape()` from there, so one saved key
serves the whole panel. AI metadata uses the separate AI Manager key, not the
Spider key.

## Shared cache (optional, in-memory by default)

`cache.py` provides `get`, `set`, `delete` and `get_or_set` for JSON-safe values.
The default is a thread-safe, TTL-limited in-process dictionary, so the app
behaves exactly as before when Redis/Valkey is not configured. The
**Redis / Valkey cache** card on `/settings` accepts a URL such as
`redis://127.0.0.1:6379/0`, `rediss://…`, `valkey://host:6379/0` or
`valkeys://…`; `valkey://` is normalised to `redis://` because redis-py speaks
to both. Credentials in the URL are accepted but masked in the UI and logs.

Currently cached through this layer:

- update checks in `version.py` (10 minutes);
- the plugin marketplace catalog in `marketplace.py` (10 minutes);
- AI model catalogues in `ai.py` (5 minutes, keyed by provider plus a SHA-256 of
  the base URL and API key — the key itself is never cached).

A connection failure at save time, at startup or during a request is logged
once and transparently degrades to the in-memory backend; no page is blocked.
`?refresh=1` bypasses both the shared and in-memory layers. Environment
overrides `ZKIT_CACHE_ENABLED`, `ZKIT_CACHE_URL` and `ZKIT_CACHE_TTL` are read
before saved settings.

## Scheduler transport and workers

`ZKIT_WORKERS` (or `--server --workers N`, 1–16) selects how many Sanic worker
processes serve HTTP. It applies to server-only launches; the TUI and GUI own a
single in-process server so their bind-IP restart still works. Job dispatch is
gated to the primary worker.

`ZKIT_SCHEDULER_TRANSPORT` (or the `scheduler_transport` setting) is `local`
(default), `stream` or `worker`:

- `local` — the panel's scheduler thread executes jobs directly.
- `stream` — job ids are published to `zerrkit:jobs` and consumed by the
  `zerrkit-workers` group in this process.
- `worker` — the panel only publishes; run
  `python control_panel/worker.py` beside it to consume jobs. The worker needs
  the Redis/Valkey cache configured above and reads the same DB and plugin data
  root. `ZKIT_SCHEDULER_TRANSPORT=worker` is the one-command switch.
  A Go Docker worker is also published at
  <https://github.com/Zerrtika/zerrkit_worker>; it deploys Compose projects on
  remote nodes over signed HTTP and can consume fixed jobs from the stream,
  reporting results to `/api/nodes/result`. Its `docker-compose.example.yml`
  runs Valkey, a panel and that worker together; the main app's
  `docker-compose.worker.example.yml` adds PostgreSQL to the same stack.
  Register the worker's key, URL and secret under **Settings → Nodes** and give
  jobs a config such as `{"node": "<key>", "action": "up", "project":
  "my-stack", "compose": "…"}`. The broker is optional for the worker's HTTP
  endpoints; Redis is only needed for scheduled stream jobs.

## Docker nodes (multi-node)

Settings → **Nodes** stores a user-chosen display name, a stable key, the URL
of a Go worker and a shared secret for each remote Docker host. A node is
**not another panel**: the worker manages containers on its own host, while
host services, PIDs and loopback port status stay with this panel. Browser
requests select a node key; the address and token always come from this
registry. The worker accepts signed calls at `/api/node/ping` and
`/api/node/docker` when the `X-ZKIT-NODE-KEY` / `X-ZKIT-NODE-TOKEN` headers
match. The default action deploys **one container** (`docker run` with a fixed
argv built from a validated image name, container name, port mappings and env
vars); actions are `deploy`, `remove`, `restart`, `stop`, `start`, `status` and
`logs`. Compose projects remain available as an explicit advanced mode with a
`mode: "compose"` payload and `up`/`down`/`restart`/`stop`/`start`/`status`/
`logs` actions. Project, container and file names are validated on both sides.

Adding a node offers two ways to install the worker, with no core panel on the
node. With SSH Toolkit installed and enabled, select a saved key-based
connection and check **Deploy the worker on this host now over SSH**: the panel
runs a fixed `docker run` command on that host through `ssh` (no shell, no
arbitrary command). Password-only SSH connections cannot be automated this way.
Alternatively, click **Show manual install command** to copy the same one-line
`docker run` command and run it on the host yourself. The command publishes port
8787, mounts the Docker socket and embeds the node key and secret — keep it
private and firewall the port.

Docker Toolkit offers **Deploy to node** / **Down on node** buttons on each
Compose project, and Reverse Proxy Toolkit has a **Deploy to Docker node**
selector plus a default node in its global settings. A scheduled job of type
`docker_deploy` carries `{"node": "<key>", "action": "deploy", "name": "<name>",
"image": "<image>", "ports": [], "env_vars": {}}` to deploy one container on a
node. The advanced `compose_deploy` type uses `{"node": "<key>", "action":
"up", "project": "<name>", "compose": "…"}`. Stream job configs are capped at
20 KB, so large Compose projects should use the toolkits' on-demand HTTP
deployment.

If the broker is unreachable, the scheduler falls back to local execution and
logs a warning; pages and job results keep working. No new runtime dependency
is needed. See [architecture.md](architecture.md#scheduler-transports-and-the-job-worker)
and the workspace `multinode.md` plan for deployment details.

## Storage backends (PostgreSQL when reachable, SQLite fallback)

`db.py` selects the backend once at startup. With no `ZKIT_DB_TYPE`, it probes
PostgreSQL with a 2-second timeout and uses it when reachable; otherwise it
falls back to SQLite. Set `ZKIT_DB_TYPE=sqlite` explicitly to keep the local
file even when a Postgres server is available.

| `ZKIT_DB_TYPE` | Backend | Connection variables |
| --- | --- | --- |
| unset | PostgreSQL if reachable, else SQLite | see below |
| `sqlite` | `runtime/control_panel.db` | none |
| `postgres` / `postgresql` / `pg` | PostgreSQL | `ZKIT_DB_HOST` (default `127.0.0.1`), `ZKIT_DB_PORT` (`5432`), `ZKIT_DB_NAME` (`zerrkit`), `ZKIT_DB_USER`, `ZKIT_DB_PASSWORD` |
| `mysql` / `mariadb` | MySQL / MariaDB | `ZKIT_DB_HOST`, `ZKIT_DB_PORT` (`3306`), `ZKIT_DB_NAME`, `ZKIT_DB_USER`, `ZKIT_DB_PASSWORD` |

The same six tables (`settings`, `ai_keys`, `plugins`, `service_state`,
`scheduled_jobs`, `job_runs` and their indexes) are created on first use in any
backend. SQL uses `?` placeholders translated to `%s`, portable upserts
(`ON CONFLICT` on SQLite/PostgreSQL, `ON DUPLICATE KEY UPDATE` on MySQL) and
`information_schema` column checks on the server backends. Each request opens a
short-lived connection with commit/rollback, so no connection is shared across
threads.

Changing the backend requires a restart, and **does not migrate existing
data**: export your plugin configuration and settings before switching. The
`/settings` page shows the active backend and a live connectivity check. All
three drivers (`redis`, `psycopg[binary]` and `PyMySQL`) are listed in
`requirements.txt`; SQLite needs none of them at runtime, but the app imports
them lazily and still starts if a driver is missing.
