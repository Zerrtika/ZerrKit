"""In-process scheduler for registered jobs.

Jobs are stored in SQLite (see ``db.py``) and run by one daemon thread while the
web server is up. A job never contains a command or a path: its ``job_type`` is
resolved against a registry of built-in handlers and trusted plugin page
modules, and its JSON config is passed to that handler as a plain dict. The UI
shows the latest run timestamp/result per job and keeps a bounded run log with
the output of every execution.

Plugins advertise job types by defining ``SCHEDULER_JOBS`` in ``pages.py``; no
manifest change is needed, exactly like the optional ``nav_status`` hook.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import traceback
from datetime import datetime
from typing import Any, Callable

from loguru import logger

try:
    from . import cache, db, nodes, plugins, services
except ImportError:  # when control_panel/ is on sys.path
    import cache
    import db
    import nodes
    import plugins
    import services

TICK_SECONDS = 5
KEEP_RUNS = 100
TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
TRANSPORT_KEY = "scheduler_transport"
TRANSPORT_ENV = "ZKIT_SCHEDULER_TRANSPORT"
TRANSPORTS = ("local", "stream", "worker")

INTERVAL_OPTIONS: tuple[tuple[int, str], ...] = (
    (60, "Every minute"),
    (180, "Every 3 minutes"),
    (300, "Every 5 minutes"),
    (600, "Every 10 minutes"),
    (900, "Every 15 minutes"),
    (1800, "Every 30 minutes"),
    (3600, "Every hour"),
    (10800, "Every 3 hours"),
    (21600, "Every 6 hours"),
    (43200, "Every 12 hours"),
    (86400, "Every 24 hours"),
)

BUILTIN_JOB_TYPES: dict[str, dict[str, Any]] = {
    "service_action": {
        "label": "Service action",
        "description": "Start, stop or restart a registered host service.",
        "handler": None,  # resolved directly below
        "plugin_key": "",
        "default_config": {"service_key": "", "action": "restart"},
    },
    "docker_deploy": {
        "label": "Deploy container to Docker node",
        "description": "Deploy or manage one container on a registered remote Docker host.",
        "handler": None,  # resolved directly below
        "plugin_key": "",
        "default_config": {
            "node": "", "name": "", "image": "", "action": "deploy",
            "ports": [], "env_vars": {},
        },
    },
    "compose_deploy": {
        "label": "Deploy Compose project to Docker node (advanced)",
        "description": "Run a fixed Compose action on a registered remote Docker host.",
        "handler": None,  # resolved directly below
        "plugin_key": "",
        "default_config": {
            "node": "", "project": "", "action": "up", "compose": "", "env": "",
        },
    },
}

_lock = threading.RLock()
_stop_event = threading.Event()
_thread: threading.Thread | None = None
_consumer: threading.Thread | None = None
_consumer_stop = threading.Event()
_running: set[int] = set()


def transport() -> str:
    """local threads, Redis Streams with a local consumer, or worker-only."""
    value = (os.environ.get(TRANSPORT_ENV, "").strip().lower()
             or str(db.get_setting(TRANSPORT_KEY, "local") or "local").strip().lower())
    return value if value in TRANSPORTS else "local"


def should_run_in_panel() -> bool:
    """Dedicated worker mode leaves all job execution to the worker process."""
    return transport() != "worker"


def transport_status() -> dict[str, Any]:
    mode = transport()
    return {
        "transport": mode,
        "stream_available": cache.stream_available(),
        "worker_only": mode == "worker",
    }


# --- small helpers ---------------------------------------------------------------

def _now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _parse_time(text: str) -> float:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _future_text(seconds: int) -> str:
    return datetime.fromtimestamp(time.time() + seconds).isoformat(timespec="seconds")


def interval_options() -> list[tuple[int, str]]:
    """Allowed interval choices for the job form."""
    return [(value, label) for value, label in INTERVAL_OPTIONS]


def format_interval(seconds: int) -> str:
    """Human label for an interval, falling back to a generic one."""
    for value, label in INTERVAL_OPTIONS:
        if value == seconds:
            return label
    if seconds < 3600:
        return f"Every {seconds} seconds"
    hours = seconds / 3600
    return f"Every {hours:g} hours"


def _decode(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


# --- job type registry -----------------------------------------------------------

def _service_action(config: dict[str, Any]) -> dict[str, Any]:
    key = str(config.get("service_key") or "").strip()
    action = str(config.get("action") or "restart").strip().lower()
    spec = services.get_service(key)
    if spec is None:
        return {"ok": False, "message": f"Unknown service '{key}'.", "lines": []}
    handler = {"start": services.start, "stop": services.stop, "restart": services.restart}.get(action)
    if handler is None:
        return {"ok": False, "message": f"Unknown action '{action}'.", "lines": []}
    ok, message = handler(spec)
    return {"ok": ok, "message": message, "lines": [message]}


def _node_result(result: dict[str, Any]) -> dict[str, Any]:
    message = str(result.get("message") or "")
    return {
        "ok": bool(result.get("ok")),
        "message": message,
        "lines": [message] + str(result.get("output") or "").splitlines()[-20:],
    }


def _docker_deploy(config: dict[str, Any]) -> dict[str, Any]:
    """Deploy or manage ONE container on a registered Docker node."""
    node = str(config.get("node") or "").strip().lower()
    if not nodes.find_node(node):
        return {"ok": False, "message": f"Unknown or disabled Docker node '{node}'.", "lines": []}
    ports = config.get("ports")
    env_vars = config.get("env_vars")
    result = nodes.container_action(
        node,
        str(config.get("action") or "deploy"),
        str(config.get("name") or ""),
        image=str(config.get("image") or ""),
        ports=[str(item) for item in ports] if isinstance(ports, list) else [],
        env_vars={str(k): str(v) for k, v in env_vars.items()} if isinstance(env_vars, dict) else {},
        volumes=[str(item) for item in config.get("volumes", [])] if isinstance(config.get("volumes"), list) else [],
        network=str(config.get("network") or ""),
        restart=str(config.get("restart") or "unless-stopped"),
    )
    return _node_result(result)


def _compose_deploy(config: dict[str, Any]) -> dict[str, Any]:
    """Advanced mode: run a fixed Compose action on a registered Docker node."""
    node = str(config.get("node") or "").strip().lower()
    if not nodes.find_node(node):
        return {"ok": False, "message": f"Unknown or disabled Docker node '{node}'.", "lines": []}
    result = nodes.compose_action(
        node,
        str(config.get("action") or "up"),
        str(config.get("project") or ""),
        compose=str(config.get("compose") or ""),
        env=str(config.get("env") or ""),
    )
    return _node_result(result)


def available_job_types() -> dict[str, dict[str, Any]]:
    """Built-in types plus types exported by enabled plugins with pages."""
    types: dict[str, dict[str, Any]] = {
        name: dict(info) for name, info in BUILTIN_JOB_TYPES.items()
    }
    keys: list[str] = []
    for page in plugins.plugin_pages():
        if page["key"] not in keys:
            keys.append(page["key"])
    for key in keys:
        try:
            module = plugins.load_page_module(key)
        except Exception:
            logger.exception("Could not inspect scheduler job types from plugin {}", key)
            continue
        declared = getattr(module, "SCHEDULER_JOBS", None)
        if not isinstance(declared, dict):
            continue
        for name, info in declared.items():
            if not isinstance(name, str) or not TYPE_RE.match(name) or not isinstance(info, dict):
                continue
            handler = info.get("handler")
            if not isinstance(handler, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", handler):
                continue
            types[name] = {
                "label": str(info.get("label") or name),
                "description": str(info.get("description") or ""),
                "handler": handler,
                "plugin_key": key,
                "default_config": info.get("default_config") if isinstance(info.get("default_config"), dict) else {},
            }
    return types


def _handler_for(job_type: str) -> Callable[[dict[str, Any]], Any]:
    info = available_job_types().get(job_type)
    if info is None:
        raise ValueError(f"Unknown job type '{job_type}'.")
    if info.get("plugin_key") == "" and info.get("handler") is None:
        return {
            "docker_deploy": _docker_deploy,
            "compose_deploy": _compose_deploy,
        }.get(job_type, _service_action)
    module = plugins.load_page_module(str(info["plugin_key"]))
    handler = getattr(module, str(info["handler"]), None)
    if not callable(handler):
        raise ValueError(f"Job handler '{info['handler']}' is missing from {info['plugin_key']}.")
    return handler


# --- validation and CRUD ---------------------------------------------------------

def validate_job(
    name: str, job_type: str, interval: Any, config: Any
) -> dict[str, Any]:
    """Validate form values and return the columns to store."""
    clean_name = str(name or "").strip()
    if not 1 <= len(clean_name) <= 80:
        raise ValueError("Name must be between 1 and 80 characters.")
    if job_type not in available_job_types():
        raise ValueError("Choose a known job type.")
    try:
        seconds = int(interval)
    except (TypeError, ValueError) as exc:
        raise ValueError("Interval must be a number of seconds.") from exc
    if not 60 <= seconds <= 604800:
        raise ValueError("Interval must be between 1 minute and 7 days.")
    if isinstance(config, str):
        try:
            config = json.loads(config) if config.strip() else {}
        except ValueError as exc:
            raise ValueError(f"Config is not valid JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError("Config must be a JSON object.")
    if job_type == "service_action":
        service_key = str(config.get("service_key") or "").strip()
        if services.get_service(service_key) is None:
            raise ValueError("Choose a registered service for service_key.")
        if str(config.get("action") or "") not in {"start", "stop", "restart"}:
            raise ValueError("action must be start, stop or restart.")
    if job_type in {"docker_deploy", "compose_deploy"}:
        node = str(config.get("node") or "").strip().lower()
        if not nodes.find_node(node):
            raise ValueError("Choose a registered Docker node.")
        if job_type == "docker_deploy":
            if not nodes.CONTAINER_RE.fullmatch(str(config.get("name") or "").strip().lower()):
                raise ValueError("name must be 1-64 lowercase letters, digits, dash or underscore.")
            action = str(config.get("action") or "deploy")
            if action not in nodes.CONTAINER_ACTIONS:
                raise ValueError("action must be a fixed container action.")
            if action == "deploy" and not nodes.IMAGE_RE.fullmatch(str(config.get("image") or "")):
                raise ValueError("Enter a valid container image for deploy.")
        else:
            if not nodes.PROJECT_RE.fullmatch(str(config.get("project") or "").strip().lower()):
                raise ValueError("project must be 1-64 lowercase letters, digits, dash or underscore.")
            if str(config.get("action") or "up") not in nodes.COMPOSE_ACTIONS:
                raise ValueError("action must be a fixed Docker Compose action.")
    return {
        "name": clean_name,
        "job_type": job_type,
        "interval_seconds": seconds,
        "config": json.dumps(config, sort_keys=True),
    }


def create_job(values: dict[str, Any]) -> int:
    """Insert a new job with its first run scheduled one interval away."""
    db.init_db()
    row = {
        **values,
        "enabled": int(bool(values.get("enabled", True))),
        "next_run_at": _future_text(int(values["interval_seconds"])),
        "created_at": _now_text(),
    }
    return db.insert_scheduled_job(row)


def update_job(job_id: int, values: dict[str, Any]) -> None:
    """Save a job and restart its countdown so an interval change takes effect."""
    if db.get_scheduled_job(job_id) is None:
        raise ValueError("Job not found.")
    db.update_scheduled_job(job_id, {
        **values,
        "next_run_at": _future_text(int(values["interval_seconds"])),
    })


def set_enabled(job_id: int, enabled: bool) -> None:
    job = db.get_scheduled_job(job_id)
    if job is None:
        raise ValueError("Job not found.")
    changes: dict[str, Any] = {"enabled": int(enabled)}
    if enabled and not job["next_run_at"]:
        changes["next_run_at"] = _future_text(int(job["interval_seconds"]))
    db.update_scheduled_job(job_id, changes)


def ensure_job(
    *, job_type: str, name: str, interval_seconds: int, config: dict[str, Any], owner: str
) -> int:
    """Create or update the single job a plugin manages, preserving enabled state."""
    values = validate_job(name, job_type, interval_seconds, config)
    for job in db.list_scheduled_jobs():
        if job["job_type"] != job_type:
            continue
        if _decode(job["config"]).get("managed_by") != owner:
            continue
        db.update_scheduled_job(job["id"], {
            **values,
            "next_run_at": _future_text(interval_seconds),
        })
        return int(job["id"])
    return create_job({**values, "enabled": True})


def find_managed_job(*, job_type: str, owner: str) -> dict[str, Any] | None:
    for job in db.list_scheduled_jobs():
        if job["job_type"] == job_type and _decode(job["config"]).get("managed_by") == owner:
            return job
    return None


# --- execution -------------------------------------------------------------------

def _normalize_result(result: Any) -> tuple[bool, str, str]:
    if isinstance(result, dict):
        ok = bool(result.get("ok", True))
        message = str(result.get("message") or "")[:500]
        lines = result.get("lines")
        if lines is None:
            lines = result.get("output")
        if lines is None:
            try:
                lines = json.dumps(result, indent=2, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                lines = str(result)
        if isinstance(lines, (list, tuple)):
            output = "\n".join(str(item) for item in lines)
        else:
            output = str(lines)
    else:
        ok, message, output = True, "", str(result)
    return ok, message, output[:db.MAX_JOB_OUTPUT]


def _execute(job_id: int, run_id: int | None = None) -> None:
    started = _now_text()
    if run_id is None:
        run_id = db.insert_job_run(job_id, started)
    ok, message, output = True, "", ""
    try:
        job = db.get_scheduled_job(job_id)
        if job is None:
            raise ValueError("Job was deleted before it ran.")
        handler = _handler_for(str(job["job_type"]))
        result = handler(_decode(job["config"]))
        ok, message, output = _normalize_result(result)
        logger.info("Scheduled job {} ({}) finished: {}", job["name"], job["job_type"], "ok" if ok else "failed")
    except Exception as exc:
        ok = False
        message = f"{type(exc).__name__}: {exc}"[:500]
        output = traceback.format_exc(limit=6)[:db.MAX_JOB_OUTPUT]
        logger.warning("Scheduled job {} failed: {}", job_id, message)
    finally:
        db.update_job_run(
            run_id, _now_text(), "success" if ok else "failed", message, output
        )
        db.update_scheduled_job(job_id, {
            "last_run_at": started,
            "last_result": "success" if ok else "failed",
            "last_message": message,
        })
        db.prune_job_runs(job_id, KEEP_RUNS)
        with _lock:
            _running.discard(job_id)


def _execute_local(job_id: int, run_id: int | None = None) -> bool:
    """Start a job in this process; False when it is already running here."""
    with _lock:
        if job_id in _running:
            return False
        _running.add(job_id)
    thread = threading.Thread(
        target=_execute, args=(job_id, run_id), name=f"zbc-job-{job_id}", daemon=True
    )
    thread.start()
    return True


def _enqueue(job_id: int) -> bool:
    """Publish a fixed job id to the selected transport (never a command)."""
    mode = transport()
    if mode in {"stream", "worker"} and cache.stream_available():
        job = db.get_scheduled_job(job_id)
        config = _decode(job["config"]) if job else {}
        node = str(
            config.get("node") or db.get_setting("default_node", "local") or "local"
        ).strip().lower()
        try:
            run_id = db.insert_job_run(job_id, _now_text())
        except Exception:
            run_id = None
        fields = {
            "job_id": str(job_id),
            "run_id": str(run_id or 0),
            "node_id": node,
            "action": str(config.get("action") or "noop")[:60],
            "config": json.dumps(config, ensure_ascii=False)[:db.MAX_JOB_OUTPUT],
        }
        if cache.stream_add(job_id, fields=fields):
            return True
        logger.warning("Redis Streams unavailable; running job {} locally", job_id)
        return _execute_local(job_id, run_id)
    return _execute_local(job_id)


def _consume() -> None:
    """Consumer group loop: one worker handles each queued job id."""
    consumer = f"zbc-{os.getpid()}"
    if not cache.stream_setup():
        logger.warning("Redis Streams consumer could not start; jobs run locally")
        return
    while not _consumer_stop.wait(0.25):
        for message_id, fields in cache.stream_read(consumer, count=5, block_ms=500):
            try:
                job_id = int(fields.get("job_id", ""))
            except (TypeError, ValueError):
                job_id = 0
            if job_id:
                _execute_local(job_id)
            cache.stream_ack(message_id)


def run_now(job_id: int) -> bool:
    """Manually queue a job; the result is recorded in its run log."""
    db.init_db()
    if db.get_scheduled_job(job_id) is None:
        raise ValueError("Job not found.")
    return _enqueue(job_id)


def run_log(job_id: int, limit: int = 50) -> dict[str, Any]:
    runs = db.list_job_runs(job_id, limit)
    return {"ok": True, "job_id": job_id, "runs": runs}


# --- loop and lifecycle ----------------------------------------------------------

def _dispatch_due() -> None:
    now = time.time()
    for job in db.list_scheduled_jobs():
        if not job["enabled"]:
            continue
        interval = max(60, int(job["interval_seconds"]))
        due = _parse_time(str(job["next_run_at"]))
        if not due:
            db.update_scheduled_job(job["id"], {"next_run_at": _future_text(interval)})
            continue
        if due > now:
            continue
        # Advance before launching so a slow job cannot run twice in one tick.
        db.update_scheduled_job(job["id"], {"next_run_at": _future_text(interval)})
        _enqueue(int(job["id"]))


def _loop() -> None:
    while not _stop_event.wait(TICK_SECONDS):
        try:
            _dispatch_due()
        except Exception:
            logger.exception("Scheduler tick failed")


def start() -> None:
    """Start dispatch (and an optional stream consumer) once per process."""
    global _thread, _consumer
    db.init_db()
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop_event.clear()
        _consumer_stop.clear()
        _thread = threading.Thread(target=_loop, name="zbc-scheduler", daemon=True)
        _thread.start()
        if transport() in {"stream", "worker"} and cache.stream_available():
            _consumer = threading.Thread(
                target=_consume, name="zbc-job-consumer", daemon=True
            )
            _consumer.start()
    logger.info("Scheduler started (tick {}s, transport {})", TICK_SECONDS, transport())


def start_consumer_only() -> None:
    """Dedicated worker: consume queued job ids without dispatching locally."""
    global _consumer
    db.init_db()
    if not cache.stream_available():
        raise RuntimeError(
            "Redis/Valkey is required for worker mode (enable it in Settings "
            "or set ZKIT_CACHE_ENABLED=1 and ZKIT_CACHE_URL)."
        )
    with _lock:
        if _consumer is not None and _consumer.is_alive():
            return
        _consumer_stop.clear()
        _consumer = threading.Thread(
            target=_consume, name="zbc-job-consumer", daemon=True
        )
        _consumer.start()
    logger.info("Job worker started (consumer group {})", cache.JOB_GROUP)


def stop() -> None:
    """Stop dispatch; in-flight job threads finish and record their result."""
    global _thread, _consumer
    with _lock:
        thread, consumer = _thread, _consumer
        _thread, _consumer = None, None
    _stop_event.set()
    _consumer_stop.set()
    if thread is not None and thread.is_alive():
        thread.join(timeout=5)
    if consumer is not None and consumer.is_alive():
        consumer.join(timeout=3)
    logger.info("Scheduler stopped")
