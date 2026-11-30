"""Service registry and process control for ZerrKit - Power User Toolkit.

Only enabled plugins in the SQLite registry can be controlled. HTTP input never
becomes a command: handlers pass a key that is resolved to a DB-backed spec here.
"""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

try:
    from . import db, host, plugins
    from .paths import app_root
except ImportError:  # when control_panel/ is on sys.path (python control_panel/app.py)
    import db
    import host
    import plugins
    from paths import app_root

ROOT = app_root()
RUNTIME_DIR = ROOT / "runtime"
LOG_DIR = RUNTIME_DIR / "logs"
WINDOWS = host.IS_WINDOWS


@dataclass(frozen=True)
class ServiceSpec:
    key: str
    name: str
    description: str
    rel_dir: str
    command: tuple[str, ...]
    port: int
    host: str = "127.0.0.1"
    launcher: str = ""
    start_timeout: float = 12.0
    missing_requirements: tuple[str, ...] = ()

    @property
    def directory(self) -> Path:
        return plugins.plugin_directory(self.rel_dir)

    @property
    def log_file(self) -> Path:
        return LOG_DIR / f"{self.key}.log"

    @property
    def address(self) -> str:
        if not self.host or not self.port:
            return "not configured"
        return f"{self.host}:{self.port}"


def _spec_from_plugin(row: dict[str, Any]) -> ServiceSpec:
    """Build a spec from a DB row; the command is never taken from HTTP input."""
    directory = plugins.plugin_directory(str(row["rel_dir"]))
    launcher = str(plugins.platform_entry(row).get("launcher") or "")
    try:
        command = plugins.launcher_command(row, directory)
    except plugins.PluginError as exc:
        # Keep the plugin visible; Start will report the misconfiguration.
        logger.warning("No usable launcher for {}: {}", row["key"], exc)
        command = ()
    return ServiceSpec(
        key=row["key"],
        name=row["name"],
        description=row["description"],
        rel_dir=row["rel_dir"],
        command=command,
        port=row["port"],
        host=row["host"],
        launcher=launcher,
        start_timeout=row["start_timeout"],
        missing_requirements=tuple(plugins.missing_requirements(row)),
    )


def registered_services() -> tuple[ServiceSpec, ...]:
    """Enabled, host-compatible service plugins become controllable services."""
    specs: list[ServiceSpec] = []
    for row in plugins.all_plugins():
        if not row["enabled"]:
            continue
        if not plugins.is_compatible(row):
            continue
        if row.get("plugin_type", "service") != "service":
            continue
        specs.append(_spec_from_plugin(row))
    return tuple(specs)


SERVICE_BY_KEY: dict[str, ServiceSpec] = {}
_registry_lock = threading.Lock()


def refresh_registry() -> dict[str, ServiceSpec]:
    """Refresh the key lookup from the DB. Always called before resolving a key.

    Returns a private snapshot: callers (e.g. ``statuses``) iterate over it while
    other request threads may refresh the registry at the same time.
    """
    global SERVICE_BY_KEY
    registry = {spec.key: spec for spec in registered_services()}
    with _registry_lock:
        SERVICE_BY_KEY = registry
    return registry


def get_service(key: str) -> ServiceSpec | None:
    return refresh_registry().get(key)


refresh_registry()


# --- process inspection --------------------------------------------------------

_NETSTAT_LINE = re.compile(
    r"^\s*TCP\s+\S+:(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$", re.IGNORECASE
)


def listening_pids() -> dict[int, int]:
    """Map listening TCP port -> owning PID (Windows). Empty elsewhere."""
    if not WINDOWS:
        return {}
    try:
        result = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            **host.hidden_process_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    found: dict[int, int] = {}
    for line in result.stdout.splitlines():
        match = _NETSTAT_LINE.match(line)
        if match:
            found[int(match.group(1))] = int(match.group(2))
    return found


def _process_name(pid: int) -> str:
    """Best-effort process name for a PID, used in conflict messages."""
    if not WINDOWS:
        return "unknown process"
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            **host.hidden_process_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown process"
    for line in result.stdout.splitlines():
        name = line.split('","')[0].strip('"').strip()
        if name and "INFO:" not in name:
            return name
    return "unknown process"


def _port_open(port: int) -> bool:
    """Non-Windows fallback; on Windows status comes from netstat (no traffic)."""
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _is_running(spec: ServiceSpec, listeners: dict[int, int] | None = None) -> bool:
    if not spec.host or not spec.port:
        return False
    if WINDOWS:
        listeners = listening_pids() if listeners is None else listeners
        return spec.port in listeners
    return _port_open(spec.port)


def _launcher_pids(spec: ServiceSpec) -> list[int]:
    """Find cmd.exe wrappers left behind by a .bat launcher (Windows)."""
    if not WINDOWS:
        return []
    launcher = spec.launcher
    looks_like_path = (
        "/" in launcher or "\\" in launcher
        or launcher.lower().endswith((".bat", ".cmd", ".sh", ".py", ".exe", ".bin"))
    )
    if launcher and not looks_like_path:
        # A bare command is not launched through cmd.exe.
        return []
    launcher = str(spec.directory / launcher) if launcher else ""
    needle = launcher.replace("'", "''")
    script = (
        f"$needle = '{needle}'; "
        "Get-CimInstance Win32_Process -Filter \"Name='cmd.exe'\" | "
        "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($needle) } | "
        "ForEach-Object { $_.ProcessId }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            **host.hidden_process_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [int(word) for word in result.stdout.split() if word.isdigit()]


def _kill_tree(pid: int) -> None:
    """Terminate a process and its children."""
    if WINDOWS:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            **host.hidden_process_kwargs(),
        )
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass


def _wait_stopped(spec: ServiceSpec, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _is_running(spec):
            return True
        time.sleep(0.2)
    return not _is_running(spec)


# --- public operations ---------------------------------------------------------

def statuses() -> list[dict]:
    """Return a JSON-friendly snapshot of every enabled plugin service."""
    listeners = listening_pids()
    snapshot: list[dict] = []
    for spec in refresh_registry().values():
        running = _is_running(spec, listeners)
        entry = db.get_state(spec.key)
        snapshot.append(
            {
                "key": spec.key,
                "name": spec.name,
                "description": spec.description,
                "directory": spec.rel_dir,
                "launcher": spec.launcher,
                "host": spec.host,
                "address": spec.address,
                "port": spec.port,
                "running": running,
                "pid": listeners.get(spec.port),
                "started_at": entry.get("started_at") if running else None,
                "log_url": f"/logs/{spec.key}",
            }
        )
    return snapshot


def status(key: str) -> dict | None:
    for item in statuses():
        if item["key"] == key:
            return item
    return None


def process_pids(spec: ServiceSpec, listeners: dict[int, int] | None = None) -> list[int]:
    """PIDs related to a service: port owner, recorded launcher and wrappers."""
    pids: set[int] = set()
    listeners = listening_pids() if listeners is None else listeners
    owner = listeners.get(spec.port)
    if owner:
        pids.add(owner)
    recorded = db.get_state(spec.key).get("pgid")
    if isinstance(recorded, int):
        pids.add(recorded)
    pids.update(_launcher_pids(spec))
    return sorted(pids)


def start(spec: ServiceSpec) -> tuple[bool, str]:
    logger.info("Start requested for {}", spec.key)
    current = status(spec.key)
    if current and current["running"]:
        return False, f"Already running (PID {current['pid']})."
    if not spec.directory.is_dir():
        return False, f"Missing service directory: {spec.rel_dir}"
    if spec.missing_requirements:
        return False, (
            "Missing host requirement(s): " + ", ".join(spec.missing_requirements) + "."
        )
    if not spec.command:
        return False, f"No launcher configured for this host; see {spec.rel_dir}/plugin.json."
    if not spec.host or not spec.port:
        return False, (
            "Service is not configured: set source_host and source_port on the "
            "Configure page before starting."
        )

    # A stale or foreign process can still hold the port between the status
    # check above and the launch; run.bat would refuse to start in that case.
    owner = listening_pids().get(spec.port)
    if owner:
        return False, (
            f"Port {spec.port} is in use by {_process_name(owner)} "
            f"(PID {owner}); stop it first."
        )

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # Refresh the small config file the launcher reads (listen + forward addresses).
    plugins.write_runtime_config(spec.key)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    options: dict = {
        "cwd": str(spec.directory),
        "stdin": subprocess.DEVNULL,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
    }
    if WINDOWS:
        # Give the service its own hidden console instead of inheriting the
        # panel's: closing the panel then sends no CTRL_CLOSE_EVENT to it.
        # DETACHED_PROCESS must NOT be used here — cmd.exe running run.bat
        # hangs without any console and never starts the service.
        options["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        options["start_new_session"] = True

    with spec.log_file.open("a", encoding="utf-8", errors="replace") as log:
        log.write(f"\n===== start requested {stamp} =====\n")
        log.flush()
        try:
            proc = subprocess.Popen(
                spec.command, stdout=log, **options
            )
        except OSError as exc:
            logger.error("Could not launch {}: {}", spec.key, exc)
            return False, f"Could not launch: {exc}"

    deadline = time.monotonic() + spec.start_timeout
    while time.monotonic() < deadline:
        if _is_running(spec):
            db.set_state(
                spec.key,
                proc.pid,
                datetime.now().isoformat(timespec="seconds"),
            )
            logger.info("{} started: launcher PID {}, port {}", spec.key, proc.pid, spec.port)
            return True, f"Started (launcher PID {proc.pid}); port {spec.port} is listening."
        if proc.poll() is not None:
            return False, f"Launcher exited with code {proc.returncode}; see log."
        time.sleep(0.25)
    # Don't leave a launcher hanging at a batch-file prompt (e.g. run.bat's
    # "Press any key" after a port conflict), and never report this as success.
    if proc.poll() is None:
        _kill_tree(proc.pid)
    return (
        False,
        f"Launcher stopped before port {spec.port} listened; see log.",
    )


def stop(spec: ServiceSpec) -> tuple[bool, str]:
    current = status(spec.key)
    pgid = db.get_state(spec.key).get("pgid")
    launchers = _launcher_pids(spec)

    if not current or not current["running"]:
        for pid in launchers:
            _kill_tree(pid)
        db.clear_state(spec.key)
        return True, "Already stopped."

    # Windows services are detached, so they share no console with us and a
    # Ctrl+Break signal cannot reach them; terminate their process trees.
    # POSIX services are in their own session, so SIGTERM to the group still
    # gives them a chance to shut down cleanly.
    if not WINDOWS and isinstance(pgid, int):
        try:
            os.killpg(pgid, signal.SIGTERM)
            _wait_stopped(spec, 5.0)
        except (ProcessLookupError, PermissionError):
            pass

    if _is_running(spec):
        listeners = listening_pids()
        pid = listeners.get(spec.port)
        if pid:
            _kill_tree(pid)
    for pid in launchers:
        _kill_tree(pid)

    db.clear_state(spec.key)
    if _is_running(spec):
        logger.error("Could not stop the process on port {} for {}", spec.port, spec.key)
        return False, f"Could not stop the process on port {spec.port}; see log."
    logger.info("{} stopped", spec.key)
    return True, "Stopped."


def restart(spec: ServiceSpec) -> tuple[bool, str]:
    logger.info("Restart requested for {}", spec.key)
    ok, message = stop(spec)
    if _is_running(spec):
        return False, message
    time.sleep(0.5)
    started, start_message = start(spec)
    return started, f"{message} {start_message}".strip()


_TAIL_CHUNK = 8192


def _decode_tail(raw: bytes) -> str:
    """Match Path.read_text()'s UTF-8 + universal-newline handling."""
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _read_tail(path: Path, count: int) -> tuple[str, int]:
    """Return ``(tail_text, total_lines)`` by scanning backwards from EOF.

    Reads in bounded chunks and retains only the last ``count`` lines, so a large
    log is never decoded into one big string. The retained tail starts after a
    line break, which is always a safe place to decode. Counting the exact total
    still walks the file, but in bounded chunks instead of one big read.
    """
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        if not position:
            return "", 0
        total_breaks = 0
        raw = b""
        collecting = True
        newer_starts_lf = False
        while position > 0:
            chunk_size = min(_TAIL_CHUNK, position)
            position -= chunk_size
            handle.seek(position)
            chunk = handle.read(chunk_size)
            total_breaks += (
                chunk.count(b"\n") + chunk.count(b"\r") - chunk.count(b"\r\n")
            )
            # A CRLF split across two chunks is counted twice above; it is one
            # line break, so subtract the duplicate.
            if chunk.endswith(b"\r") and newer_starts_lf:
                total_breaks -= 1
            newer_starts_lf = chunk.startswith(b"\n")
            if collecting:
                raw = chunk + raw
                breaks = raw.count(b"\n") + raw.count(b"\r") - raw.count(b"\r\n")
                if count > 0 and breaks > count:
                    # Drop the oldest (possibly partial) line; keep a line boundary.
                    text = _decode_tail(raw)
                    text = text[text.find("\n") + 1:]
                    collecting = False
    if collecting:
        text = _decode_tail(raw)
    total = total_breaks + (0 if text.endswith("\n") else 1)
    return text, total


def read_log(
    spec: ServiceSpec, lines: int | None = None, limit: int | None = None
) -> tuple[str, bool]:
    """Return ``(text, truncated)`` for a service log.

    ``lines`` keeps only the last N lines, ``limit`` only the last N bytes.
    With neither set the whole file is returned (used for downloads).
    """
    truncated = False
    try:
        if lines and lines > 0:
            tail, total = _read_tail(spec.log_file, lines)
            text = "".join(tail.splitlines(keepends=True)[-lines:])
            truncated = total > lines
        else:
            text = spec.log_file.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return "(no log yet — start the service to create one)", False
    if limit and limit > 0 and len(text) > limit:
        text = text[-limit:]
        truncated = True
    return text, truncated


def clear_log(spec: ServiceSpec) -> None:
    """Empty the service log file, creating it if needed."""
    spec.log_file.parent.mkdir(parents=True, exist_ok=True)
    spec.log_file.write_text("", encoding="utf-8")
