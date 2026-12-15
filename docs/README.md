# Documentation

`README.md` is the quick start and feature overview for **ZerrKit - Power User
Toolkit**. These files go deeper into the local core and its extensions:

| File | What it covers |
| --- | --- |
| [architecture.md](architecture.md) | Modules, request flow, DB schema, settings keys, process control, logging |
| [configuration.md](configuration.md) | Authentication (on by default, first-run setup), Spider web scraping, Redis/Valkey cache and SQLite/PostgreSQL/MySQL storage (PostgreSQL default when reachable) |
| [plugins.md](plugins.md) | Manifest fields, install/lifecycle, launchers, requirements, marketplace plugins |
| [pages.md](pages.md) | Plugin-contributed web pages and JSON endpoints (`pages.py`) |
| [hooks.md](hooks.md) | `{{HOOK:name}}` insertion points, registration, handlers, add/remove/update checklist |
| [endpoints.md](endpoints.md) | Complete HTTP endpoint reference |
| [updates.md](updates.md) | App version checks, git updates and the plugin marketplace catalog format |

## Screenshots

| Page | Image |
| --- | --- |
| Homepage widgets | [homepage.png](images/homepage.png) |
| Installed plugins | [plugins.png](images/plugins.png) |
| Plugin marketplace | [marketplace.png](images/marketplace.png) |
| Settings (bind address, auth, CORS, cache) | [settings.png](images/settings.png) |
| DDNS Toolkit settings | [ddns-settings.png](images/ddns-settings.png) |
| Docker Toolkit containers | [docker-containers.png](images/docker-containers.png) |
| Maintenance | [maintenance.png](images/maintenance.png) |
| Sign-in | [login.png](images/login.png) |

![Homepage](images/homepage.png)

## Keeping docs current

These documents are part of the codebase, not an afterthought. When you change
extension metadata, pages, hooks, endpoints or the DB schema, update the matching
file in this folder in the same change.

Conventions used here:

- Paths are relative to the repository root unless stated otherwise.
- `key` always means a plugin key from `plugins/<key>/` and the `plugins` DB row.
- Code references use backticks (e.g. `plugins.plugin_hooks()`).
- Runtime dependencies are Sanic (web framework), loguru (logging), redis-py
  (Redis/Valkey cache), psycopg 3 and PyMySQL (optional DB backends). Core
  modules otherwise stay standard-library only.
