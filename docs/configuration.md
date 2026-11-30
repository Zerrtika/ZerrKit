# Authentication, caching and storage backends

Three optional settings change how the panel protects itself, caches remote data
and stores state. All of them are local to this core app; plugin state is
unchanged.

## Authentication (optional, off by default)

A fresh install keeps the documented behaviour: no login, bound to
`127.0.0.1`. Open `/settings` and use the **Authentication** card to set a
username (3–32 letters, digits or `. _ @ -`) and a password (at least 8
characters), then choose **Enabled** and save. Passwords are stored as
`pbkdf2_sha256$<iterations>$<salt>$<hash>` values in the main DB — never in
plain text and never in a log line.

When enabled:

- Every page and API route except `/health`, `/static/*`, `/auth/login` and
  `/auth/logout` requires a signed session cookie (`zkit_session`, HTTP-only,
  `SameSite=Lax`, `Secure` only when the request itself is HTTPS).
- Unauthenticated page requests redirect to `/auth/login?next=…`; JSON requests
  (anything under `/api/` or with `Accept: application/json`) get `401` with
  `{"error": "Authentication required."}`.
- Sessions expire after 12 hours. Saving new credentials rotates the signing
  secret, which signs out every existing session immediately. The **Log out**
  button in the navbar deletes the cookie.
- Five failed attempts from one IP within a minute are throttled with a short
  message on the login page. Failed logins are logged without the password.
- `/health` deliberately stays public for container health checks and the
  navbar's backend badge.

Disabling authentication keeps the saved credentials so it can be turned back
on without retyping them; the current session cookie simply stops being
required. The TUI and GUI call `services.py` in-process and therefore do not
ask for a password.

Security note: authentication is a convenience for a trusted network, not a
substitute for keeping the panel local. Serve it through HTTPS if you enable it
on a non-loopback address.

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

## Storage backends (SQLite by default)

`db.py` selects the backend once at startup:

| `ZKIT_DB_TYPE` | Backend | Connection variables |
| --- | --- | --- |
| `sqlite` (default, also for unset/invalid values) | `runtime/control_panel.db` | none |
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
