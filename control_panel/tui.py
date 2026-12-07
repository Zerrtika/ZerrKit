"""Small console UI for ZerrKit - Power User Toolkit.

Runs the web server in-process so Start / Stop / Restart are instant and do not
leave orphan server processes. Services themselves are controlled through the
same functions the web UI uses. Logs go to logs/ via loguru.
"""

from __future__ import annotations

import argparse
import os

from loguru import logger

try:
    import app
    import controller
    import logging_setup
    import services
    import settings
    import version
except ImportError:  # when imported as a package (python -m control_panel.tui)
    from . import app, controller, logging_setup, services, settings, version

ServerController = controller.ServerController  # backwards-compatible import path


def clear() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def report(ok: bool, message: str) -> None:
    print(("[OK] " if ok else "[!] ") + message)
    pause()


def pause() -> None:
    try:
        input("\nPress Enter to continue...")
    except (EOFError, KeyboardInterrupt):
        print()


def render_menu(controller: ServerController) -> None:
    clear()
    print("=" * 58)
    print("  ZerrKit - Power User Toolkit")
    print("=" * 58)
    state = "RUNNING" if controller.running else "STOPPED"
    print(f"  Web server: {state}  http://{controller.host}:{controller.port}")
    print()
    print("  1) Start server")
    print("  2) Stop server")
    print("  3) Restart server")
    print("  4) Manage services")
    print("  5) Set bind IP")
    print("  6) Check for update")
    print("  7) Update via git")
    print("  8) Restart app (apply code changes)")
    print("  9) Restart app & start server")
    print("  0) Quit")
    print()
    print("  Services:")
    snapshots = {item["key"]: item for item in services.statuses()}
    for spec in services.registered_services():
        item = snapshots.get(spec.key, {})
        label = "running" if item.get("running") else "stopped"
        print(f"    - {spec.name}: {label}")
    print()


def service_actions(spec: services.ServiceSpec) -> None:
    actions = {"1": services.start, "2": services.stop, "3": services.restart}
    while True:
        clear()
        item = services.status(spec.key) or {}
        label = "running" if item.get("running") else "stopped"
        print(f"  {spec.name} ({label})")
        print("  1) Start")
        print("  2) Stop")
        print("  3) Restart")
        print("  0) Back")
        choice = input("Choose an action: ").strip()
        if choice == "0":
            return
        action = actions.get(choice)
        if action is None:
            print("Unknown option.")
            pause()
            continue
        ok, message = action(spec)
        logger.info(
            "TUI service action {} on {}: ok={} | {}", choice, spec.key, ok, message
        )
        report(ok, message)


def manage_services() -> None:
    while True:
        clear()
        print("  Services")
        snapshots = {item["key"]: item for item in services.statuses()}
        registered = services.registered_services()
        for number, spec in enumerate(registered, 1):
            item = snapshots.get(spec.key, {})
            label = "running" if item.get("running") else "stopped"
            pid = item.get("pid")
            detail = f", PID {pid}" if pid else ""
            print(f"  {number}) {spec.name} ({label}{detail})")
        print("  0) Back")
        choice = input("Select a service: ").strip()
        if choice == "0":
            return
        try:
            index = int(choice) - 1
        except ValueError:
            index = -1
        if not 0 <= index < len(registered):
            print("Unknown service.")
            pause()
            continue
        service_actions(registered[index])


def set_bind_ip(controller: ServerController) -> None:
    """Save a new bind IP and restart the running server to apply it."""
    current = controller.host
    print(f"  Current bind IP: {current}")
    print(f"  Detected LAN IP: {settings.lan_ip() or 'none'}")
    print(f"  Detected Tailscale IP: {settings.tailscale_ip() or 'none'}")
    value = input("  New bind IP (blank to cancel): ").strip()
    if not value:
        print("Cancelled.")
        pause()
        return
    try:
        host = settings.validate_bind_host(value)
    except ValueError as exc:
        report(False, str(exc))
        return
    settings.set_bind_host(host)
    if app._same_host(host, current):
        report(True, f"Bind IP saved: {host}. Server is already bound there; no restart needed.")
        return
    message = f"Bind IP saved: {host}."
    if controller.running:
        controller.host = host
        ok, restart_message = controller.restart()
        message += " " + restart_message
        logger.info("TUI bind IP change: ok={} | {}", ok, message)
        report(ok, message)
    else:
        logger.info("TUI bind IP saved while server stopped: {}", host)
        report(True, message + " It will apply the next time the server starts.")


def check_update(git_update: bool = False) -> None:
    """Check the remote version, or run the guarded git pull update."""
    if git_update:
        if not version.is_git_checkout():
            report(False, "Not a git checkout — use the download link on /maintenance.")
            return
        answer = input("Run 'git pull --ff-only' now? [y/N]: ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Cancelled.")
            pause()
            return
        ok, message = version.update_via_git()
        logger.info("TUI update via git: ok={} | {}", ok, message)
        report(ok, message[:300])
        return
    check = version.check(force=True)
    if not check["ok"]:
        report(False, str(check["error"])[:300])
        return
    message = f"Current {check['current']}; latest {check['latest'] or 'unknown'}."
    if check["update_available"]:
        message += " Update available — restart the panel after updating."
    report(True, message)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Terminal UI for ZerrKit - Power User Toolkit")
    parser.add_argument("port_pos", nargs="?", type=int, help="bind port (legacy launcher form)")
    parser.add_argument(
        "--host", default=None,
        help="bind address (default: saved bind IP or 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="bind port (default: 8765 or CONTROL_PANEL_PORT)",
    )
    parser.add_argument(
        "--workers", type=int, default=1,
        help="Sanic workers for --server launches only; the TUI uses one in-process server",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Mirror logs to the console (or set ZBCP_VERBOSE=1)",
    )
    parser.add_argument(
        "--start-server", action="store_true",
        help="Start the web server automatically (used by option 9)",
    )
    args = parser.parse_args(argv)
    args.port = args.port or args.port_pos or int(os.environ.get("CONTROL_PANEL_PORT", "8765"))
    args.host_from_cli = args.host is not None
    args.host = args.host or settings.bind_host()
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging_setup.configure(verbose=args.verbose or None)
    controller = ServerController(
        args.host, args.port, host_from_cli=args.host_from_cli, workers=args.workers
    )
    if args.start_server:
        ok, message = controller.start()
        print(("[OK] " if ok else "[!] ") + message)
    try:
        while True:
            render_menu(controller)
            try:
                choice = input("Choose an option: ").strip()
            except EOFError:
                break
            if choice == "0":
                break
            if choice == "1":
                report(*controller.start())
            elif choice == "2":
                report(*controller.stop())
            elif choice == "3":
                report(*controller.restart())
            elif choice == "4":
                manage_services()
            elif choice == "5":
                set_bind_ip(controller)
            elif choice == "6":
                check_update()
            elif choice == "7":
                check_update(git_update=True)
            elif choice == "8":
                ok, message = controller.restart_app()
                print(("[OK] " if ok else "[!] ") + message)
                break  # the replacement process takes over this console
            elif choice == "9":
                ok, message = controller.restart_app(start_server=True)
                print(("[OK] " if ok else "[!] ") + message)
                break
            else:
                print("Unknown option.")
                pause()
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        if controller.running:
            controller.stop()
        app.set_restart_callback(None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
