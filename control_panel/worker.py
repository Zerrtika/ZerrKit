"""Dedicated job worker for ZerrKit (research.md: split panel/worker, one host).

The worker runs no HTTP server: it consumes fixed job ids from the shared
Redis/Valkey stream and executes them through the same trusted scheduler
registry as the panel. Start it beside the panel with::

    python zerrkit/control_panel/worker.py

Set ``ZKIT_CACHE_ENABLED=1`` and ``ZKIT_CACHE_URL`` (or configure the cache in
Settings) and ``ZKIT_SCHEDULER_TRANSPORT=worker`` so the panel only enqueues.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cache  # noqa: E402
import db  # noqa: E402
import logging_setup  # noqa: E402
import plugins  # noqa: E402
import scheduler  # noqa: E402
from loguru import logger  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ZerrKit job worker (no HTTP server)")
    parser.add_argument(
        "--verbose", action="store_true",
        help="Mirror logs to the console (or set ZBCP_VERBOSE=1)",
    )
    args = parser.parse_args(argv)
    logging_setup.configure(verbose=args.verbose or None)
    db.init_db()
    plugins.ensure_seeded()
    cache.configure()
    try:
        scheduler.start_consumer_only()
    except RuntimeError as exc:
        print(f"Cannot start job worker: {exc}", flush=True)
        logger.error("Job worker could not start: {}", exc)
        return 1
    print(f"ZerrKit job worker running (stream {cache.JOB_STREAM}, group {cache.JOB_GROUP})", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        scheduler.stop()
        logger.info("Job worker stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
