"""This PC's address on the user's own Tailscale network, for the phone remote away from
home (soundboard.control.api.remote, `away=True`).

Tailscale joins one person's devices into a private, encrypted network. Its addresses
come from a range that phone companies and internet providers share out too, so the range
alone proves nothing: an address counts only while it's on Tailscale's own network
adapter. Nothing here starts, sets up or talks to Tailscale."""
from __future__ import annotations

import ipaddress
import logging

log = logging.getLogger(__name__)

# the shared range (a /10) and Tailscale's own IPv6 one, as numbers: no address written out
NETS = (ipaddress.ip_network((0x64400000, 10)),
        ipaddress.ip_network((0xFD7A115CA1E0 << 80, 48)))


def in_range(ip) -> bool:
    return any(ip.version == net.version and ip in net for net in NETS)


def _adapters() -> list[tuple[str, list[str]]]:
    """(name, IPv4 addresses) of each network adapter that's up."""
    from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface
    v4 = QAbstractSocket.NetworkLayerProtocol.IPv4Protocol
    return [(i.humanReadableName(),
             [e.ip().toString() for e in i.addressEntries() if e.ip().protocol() == v4])
            for i in QNetworkInterface.allInterfaces()
            if i.flags() & QNetworkInterface.InterfaceFlag.IsUp]


def address() -> str:
    """This PC's Tailscale IPv4 address, or "" when Tailscale isn't here or connected."""
    try:
        for name, addresses in _adapters():
            if not name.lower().startswith("tailscale"):
                continue
            for a in addresses:
                if in_range(ipaddress.ip_address(a)):
                    return a
    except Exception:  # noqa: BLE001 - "not connected" is always a safe answer
        log.debug("couldn't read the network adapters", exc_info=True)
    return ""
