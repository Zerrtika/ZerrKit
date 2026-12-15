# ZerrKit - Power User Toolkit

A modular toolkit for power users with a growing number of extensions/plugins.
Authentication is **on by default** (first-run administrator setup); PostgreSQL
is the default store when reachable, with SQLite as fallback and an explicit
`ZKIT_DB_TYPE=sqlite` option.
Its local core is a Sanic web app (Python 3.10+) for checking host services and
controlling the extensions that run them. It detects the host OS, only runs
compatible extensions, and keeps settings in PostgreSQL when a server is
reachable, otherwise in a local SQLite database (`runtime/control_panel.db`);
`ZKIT_DB_TYPE=sqlite` forces the file. It binds to `127.0.0.1` by default. The
storage backend is chosen at startup from the `ZKIT_DB_*` environment variables
(the Settings storage card is read-only); the Redis/Valkey cache, authentication
and bind address are managed in Settings or via environment variables.

![ZerrKit homepage with enabled plugin widgets and the grouped sidebar](docs/images/homepage.png)

## Features

- **Modular, plugin-driven design** — the core is a shell for extensions. Add
  capabilities from the integrated marketplace with a **one-click Install**, or
  upload a `.zip` at `/plugins/install`. Enable, disable, configure and
  uninstall plugins at any time.
- Host OS detection and PATH requirement checks; declared platforms are
  authoritative for every plugin type, so only compatible plugins can be
  installed or enabled.
- Homepage widgets with live service status and Start / Restart / Stop, details
  and on-demand service logs.
- Plugin-contributed pages with nested groups under the sidebar's Toolkits
  dropdown (plugins can add items via the `toolkits` hook; the dropdown is
  hidden when neither contributes anything) and template hooks; System Monitor
  adds `/resources`, `/processes` and the CPU/RAM navbar badge.
- Core tooling: AI Manager, saved Spider web-scraping credentials, an app log
  viewer, settings and a maintenance page that checks this repository for
  updates.
- Core scheduler with local, Redis Streams and worker transports, remote Docker
  nodes with signed container-deployment calls, a trusted-plugin WebSocket
  bridge and optional Sanic workers (`--workers`). Adding a node deploys a
  single worker container over SSH from a saved SSH Toolkit connection, or shows
  a one-line install command to run manually — no core app or broker on the
  node. Deployments to a node default to a single container; Compose projects
  are an advanced mode.
- Authentication is **on by default** with a first-run administrator setup and
  selectable session duration, exact-origin CORS and nonce-based CSP; disable it
  only on a trusted network. An in-memory or Redis/Valkey cache serves remote
  lookups and storage uses SQLite/PostgreSQL/MySQL. The bind address accepts an
  IP, `localhost` or a DNS hostname (see
  [`docs/configuration.md`](docs/configuration.md)).
- Console menu (TUI) and tkinter desktop GUI, both with start / stop / restart,
  update, set-IP and full-app restart actions (to apply code changes); optional
  Docker setup and a small POSIX fallback.
- Single-file executables: `build.bat` builds the Windows TUI/server and GUI;
  `build_gui.py` builds the GUI on Windows, macOS and Linux, and a release
  workflow publishes all three GUI binaries with each tagged release.

## Screenshots

| View | View |
| --- | --- |
| <img src="docs/images/homepage.png" width="480" alt="Homepage widgets and grouped sidebar"> Homepage | <img src="docs/images/plugins.png" width="480" alt="Installed plugin cards"> Plugins |
| <img src="docs/images/marketplace.png" width="480" alt="Plugin marketplace"> Marketplace | <img src="docs/images/settings.png" width="480" alt="Settings page"> Settings |
| <img src="docs/images/ddns-settings.png" width="480" alt="DDNS Toolkit settings"> DDNS Toolkit | <img src="docs/images/docker-containers.png" width="480" alt="Docker containers"> Docker Toolkit |
| <img src="docs/images/maintenance.png" width="480" alt="Maintenance page"> Maintenance | <img src="docs/images/login.png" width="480" alt="Sign-in page"> Sign-in |

## Available plugins

| Plugin | Platforms | What it adds |
| --- | --- | --- |
| **SimpleReverseProxy** | Windows, Linux, macOS | A configurable local reverse proxy. Set source and target addresses on its Configure page before starting; its homepage card comes from the shared widget hook. |
| **System Monitor** | Windows, Linux, macOS | `/resources`, `/processes`, `/api/app-usage` and the live CPU/RAM navbar badge. Helper shell commands stay hidden from the GUI. |
| **Win11GamingToolkit** | Windows | Windows 11 tweaks, runtime checks and winget helpers, service/telemetry controls, DNS latency checker and a per-process performance meter — seven pages in one sidebar dropdown. |
| **Docker Toolkit** | Windows, Linux, macOS | Containers, Compose projects with a linted YAML/`.env` editor, volumes with driver/advanced options, networks and Docker paths. Checks the daemon as well as the CLI, with a Start Docker button; adds a homepage status card. |
| **Reverse Proxy Toolkit** | Windows, Linux, macOS | Deploy Caddy and HAProxy with Docker Compose: port selector, env editor, highlighted/linted config editors with autocomplete, extra files and a Caddy plugin builder. Detects leftover containers and legacy files from updates. Requires Docker Toolkit; adds a homepage status card. Nginx/Traefik are not implemented yet. |
| **DDNS Toolkit** | Windows, Linux, macOS | Manage DDNS endpoints (Spaceship, Cloudflare, DuckDNS, No-IP) with a full hostname, address and TTL per endpoint; provider credentials live in the Settings env map and each resolver has a Test button. A managed scheduler job syncs endpoints; adds a homepage status card. |
| **Networking Toolkit** | Windows, Linux, macOS | Active TCP/UDP port inventory with bind addresses, owners and firewall blocks, plus a colour-coded port map. |
| **Database Toolkit** | Windows, Linux, macOS | MySQL/MariaDB, PostgreSQL and MongoDB containers: schemas/users, a linted SQL editor and scheduled backups. Requires Docker Toolkit. |
| **Firewall Toolkit** | Linux | iptables, UFW and nftables engine detection, zones/chains, validated rules and restore of disabled rules. |
| **Credentials Toolkit** | Windows, Linux, macOS | Save named credentials with username, optional password and optional RSA/Ed25519/ECDSA key; generate passwords and keys. No homepage widget. |
| **Bookmarks** | Windows, Linux, macOS | Save links with title, description, tags and an icon; fetch metadata from the page or with the AI Manager model, optionally through Spider; filter by tags, sort and search a compiled index. Its sidebar dropdown sits below Plugins. |
| **Wiki** | Windows, Linux, macOS | Markdown documentation pages with live preview, AI-assisted editing with per-run prompts, local or S3-compatible storage and a compiled search index. Its sidebar dropdown sits directly below Plugins. |
| **SSH Toolkit** | Windows, Linux, macOS | Saved SSH connections and a browser terminal with persistent sessions, shell-style key handling and optional Credentials Toolkit auth sources. No homepage widget. |

Install any of them from `/plugins/marketplace` in one click. Older Windows
gaming plugins (Win11GamingTweaker, Win11DNSChecker and
Win11GamingPerformaneMeter) are merged into Win11GamingToolkit automatically.

## Install

Pick one of the three options below. They use PostgreSQL when a server is
reachable (with SQLite fallback), bind to `127.0.0.1` by default and have
authentication **enabled by default** with first-run administrator setup;
disable it only on a trusted network.

### From source

1. Install Python 3.10+ and the runtime dependencies:
   `python -m pip install -r requirements.txt` (a root `.venv` is used if present).
2. Start a front end:

   - Windows: `run.bat` (console TUI) or `run_gui.bat` (desktop GUI, uses
     windowless `pythonw.exe` so no extra console window appears). Double-click
     `run_gui.vbs` for a launch with no terminal window at all.
   - macOS/Linux: `chmod +x run.sh run_gui.sh` once, then `./run.sh` or
     `./run_gui.sh` (the GUI needs tkinter).
   - Add `--verbose` / `-v` to mirror logs to the console.
   - Or skip the front end: `python control_panel/app.py --port 8765 --workers 4`
     (`--workers` applies to server-only launches; TUI/GUI stay in-process).
   - Optional job worker: `python control_panel/worker.py` with
     `ZKIT_SCHEDULER_TRANSPORT=worker` and a configured Redis/Valkey cache.
3. Open <http://127.0.0.1:8765> and create the administrator on first launch. A
   port can be passed as the first argument to the launchers (default `8765`).
4. Plugins install into `plugins/` beside the app; the folder is created on
   first start (`ZBCP_PLUGINS_ROOT` moves it), or upload archives at
   `/plugins/install`.

### Via executable

1. On Windows, run `build.bat` to create `dist\Zerrkit.exe` and
   `dist\ZerrkitGUI.exe`, each with a Desktop shortcut. On any host,
   `python build_gui.py` builds just `ZerrkitGUI` (PyInstaller is build-only).
   Tagged releases publish `ZerrkitGUI-<version>-windows.exe`,
   `ZerrkitGUI-<version>-macos` and `ZerrkitGUI-<version>-linux`.
2. `Zerrkit.exe` opens the TUI; `Zerrkit.exe --server --port 8765` runs only the
   HTTP server, `--gui` opens the GUI; `ZerrkitGUI.exe` opens the GUI directly.
   The GUI exe is windowed, so no console window appears.
3. Open <http://127.0.0.1:8765> and create the administrator on first launch.
   Templates, static assets and the version file are bundled inside the exe,
   while the DB, logs and plugins live beside it
   (`ZBCP_DATA_DIR` and `ZBCP_PLUGINS_ROOT` move those roots).

### Docker

1. Five Compose examples are provided: `docker-compose.example.yml` and
   `docker-compose.sqlite.example.yml` (app + SQLite),
   `docker-compose.valkey-postgres.example.yml` (app + PostgreSQL + Valkey),
   `docker-compose.full.example.yml` (app + PostgreSQL + Valkey + ZerrKit
   Logger), and `docker-compose.worker.example.yml` (app + PostgreSQL + Valkey +
   a Go Docker node worker). Change the example passwords and tokens before
   using them.
2. The app binds `0.0.0.0` inside the container so Docker can publish the port;
   Compose maps it to the **host's loopback only** and mounts `runtime/` and
   `logs/` for persistence.
3. Authentication is on by default — create the administrator on first launch.
   Keep the Compose loopback binding; login can be disabled in Settings only on
   a trusted network.
   Plugin processes started from the UI run inside the container and cannot
   control the host OS. With `/var/run/docker.sock` mounted, the Docker Toolkit
   manages the host daemon (root-equivalent access to the host), so keep the
   published port on a trusted network.

Full guides are in [`docs/README.md`](docs/README.md).

## Roadmap

Planned directions for the toolkit (not yet available):

- **AI assistant** — in-panel help for setup, diagnosis and plugin configuration.
- **File toolkit** — browse, organize and convert files (e.g. format conversion)
  from the panel.
- **Developer toolkit** — utilities for developers: logs, generators, env/secret
  helpers and repo shortcuts.
- **Backup toolkit** — scheduled and manual backups of host files, databases and
  plugin state, with restore and retention rules.
- **Multi-host Docker deployment** — register remote Docker hosts from one
  panel. Each node runs a signed Go worker that deploys Compose projects;
  Docker Toolkit and Reverse Proxy Toolkit can target a node. Nodes are Docker
  hosts, not extra panels: host services and PIDs stay on the panel host. The
  deployment details are in the workspace `multinode.md`.
- **Core Linux system management** — services, packages, logs and system
  settings on Linux hosts.

## Support the creator

- Star the project: <https://github.com/Zerrtika/ZerrKit>
- Tip me plz :3 [Ko-fi](https://ko-fi.com/zerrtika)

| Crypto | Address |
| :---: | :---: |
| BTC | bc1qu3rzhwv9cmjwnwzvtfha53lkp4euelr6smnqns |
| ETH | 0x6D6102e7182f3a88C9F06825FdAE3528Fd28Adf3 |
| LTC | ltc1qymx5ke9yw8jk4nkhh375lzmgt9pr6638s4duys |
| TRX | TGnjQswh6xAFPc97FXvf11E9sZsY94S9UG |
| SOL | GPXuRM3aM3st3r27LdGosX7wKhceSHNNchQK2HmD15Rf |

## Credits

- [Sanic](https://sanic.dev/) — async web framework.
- Python standard library — SQLite, subprocess and process control.
- [loguru](https://github.com/Delgan/loguru) — file and console logging.
- [redis-py](https://github.com/redis/redis-py), [psycopg 3](https://www.psycopg.org/psycopg3/)
  and [PyMySQL](https://github.com/PyMySQL/PyMySQL) — optional Redis/Valkey,
  PostgreSQL and MySQL clients, installed from `requirements.txt`.
- [daisyUI 5](https://daisyui.com/) — UI component styles (vendored, no CDN).
- [Tailwind CSS](https://tailwindcss.com/) — utility classes (vendored browser build).
- [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) — bundled UI font.
