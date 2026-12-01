"""HTTPS helper used by update checks and the plugin marketplace.

Python builds on macOS often cannot find the system CA bundle, which makes
``urlopen`` fail with ``CERTIFICATE_VERIFY_FAILED`` even though the network is
fine. This module adds the macOS system roots to a normal verifying SSL
context. Certificate verification is never disabled, and request data never
chooses a URL or a command.
"""

from __future__ import annotations

import ssl
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen as _stdlib_urlopen

_MAC_CA_FILES = (
    "/etc/ssl/cert.pem",
    "/System/Library/OpenSSL/certs/cert.pem",
)
_MAC_ROOT_KEYCHAIN = "/System/Library/Keychains/SystemRootCertificates.keychain"


def _mac_ca_data() -> str | None:
    """Read macOS system roots from the standard bundle or keychain."""
    for name in _MAC_CA_FILES:
        try:
            path = Path(name)
            if path.is_file():
                data = path.read_text(encoding="utf-8", errors="ignore")
                if "BEGIN CERTIFICATE" in data:
                    return data
        except OSError:
            continue
    try:
        result = subprocess.run(
            ["security", "find-certificate", "-a", "-p", _MAC_ROOT_KEYCHAIN],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    data = result.stdout or ""
    return data if result.returncode == 0 and "BEGIN CERTIFICATE" in data else None


def ssl_context() -> ssl.SSLContext:
    """Return a verifying context, with macOS system roots added if needed."""
    context = ssl.create_default_context()
    if sys.platform == "darwin":
        data = _mac_ca_data()
        if data:
            try:
                context.load_verify_locations(cadata=data)
            except (ssl.SSLError, OSError):
                pass
    return context


def urlopen(request: Request, timeout: float) -> Any:
    """Open an HTTPS request with the platform-aware verifying context."""
    return _stdlib_urlopen(request, timeout=timeout, context=ssl_context())
