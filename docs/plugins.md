# Plugins

A plugin is a folder `plugins/<key>/` in the sibling `zerrkit_plugins/`
repository, with a `plugin.json` manifest. Installing it registers the folder in
SQLite. There are no built-in plugins: `plugins.ensure_seeded()` only initialises
the DB and runs legacy migrations. `plugins.plugin_directory()` resolves a DB
`rel_dir` safely under the plugin repository root.

## Manifest fields

| Field | Meaning |
| --- | --- |
| `key` | 2–32 lowercase letters/digits/underscores, starting with a letter; unique; folder is `plugins/<key>/` |
| `name`, `description`, `version`, `author` | Display metadata |
| `platforms` | Object keyed by `windows`, `linux`, `macos`; each value `{ "launcher": ..., "requirements": [...] }` |
| `requirements` | Global list of executable names (or `{name, command}` objects) checked on PATH |
| `type` | `service` (controllable homepage widget) or `widget` (dashboard/non-service plugin) |
| `host`, `port` | Listen address for services; dashboard plugins use `port: 0` |
| `start_timeout` | Seconds to wait for the listening port (1–120) |
| `config` | JSON object of plugin-specific settings |
| `show_json_config` | Default `true`; set `false` to hide the raw JSON textarea on Configure |
| `pages` | Plugin-contributed pages (up to 20); entries may declare `live` sections — see [pages.md](pages.md) |
| `hooks` | Template insertion points — see [hooks.md](hooks.md) |

Service plugins need at least one platform with a launcher. Dashboard plugins
may list platforms with an empty `launcher` to advertise where they work.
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
missing `plugin.json`, incompatible OS for service plugins, duplicate keys/ports
and archives over 20 MB (300 entries, 60 MB uncompressed). The archive is
extracted into `plugins/<key>/` and inserted into the DB. Marketplace updates
stop a running service first, then replace the folder and keep the saved
configuration when the new manifest accepts it. The catalog format is described
in [updates.md](updates.md).

- **Enable**: checks OS compatibility and PATH requirements.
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
  refuses to start until the addresses are saved.
- **System Monitor** (`system_monitor`): dashboard plugin with `port: 0`, no
  launcher. It provides pages and the navbar hook; disabling it removes them.
  Its `/processes` page declares `live: "processes"` and its `live_data()`
  handler supplies both the process list and navbar usage to `/api/live`.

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
adds `collect.ps1` and keeps the user's PID, interval and on/off state in
`monitor.json`; the DNS module keeps custom resolvers in `dns_settings.json`.
Readings live in memory (last 60 samples) and reset when a setting changes; the
page draws its own inline SVG graphs, so it needs no JavaScript dependency.

All seven navigable pages declare `group: "Win11GamingToolkit"`, so the core
renders one sidebar dropdown (see [pages.md](pages.md)). Page details are in
[pages.md](pages.md) and [endpoints.md](endpoints.md). Content uses compact
cards (one settings card per row); missing libraries can be installed through a
fixed winget command with a copyable terminal-command alternative. The archive
keeps `plugin.json` at its root plus `pages.py`, its modules, templates and
`collect.ps1`.

## Adding a plugin

Start from the sample at `/plugins/sample.zip`, edit `plugin.json`, keep all
launcher files inside the archive, and upload it. If it declares `pages` or
`hooks`, include `pages.py` and every referenced template.
