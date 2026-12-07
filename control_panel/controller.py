"""Owns the in-process web server used by the console TUI and the desktop GUI.

The Sanic app runs on a daemon thread so start/stop/restart are immediate and
never leave an orphan server process. Services themselves are still controlled
through the same functions the web UI uses (see services.py).
"""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any

from loguru import logger

try:
    import app
    import settings
    from paths import app_root
except ImportError:  # when imported as a package (python -m control_panel.controller)
    from . import app, settings
    from .paths import app_root


def restart_process(
    *, windowless: bool = False, start_server: bool = False
) -> tuple[bool, str]:
    """Start a fresh copy of this application with the same arguments.

    The current process must stop its web server first (and exit shortly after
    this call), otherwise the new copy cannot bind the same port. ``windowless``
    is set by the GUI so the replacement does not open a console window.
    ``start_server`` adds ``--start-server`` so the replacement starts the web
    server on its own.
    """
    args = [arg for arg in sys.argv[1:] if arg != "--start-server"]
    if start_server:
        args.append("--start-server")
    if getattr(sys, "frozen", False):
        argv = [sys.executable, *args]
    else:
        argv = [sys.executable, sys.argv[0], *args]
    kwargs: dict[str, Any] = {"cwd": str(app_root()), "shell": False}
    if windowless and os.name == "nt" and not getattr(sys, "frozen", False):
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if pythonw.is_file():
            argv[0] = str(pythonw)
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        logger.error("Could not restart the application: {}", exc)
        return False, f"Could not restart the app: {exc}"
    logger.info("Restarting application: {}", " ".join(argv))
    return True, "Restarting the application…"


class ServerController:
    """Start / stop / restart the in-process Sanic server for a local UI."""

    def __init__(
        self, host: str, port: int, *, host_from_cli: bool = False,
        open_browser: bool = True, workers: int = 1,
    ) -> None:
        self.host = host
        self.port = port
        # The local UI owns the server in-process so bind-IP changes can
        # restart it; multiprocess is available in server-only launches.
        self.workers = max(1, min(int(workers), 16))
        if self.workers > 1:
            logger.warning("TUI/GUI run one in-process server; --workers applies to --server only")
        self.host_from_cli = host_from_cli
        self.server: app.SanicServer | None = None
        self._browser_opened = False
        self._open_browser_on_start = open_browser
        app.set_restart_callback(self._auto_restart)

    @property
    def running(self) -> bool:
        return self.server is not None and self.server.running

    def start(self) -> tuple[bool, str]:
        if self.running:
            return False, f"Server is already running on {self.host}:{self.port}."
        if not self.host_from_cli:
            self.host = settings.bind_host()
        server = app.SanicServer(self.host, self.port)
        try:
            server.start()
        except OSError as exc:
            logger.error("Cannot bind {}:{}: {}", self.host, self.port, exc)
            return False, f"Cannot bind {self.host}:{self.port}: {exc}"
        except Exception as exc:
            logger.exception("Could not start the Sanic server")
            return False, f"Could not start the server: {exc}"
        self.server = server
        if self._open_browser_on_start:
            self.open_in_browser()
        logger.info("Web server started on {}:{}", self.host, self.port)
        return True, f"Server listening on http://{self.host}:{self.port}"

    def stop(self) -> tuple[bool, str]:
        if not self.running:
            return False, "Server is not running."
        self.server.stop()
        self.server = None
        logger.info("Web server stopped")
        return True, "Server stopped."

    def restart(self) -> tuple[bool, str]:
        stopped, stop_message = self.stop()
        started, start_message = self.start()
        return started, f"{stop_message} {start_message}".strip()

    def restart_app(
        self, *, windowless: bool = False, start_server: bool = False
    ) -> tuple[bool, str]:
        """Stop this server and launch a fresh process (applies code changes)."""
        if self.running:
            ok, message = self.stop()
            logger.info("Server stopped for app restart: ok={} | {}", ok, message)
        app.set_restart_callback(None)
        return restart_process(windowless=windowless, start_server=start_server)

    def open_in_browser(self) -> tuple[bool, str]:
        """Open the running server's homepage (once per controller)."""
        if not self.running:
            return False, "Server is not running."
        if self._browser_opened:
            return True, "Browser already opened."
        if os.environ.get("ZBCP_NO_BROWSER") == "1":
            return True, "Browser opening disabled by ZBCP_NO_BROWSER."
        url = f"http://{self.host}:{self.port}"
        try:
            webbrowser.open(url)
        except OSError:
            return False, f"Could not open a browser at {url}"
        self._browser_opened = True
        return True, f"Opened {url} in your browser."

    def _auto_restart(self, new_host: str) -> None:
        """Restart on a bind-IP change made through the web UI."""
        self.host = new_host
        ok, message = self.restart()
        logger.info("Auto-restart after bind IP change: ok={} | {}", ok, message)
