"""CLI entry point for the Docker image: always run the web server.

The container has no console TUI and no desktop GUI. It runs the Sanic server
directly from the command line, bound to ``0.0.0.0`` so Docker's port publishing
works. Any TUI/GUI flag is rejected with a clear message instead of starting an
interactive interface that would never be reachable inside a container.

Extra arguments are forwarded to ``app.main()`` (``--port``, ``--verbose``,
``--host``), so runtime configuration stays a normal CLI concern.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Source checkouts keep the control panel modules in a subfolder; the frozen
# build bundles them at the top level, where its importer resolves them by name.
_CONTROL_PANEL = Path(__file__).resolve().parent / "control_panel"
if str(_CONTROL_PANEL) not in sys.path:
    sys.path.insert(0, str(_CONTROL_PANEL))

import app  # noqa: E402

BLOCKED_FLAGS = ("--gui", "--tui", "--interactive")
CONTAINER_HOST = "0.0.0.0"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    for flag in BLOCKED_FLAGS:
        if flag in args:
            print(
                f"{flag} is not available in the Docker image: "
                "the container runs the web server as a CLI process only.",
                file=sys.stderr,
                flush=True,
            )
            return 2

    # --server is the standalone-executable flag; it is redundant here but
    # harmless, so accept and drop it for people reusing their exe arguments.
    args = [arg for arg in args if arg != "--server"]

    # The app defaults to 127.0.0.1 on a host. In a container that would make
    # the published port unreachable, so bind to all interfaces unless the
    # caller explicitly supplied a host.
    has_host = any(arg == "--host" or arg.startswith("--host=") for arg in args)
    if not has_host:
        args = ["--host", CONTAINER_HOST, *args]

    return app.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
