"""Global control-panel settings stored in the ``settings`` table.

The bind IP is read at server startup (and on a TUI restart), so changing it
from the UI takes effect after the web server is restarted.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess

try:
    from . import db, host
except ImportError:  # when control_panel/ is on sys.path
    import db
    import host

BIND_HOST_KEY = "bind_host"
SIDEBAR_OPEN_KEY = "sidebar_open"
DEFAULT_BIND_HOST = "127.0.0.1"
# Tailscale's default CGNAT range; also used by other mesh VPNs.
TAILSCALE_NETWORK = ipaddress.ip_network("100.64.0.0/10")


def bind_host() -> str:
    """Configured bind address, defaulting to loopback."""
    value = (db.get_setting(BIND_HOST_KEY, DEFAULT_BIND_HOST) or DEFAULT_BIND_HOST).strip()
    return value or DEFAULT_BIND_HOST


def is_loopback(host: str) -> bool:
    """True for loopback addresses (and ``localhost``)."""
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_bind_host(value: str) -> str:
    """Accept an IP address or ``localhost``; reject anything else."""
    text = value.strip()
    if not text:
        raise ValueError("Enter an IP address or 'localhost'.")
    if text.lower() == "localhost":
        return "localhost"
    try:
        return str(ipaddress.ip_address(text))
    except ValueError as exc:
        raise ValueError("Enter a valid IP address (or 'localhost').") from exc


def set_bind_host(value: str) -> str:
    """Validate and store the bind address, returning the saved value."""
    host = validate_bind_host(value)
    db.set_setting(BIND_HOST_KEY, host)
    return host


def sidebar_open() -> bool:
    """Whether the navigation sidebar starts open (default: yes)."""
    value = (db.get_setting(SIDEBAR_OPEN_KEY, "1") or "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def set_sidebar_open(open_by_default: bool) -> bool:
    """Persist the default sidebar state and return the saved value."""
    value = bool(open_by_default)
    db.set_setting(SIDEBAR_OPEN_KEY, "1" if value else "0")
    return value


def _local_addresses() -> list[ipaddress.IPv4Address]:
    """Best-effort list of this host's IPv4 addresses, stdlib only.

    Hostname resolution covers all assigned adapters (including VPN adapters);
    a UDP connect adds the address the OS would use to reach the internet.
    UDP connect does not send any packets.
    """
    texts: list[str] = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        texts.append(sock.getsockname()[0])
    except OSError:
        pass
    finally:
        sock.close()
    try:
        texts.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        texts.extend(
            info[4][0]
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        )
    except OSError:
        pass
    addresses: list[ipaddress.IPv4Address] = []
    for text in texts:
        try:
            address = ipaddress.IPv4Address(text)
        except ValueError:
            continue
        if address not in addresses:
            addresses.append(address)
    return addresses


def lan_ip() -> str | None:
    """Suggest a LAN bind IP, or None when no usable address is detectable."""
    candidates = [
        address
        for address in _local_addresses()
        if not address.is_loopback
        and not address.is_link_local
        and address not in TAILSCALE_NETWORK
    ]
    for address in candidates:
        if address.is_private:
            return str(address)
    return str(candidates[0]) if candidates else None


def _tailscale_interface_ip() -> str | None:
    """Find the address on an interface named Tailscale, if one exists.

    A host can have several interfaces in 100.64.0.0/10 (other VPNs use that
    range too), so the interface name is a stronger signal than the address
    alone. Commands are fixed read-only queries; no request data is involved.
    """
    commands = (
        ["ipconfig"],  # Windows
        ["ip", "-4", "-o", "addr", "show"],  # Linux
        ["ifconfig"],  # macOS / older Linux
    )
    name = re.compile(r"tailscale", re.IGNORECASE)
    ipv4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
    for command in commands:
        try:
            output = subprocess.run(
                command, capture_output=True, text=True, timeout=5, check=False,
                **host.hidden_process_kwargs(),
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        lines = output.splitlines()
        for index, line in enumerate(lines):
            if not name.search(line):
                continue
            for candidate in lines[index : index + 12]:
                for match in ipv4.finditer(candidate):
                    try:
                        address = ipaddress.IPv4Address(match.group())
                    except ValueError:
                        continue
                    if address in TAILSCALE_NETWORK:
                        return str(address)
    return None


def tailscale_ip() -> str | None:
    """Suggest the Tailscale bind IP, or None if not found."""
    named = _tailscale_interface_ip()
    if named:
        return named
    for address in _local_addresses():
        if address in TAILSCALE_NETWORK:
            return str(address)
    return None
