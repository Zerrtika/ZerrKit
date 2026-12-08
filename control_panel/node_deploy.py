"""Deploy the ZerrKit Docker worker to a remote node.

Two paths are supported: an automatic one-shot SSH command using a saved SSH
Toolkit connection, and a ready-to-copy ``docker run`` command for manual
installation. No request value becomes a shell command: the remote command is
a fixed template with shell-quoted values, and every SSH argument is built
from a trusted saved connection.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

try:
    from . import plugins
except ImportError:  # when control_panel/ is on sys.path
    import plugins

WORKER_IMAGE = "zerrtika/zerrkit_worker:0.1.1"
WORKER_PORT = 8787
MAX_OUTPUT = 20_000


def panel_url(bind_host: str, port: int) -> str:
    """URL the node can use to report scheduled job results back to the panel."""
    host = str(bind_host or "127.0.0.1").strip()
    if host in {"0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{int(port)}"


def bootstrap_command(node: dict[str, Any], url: str) -> str:
    """A single-line docker run command for installing the worker manually."""
    key = shlex.quote(str(node["key"]))
    token = shlex.quote(str(node["token"]))
    panel = shlex.quote(str(url))
    return (
        "docker run -d --name zerrkit-worker --restart unless-stopped "
        f"-p {WORKER_PORT}:{WORKER_PORT} "
        f"-e ZKIT_WORKER_NODE_KEY={key} "
        f"-e ZKIT_WORKER_TOKEN={token} "
        f"-e ZKIT_WORKER_PANEL_URL={panel} "
        f"-e ZKIT_WORKER_BIND=0.0.0.0:{WORKER_PORT} "
        "-e ZKIT_WORKER_DATA_DIR=/app/runtime "
        "-v /var/run/docker.sock:/var/run/docker.sock "
        "-v zerrkit-worker-data:/app/runtime "
        f"{WORKER_IMAGE}"
    )


def _ssh_core() -> Any | None:
    """The trusted ssh_core module, only when SSH Toolkit is enabled."""
    row = plugins.get_plugin("ssh_toolkit")
    if row is None or not row.get("enabled"):
        return None
    try:
        return getattr(plugins.load_page_module("ssh_toolkit"), "core", None)
    except Exception:
        return None


def ssh_connections() -> list[dict[str, Any]]:
    """Saved SSH connections for the node form, without any secrets."""
    core = _ssh_core()
    if core is None:
        return []
    try:
        connections = core.load_connections()
    except Exception:
        return []
    return [
        {
            "name": item["name"],
            "host": item["host"],
            "username": item.get("username", ""),
            "auth_source": item.get("auth_source", "none"),
            "credential": item.get("credential", ""),
        }
        for item in connections
    ]


def _resolve_key(core: Any, connection: dict[str, Any]) -> tuple[str | None, str]:
    """Return a temporary key path (if any) and an error message."""
    source = str(connection.get("auth_source") or "none")
    if source == "key":
        key_file = core._write_key(str(connection.get("key") or ""))
        return (key_file, "" if key_file else "Could not write the temporary SSH key.")
    if source == "credential":
        credential = core.credential_by_name(str(connection.get("credential") or ""))
        if credential is None:
            return None, "The saved credential no longer exists."
        if credential.get("key") and credential.get("key_type"):
            key_file = core._write_key(str(credential["key"]))
            return (key_file, "" if key_file else "Could not write the temporary SSH key.")
        if credential.get("password"):
            return None, (
                "That credential uses a password. Automatic deployment needs a "
                "key-based SSH connection; use the manual command instead."
            )
        return None, "That credential has no key for automatic SSH."
    if source == "password":
        return None, (
            "Password authentication cannot be automated without an extra "
            "dependency. Use a key-based connection or the manual command."
        )
    return None, ""  # none → agent or SSH config on the panel host


def run_ssh_command(connection: dict[str, Any], command: str, timeout: int = 180) -> tuple[bool, str]:
    """Run one fixed remote command over SSH with shell=False on the panel."""
    core = _ssh_core()
    if core is None:
        return False, "SSH Toolkit is not installed or enabled."
    if shutil.which("ssh") is None:
        return False, "The ssh client is not on this host's PATH."
    key_file, error = _resolve_key(core, connection)
    if error:
        return False, error
    target = str(connection["host"])
    username = str(connection.get("username") or "")
    if username:
        target = f"{username}@{target}"
    argv = [
        "ssh", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=10",
        "-p", str(int(connection.get("port") or 22)),
    ]
    if key_file:
        argv += ["-i", key_file, "-o", "IdentitiesOnly=yes"]
    argv += [target, command]
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "shell": False,
        "text": True,
        "timeout": timeout,
    }
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if flags:
            kwargs["creationflags"] = flags
    try:
        try:
            finished = subprocess.run(argv, **kwargs)
            output = str(finished.stdout or "")[-MAX_OUTPUT:]
            return finished.returncode == 0, output
        finally:
            if key_file:
                Path(key_file).unlink(missing_ok=True)
    except subprocess.TimeoutExpired:
        return False, f"SSH deployment timed out after {timeout} seconds."
    except OSError as exc:
        return False, f"Could not start ssh: {exc}"


def deploy_via_ssh(
    node: dict[str, Any], connection_name: str, url: str, timeout: int = 180
) -> dict[str, Any]:
    """Install the worker on a host selected from the SSH Toolkit registry."""
    core = _ssh_core()
    if core is None:
        return {"ok": False, "message": "SSH Toolkit is not installed or enabled."}
    try:
        connections = core.load_connections()
    except Exception:
        connections = []
    connection = next((item for item in connections if item["name"] == connection_name), None)
    if connection is None:
        return {"ok": False, "message": "SSH connection not found."}
    command = bootstrap_command(node, url)
    ok, output = run_ssh_command(connection, command, timeout)
    output = output.replace(str(node["token"]), "***")
    if ok:
        return {
            "ok": True,
            "message": f"Worker deployed on {connection['host']} via SSH.",
            "output": output,
            "bootstrap": command,
        }
    return {
        "ok": False,
        "message": f"SSH deployment failed: {output.strip()[-300:]}",
        "output": output,
        "bootstrap": command,
    }
