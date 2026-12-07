"""Desktop GUI for ZerrKit - Power User Toolkit (tkinter, standard library).

Mirrors the console TUI: start/stop/restart the in-process web server and its
services, check/apply updates and change the bind IP. Server and service work
runs in worker threads; only the main thread touches tkinter widgets.
"""

from __future__ import annotations

import argparse
import os
import queue
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, simpledialog, ttk
from typing import Any, Callable

from loguru import logger

try:
    import app
    import controller
    import logging_setup
    import services
    import settings
    import version
except ImportError:  # when imported as a package (python -m control_panel.gui)
    from . import app, controller, logging_setup, services, settings, version

POLL_MS = 250
REFRESH_MS = 2000
SERVICE_ACTIONS: dict[str, Callable[[Any], tuple[bool, str]]] = {
    "start": services.start,
    "stop": services.stop,
    "restart": services.restart,
}


class ControlPanelGUI:
    """Tkinter window controlling the same server and services as the TUI."""

    def __init__(
        self, root: tk.Tk, host: str, port: int, *, host_from_cli: bool = False,
        start_server: bool = False, workers: int = 1,
    ) -> None:
        self.root = root
        self.controller = controller.ServerController(
            host, port, host_from_cli=host_from_cli, open_browser=False,
            workers=workers,
        )
        self.results: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._busy = False
        root.title("ZerrKit - Power User Toolkit")
        root.geometry("760x600")
        root.minsize(620, 480)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build_widgets()
        self._log("Ready. Version " + version.current_version())
        if start_server:
            ok, message = self.controller.start()
            self._log(("[OK] " if ok else "[!] ") + message)
        root.after(POLL_MS, self._poll)
        root.after(REFRESH_MS, self._schedule_refresh)

    # --- layout ---------------------------------------------------------------

    def _build_widgets(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill=tk.BOTH, expand=True)

        server = ttk.LabelFrame(main, text="Web server", padding=10)
        server.pack(fill=tk.X)
        self.server_state = tk.StringVar(value="STOPPED")
        self.server_address = tk.StringVar()
        ttk.Label(server, textvariable=self.server_state, width=10).grid(row=0, column=0, sticky="w")
        ttk.Label(server, textvariable=self.server_address).grid(row=0, column=1, sticky="w")
        ttk.Button(server, text="Start", command=lambda: self._run(self.controller.start, "Server started")).grid(row=1, column=0, sticky="ew", padx=(0, 6), pady=(8, 0))
        ttk.Button(server, text="Stop", command=lambda: self._run(self.controller.stop, "Server stopped")).grid(row=1, column=1, sticky="ew", padx=(0, 6), pady=(8, 0))
        ttk.Button(server, text="Restart", command=lambda: self._run(self.controller.restart, "Server restarted")).grid(row=1, column=2, sticky="ew", padx=(0, 6), pady=(8, 0))
        ttk.Button(server, text="Open in browser", command=lambda: self._run(self.controller.open_in_browser, "Browser opened")).grid(row=1, column=3, sticky="ew", pady=(8, 0))
        ttk.Button(server, text="Set IP...", command=self.set_ip).grid(row=2, column=0, sticky="ew", pady=(6, 0))

        update = ttk.LabelFrame(main, text="Update", padding=10)
        update.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(update, text="Installed: " + version.current_version()).grid(row=0, column=0, sticky="w")
        ttk.Button(update, text="Check for update", command=lambda: self._run(version.check, "Update checked", force=True)).grid(row=0, column=1, sticky="e", padx=(6, 0))
        self.git_button = ttk.Button(
            update, text="Update via git",
            command=lambda: self._run(version.update_via_git, "Git update finished"),
            state=tk.NORMAL if version.is_git_checkout() else tk.DISABLED,
        )
        self.git_button.grid(row=0, column=2, sticky="e", padx=(6, 0))
        ttk.Button(update, text="Restart app", command=lambda: self.restart_app(False)).grid(
            row=1, column=0, sticky="w", pady=(6, 0)
        )
        ttk.Button(
            update, text="Restart & start server",
            command=lambda: self.restart_app(True),
        ).grid(row=1, column=1, sticky="w", pady=(6, 0), padx=(6, 0))
        update.columnconfigure(0, weight=1)

        services_frame = ttk.LabelFrame(main, text="Services", padding=10)
        services_frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
        self.tree = ttk.Treeview(
            services_frame, columns=("name", "status", "pid"), show="headings", height=8
        )
        for column, heading, width in (
            ("name", "Service", 280), ("status", "Status", 100), ("pid", "PID", 80)
        ):
            self.tree.heading(column, text=heading)
            self.tree.column(column, width=width, anchor="w")
        self.tree.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        buttons = ttk.Frame(services_frame)
        buttons.pack(fill=tk.X, pady=(8, 0))
        for name, label in (("start", "Start"), ("stop", "Stop"), ("restart", "Restart")):
            ttk.Button(
                buttons, text=label,
                command=lambda action=name: self.service_action(action),
            ).pack(side=tk.LEFT, padx=(0, 6))

        log_frame = ttk.LabelFrame(main, text="Activity", padding=8)
        log_frame.pack(fill=tk.BOTH, pady=(10, 0))
        self.log = scrolledtext.ScrolledText(log_frame, height=8, state=tk.DISABLED)
        self.log.pack(fill=tk.BOTH, expand=True)

    # --- threading helpers ----------------------------------------------------

    def _log(self, message: str) -> None:
        self.log.configure(state=tk.NORMAL)
        self.log.insert(tk.END, message + "\n")
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    def _run(self, fn: Callable[..., Any], label: str, **kwargs: Any) -> None:
        """Run a blocking action off the UI thread and report the result."""
        if self._busy:
            messagebox.showinfo("Busy", "Another action is still running.")
            return
        self._busy = True
        self._log(f"{label}...")
        if label.startswith("Git update"):
            self._log("Running git pull --ff-only; restart the panel afterwards.")

        def worker() -> None:
            try:
                result = fn(**kwargs)
            except Exception as exc:  # keep the GUI usable on any failure
                logger.exception("GUI action failed: {}", label)
                result = False, str(exc)
            self.results.put((label, result))

        threading.Thread(target=worker, name="gui-action", daemon=True).start()

    def _poll(self) -> None:
        while not self.results.empty():
            label, result = self.results.get()
            if label == "status":
                self._apply_status(result)
                continue
            self._busy = False
            if isinstance(result, tuple) and len(result) == 2:
                ok, message = result
            elif isinstance(result, dict) and "current" in result:
                ok = bool(result.get("ok"))
                message = (
                    f"current {result.get('current')}; latest {result.get('latest') or 'unknown'}"
                )
            else:
                ok, message = True, str(result)
            self._log(f"[{'OK' if ok else '!'}] {message}")
            if label == "Update checked" and isinstance(result, dict):
                self._show_update(result)
        self.server_state.set("RUNNING" if self.controller.running else "STOPPED")
        self.server_address.set(
            f"http://{self.controller.host}:{self.controller.port}"
        )
        self.root.after(POLL_MS, self._poll)

    def _show_update(self, check: dict[str, Any]) -> None:
        if not check.get("ok"):
            messagebox.showerror("Update check failed", str(check.get("error")))
            return
        message = f"Installed: {check.get('current')}\nLatest: {check.get('latest') or 'unknown'}"
        if check.get("update_available"):
            message += "\n\nAn update is available. Restart after updating."
        messagebox.showinfo("Update check", message)

    def _schedule_refresh(self) -> None:
        if not self._busy:
            def worker() -> None:
                try:
                    snapshots = {item["key"]: item for item in services.statuses()}
                    specs = services.registered_services()
                    self.results.put(("status", (specs, snapshots)))
                except Exception:
                    logger.exception("Could not refresh service statuses")

            threading.Thread(target=worker, name="gui-refresh", daemon=True).start()
        self.root.after(REFRESH_MS, self._schedule_refresh)

    def _apply_status(self, data: tuple[list[Any], dict[str, dict]]) -> None:
        specs, snapshots = data
        current = {spec.key for spec in specs}
        for key in list(self.tree.get_children()):
            if key not in current:
                self.tree.delete(key)
        for spec in specs:
            item = snapshots.get(spec.key, {})
            values = (
                spec.name,
                "running" if item.get("running") else "stopped",
                str(item.get("pid") or "-"),
            )
            if self.tree.exists(spec.key):
                self.tree.item(spec.key, values=values)
            else:
                self.tree.insert("", tk.END, iid=spec.key, values=values)

    # --- actions ---------------------------------------------------------------

    def service_action(self, action: str) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Select a service", "Choose a service from the list first.")
            return
        key = selected[0]
        spec = services.get_service(key)
        if spec is None:
            messagebox.showerror("Service unavailable", f"Unknown service: {key}")
            return
        self._run(SERVICE_ACTIONS[action], f"{action.title()} {spec.name}", spec=spec)

    def set_ip(self) -> None:
        """Save a new bind IP and restart the running server to apply it."""
        current = self.controller.host
        prompt = (
            f"Current: {current}\n"
            f"Detected LAN: {settings.lan_ip() or 'none'}\n"
            f"Detected Tailscale: {settings.tailscale_ip() or 'none'}\n\n"
            "New bind IP (IP address or localhost):"
        )
        value = simpledialog.askstring(
            "Set bind IP", prompt, initialvalue=current, parent=self.root
        )
        if not value or not value.strip():
            return
        try:
            host = settings.validate_bind_host(value)
        except ValueError as exc:
            messagebox.showerror("Invalid bind IP", str(exc))
            return
        settings.set_bind_host(host)
        if app._same_host(host, current):
            self._log(f"Bind IP saved: {host}; no restart needed.")
            return

        def change() -> tuple[bool, str]:
            self.controller.host = host
            if self.controller.running:
                return self.controller.restart()
            return True, f"Bind IP saved: {host}. Applies on next server start."

        self._run(change, "Changing bind IP")

    def restart_app(self, start_server: bool = False) -> None:
        """Relaunch the app; optionally have the new process start the server."""
        ok, message = self.controller.restart_app(
            windowless=True, start_server=start_server
        )
        self._log(message)
        if ok:
            self.root.after(300, self.root.destroy)
        else:
            messagebox.showerror("Restart failed", message, parent=self.root)

    def on_close(self) -> None:
        if self.controller.running:
            ok, message = self.controller.stop()
            self._log(message)
        app.set_restart_callback(None)
        self.root.destroy()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Desktop GUI for ZerrKit - Power User Toolkit")
    parser.add_argument("port_pos", nargs="?", type=int, help="bind port (legacy launcher form)")
    parser.add_argument(
        "--host", default=None,
        help="bind address (default: saved bind IP or 127.0.0.1)",
    )
    parser.add_argument(
        "--port", type=int, default=None,
        help="bind port (default: 8765 or CONTROL_PANEL_PORT)",
    )
    parser.add_argument(
        "--workers", type=int, default=1,
        help="Sanic workers for --server launches only; the GUI uses one in-process server",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="Mirror logs to the console (or set ZBCP_VERBOSE=1)",
    )
    parser.add_argument(
        "--start-server", action="store_true",
        help="Start the web server automatically (used by Restart & start server)",
    )
    args = parser.parse_args(argv)
    args.port = args.port or args.port_pos or int(os.environ.get("CONTROL_PANEL_PORT", "8765"))
    args.host_from_cli = args.host is not None
    args.host = args.host or settings.bind_host()
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging_setup.configure(verbose=args.verbose or None)
    root = tk.Tk()
    ControlPanelGUI(
        root, args.host, args.port, host_from_cli=args.host_from_cli,
        start_server=args.start_server, workers=args.workers,
    )
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
