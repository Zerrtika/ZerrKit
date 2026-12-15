# ZerrKit - Power User Toolkit

A local web control panel for host services and marketplace plugins, built with
**Sanic** and **loguru**. It shows service statuses, starts/stops/restarts
services, enables and configures plugins, and ships a console TUI plus a Tkinter
GUI in the standalone builds.

> **Security:** authentication is **enabled by default** with a first-run setup
> flow; it can be disabled in Settings on a trusted network. On a normal host the
> app binds to `127.0.0.1`. Inside the container it binds to `0.0.0.0` so Docker
> port publishing works — always publish to the host's loopback address
> (`127.0.0.1:8765:8765`) and never expose the port on an untrusted network.

## Quick start

```bash
docker run -d \
  --name zerrkit \
  --restart unless-stopped \
  -p 127.0.0.1:8765:8765 \
  -v zerrkit-runtime:/app/runtime \
  -v zerrkit-logs:/app/logs \
  -v /var/run/docker.sock:/var/run/docker.sock \
  zerrtika/zerrkit:latest
```

Mounting the Docker socket lets the Docker Toolkit manage the host daemon. It
also grants **root-equivalent access to the host** — keep authentication
enabled (it is on by default) and keep the published port on a trusted network.
Omit the socket mount if you do not use the Docker plugins.

Open <http://127.0.0.1:8765>. The container publishes port **8765** and includes
a healthcheck on `/health`.

### CLI only: no TUI and no GUI

Unlike the desktop executable, the image has **no console TUI and no desktop
GUI**. Its entry point runs the Sanic web server directly as a CLI process and
binds to `0.0.0.0` inside the container so Docker port publishing works. Flags
passed to `docker run` (or Compose `command:`) are forwarded to the server:

```bash
docker run --rm -p 127.0.0.1:9000:9000 zerrtika/zerrkit:latest --port 9000
docker run --rm -p 127.0.0.1:8765:8765 zerrtika/zerrkit:latest --verbose
```

`--gui`, `--tui` and `--interactive` are rejected with a clear error instead of
starting an interface that could not be reached inside a container. `--server`
is accepted and ignored for compatibility with the standalone executable.

### Docker Compose

```yaml
services:
  zerrkit:
    image: zerrtika/zerrkit:0.1.2
    container_name: zerrkit
    restart: unless-stopped
    ports:
      - "127.0.0.1:8765:8765"
    volumes:
      - ./runtime:/app/runtime
      - ./logs:/app/logs
      - /var/run/docker.sock:/var/run/docker.sock
```

A complete example is in
[`docker-compose.example.yml`](https://github.com/Zerrtika/ZerrKit/blob/main/docker-compose.example.yml).

## Tags

| Tag | Meaning |
| --- | --- |
| `latest` | Most recent published release (0.1.2) |
| `0.1.2` | Exact release, matching `version.json` in the GitHub repository |
| `0.1.1` | Previous release |
| `0.1.0` | Previous release |
| `0.0.9` | Older release |
| `0.0.7` | Older release |
| `0.0.6` | Older release |

Every tag is built from the matching committed source on GitHub (not from local
working-tree changes), with OCI `org.opencontainers.image.*` metadata labels
(version, revision, source URL, documentation and build time).

## Volumes and persistence

| Container path | Purpose |
| --- | --- |
| `/app/runtime` | PostgreSQL (default when reachable) or SQLite fallback (`control_panel.db`) database, plus service state, plugin runtime data and service logs; select/connect with `ZKIT_DB_*` |
| `/app/logs` | Application logs |
| `/app/plugins` | Installed plugin folders (created on start) |

Mount them to keep state and plugins across rebuilds. The image ships no
plugins; install them from `/plugins/marketplace` or upload an archive at
`/plugins/install`.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `CONTROL_PANEL_PORT` | Bind port when no `--port` is passed (default `8765`) |
| `ZBCP_VERBOSE=1` | Mirror logs to the container console |
| `ZBCP_NO_BROWSER=1` | Do not open a browser (no TUI in the image) |
| `ZBCP_DATA_DIR` | Move the persistent data root |
| `ZBCP_PLUGINS_ROOT` | Point at a plugin repository directory |

The image's `ENTRYPOINT` is `python docker_entrypoint.py`. It always starts the
web server, defaulting to `--host 0.0.0.0 --port 8765`; any extra arguments are
forwarded as CLI flags, for example `--verbose`.

## What is inside

- Homepage widgets for enabled services; start/stop/restart with a confirmation
  step and an on-demand log viewer.
- Plugin pages, the marketplace and the template hook system; host OS detection
  decides which plugins can be installed and enabled.
- `/settings` (bind IP, authentication, CORS, cache, storage, remote Docker
  nodes and sidebar), `/auth/setup` first-run login, `/scheduler`, `/plugins` plus the
  marketplace, plugin pages, `/applog`, `/maintenance`, `/ai` and `/health`.
- A Docker CLI with the Compose plugin is included so the Docker Toolkit can
  use a mounted `/var/run/docker.sock` to manage host containers, Compose
  projects, volumes and networks. An OpenSSH client is included so SSH Toolkit
  can open terminal sessions from the container.
- The published catalog and plugin sources are in the separate
  [zerrkit_plugins](https://github.com/Zerrtika/zerrkit_plugins) repository.

## Links

- Source: <https://github.com/Zerrtika/ZerrKit>
- Issues: <https://github.com/Zerrtika/ZerrKit/issues>
- Documentation: <https://github.com/Zerrtika/ZerrKit/tree/main/docs>
- Plugin marketplace catalog: <https://github.com/Zerrtika/zerrkit_plugins>
- Image: <https://hub.docker.com/r/zerrtika/zerrkit>

## Licence and credits

Maintained by **Zerrtika**. Runtime dependencies: Sanic, loguru, redis-py,
psycopg 3 and PyMySQL. Only approved third-party runtime dependencies are used;
the desktop builds use PyInstaller as
a build-only tool.

