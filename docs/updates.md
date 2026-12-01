# Updates and the plugin marketplace

Repository URLs live in `REPOSITORIES.md`. Both features use only the standard
library, fixed HTTPS URLs, short timeouts and in-memory caches, so a network
failure shows a warning instead of breaking the page. HTTPS fetches go through
`control_panel/http_client.py`: on macOS it adds the system CA bundle
(`/etc/ssl/cert.pem` or `SystemRootCertificates.keychain`) to the verifying
context, which fixes `CERTIFICATE_VERIFY_FAILED` on Python builds without their
own CA store. Certificate verification is never disabled.

## App version and updates

- The canonical local version is the `version` field of `version.json` at the
  repository root. Bump that file when releasing a new version.
- `control_panel/version.py` fetches `version.json` from the main repository's
  `main` branch and compares numeric parts (`1.2.0` vs `v1.2`). If the file is
  missing it falls back to the latest GitHub release tag.
- Results are cached for ten minutes. `/maintenance?refresh=1`, the **Check for
  updates** button and `GET /api/version?refresh=1` bypass the cache.
- If the remote version is higher, `/maintenance` shows an **Update available**
  alert with links to the release page (`RELEASES_URL`) and source archive
  (`DOWNLOAD_URL`).
- For git checkouts, **Update via git** runs `git pull --ff-only` in the app root
  with `shell=False` and a 120-second timeout. No request data reaches the
  subprocess. The panel must be restarted after either update method.

A typical remote `version.json`:

```json
{
  "version": "1.2.0",
  "notes": "Short release note shown on the maintenance page."
}
```

## What survives an update

An app update (`git pull --ff-only`, then restart) only replaces tracked code,
templates and static assets. `runtime/` (the SQLite DB, service logs and
service state) and `logs/` are gitignored, and the sibling plugin repository is
outside `zerrkit/`. Settings (bind IP, sidebar, auth, cache), AI keys, plugin
rows, scheduler jobs and their run logs, and all plugin runtime data therefore
survive. The restart clears in-memory caches and the login throttle; Redis/Valkey
data survives when that cache is enabled.

A marketplace plugin update stops a running service, replaces the plugin
folder, then restores the user-editable DB fields (`name`, `description`,
`host`, `port`, `start_timeout`, `config`, `enabled`) from the old row. Manifest
fields (version, launchers, requirements, pages, hooks, dependencies) come from
the new archive. State written under
`zerrkit_plugins/runtime/plugin_data/<key>/` — Docker Toolkit settings and
Compose projects, Reverse Proxy Toolkit state and projects, DDNS Toolkit
endpoints/secrets, and Win11GamingToolkit `monitor.json` / `dns_settings.json` —
is never deleted by uninstall; older in-folder copies are migrated on first
load. SimpleReverseProxy's `.panel-config.json` is regenerated from the saved
DB config on the next start.

Known caveats:

- The service is stopped and not restarted; its PID/"Since" state is cleared.
  Status is derived from the listening port, so the DB state is cosmetic.
- A new manifest that rejects the old `config` leaves the plugin disabled with
  a warning; its managed scheduler jobs stay in the DB but fail until enabled.
- The app update does not update plugins, and an app restart does not restart
  services that were running in their own consoles.

## Plugin marketplace

`/plugins/marketplace` lists plugins from the plugin repository. It first tries
`marketplace.json` at the repository root; when the remote is unreachable it
uses the sibling `zerrkit_plugins/marketplace.json` checkout and its local
`archives/*.zip`, and finally lists `.zip` files in the repository root and
`archives/` through the GitHub contents API. The catalog is cached for ten
minutes; **Refresh catalog** or `?refresh=1` forces a new fetch.

### Catalog format

```json
{
  "plugins": [
    {
      "key": "win11gamingtoolkit",
      "name": "Win11GamingToolkit",
      "description": "Windows gaming tweaks, DNS checker and performance meter.",
      "version": "0.0.1",
      "zip": "archives/Win11GamingToolkit.zip",
      "platforms": ["windows"]
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `key` | Must match the archive's `plugin.json` key (2–32 lowercase letters/digits/underscores) |
| `name`, `description` | Display text on the marketplace page |
| `version` | Compared with the installed version to offer an update; omit to disable the comparison |
| `zip` | Archive path relative to the repository root (e.g. `archives/foo.zip`), or an HTTPS URL on a GitHub host |
| `platforms` | Optional list of supported OS names; a host not in the list gets an **Incompatible host** badge and a disabled Install/Update button |

Relative `zip` paths use safe `[A-Za-z0-9][A-Za-z0-9._-]*` segments separated by
`/` (no leading `/` and no `..`), e.g. `archives/foo.zip`.
Absolute URLs must use HTTPS with host `github.com`, `raw.githubusercontent.com`,
`objects.githubusercontent.com`, `codeload.github.com` or `api.github.com`.

### Install and update flow

1. The form `key` is matched against catalog entries only — it never becomes a
   URL, filesystem path or command.
2. The archive is downloaded (20 MB cap) and its `plugin.json` is validated with
   the same rules as an uploaded archive, including host compatibility. Catalog
   entries whose `platforms` exclude this host are badged and their install
   button is disabled, so the form never reaches this step.
3. On an update, a running service is stopped, the old plugin is uninstalled,
   the new archive is installed, and saved `config` / `enabled` state is
   restored when the new manifest accepts it. A config schema change leaves the
   plugin disabled with a warning. If re-enabling fails only because a host
   requirement check fails transiently (for example a CLI outside a minimal
   PATH), the saved enabled state is still restored and the check is logged;
   requirements remain enforced before a service starts.
4. Built-in plugins cannot be replaced from the marketplace.

Related endpoints: `GET /plugins/marketplace`, `GET /api/version`,
`POST /plugins/marketplace/refresh`, `POST /plugins/marketplace/install`,
`POST /maintenance/version/check`, `POST /maintenance/update/git` (see
[endpoints.md](endpoints.md)).
