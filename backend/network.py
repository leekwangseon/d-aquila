"""What goes through the network of this server, and how much its cards could carry.

Only real cards count. A bond, a bridge or the card of a container repeats what a real card already
counted, and the loopback never leaves the server. InfiniBand and RoCE move their data past the network
of the kernel, so the counters of those ports are read as well.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

import psutil


CARDS = Path("/sys/class/net")
PORTS = Path("/sys/class/infiniband")
IP_OVER_INFINIBAND = "32"
# For systems that do not tell which cards are real: Windows, and a container with a network of its own.
VIRTUAL = re.compile(r"^(lo\d*$|loopback|veth|docker|br-|virbr|cni|flannel|cali|isatap|teredo|vmware|virtualbox)|\* ?\d+$", re.I)
# The same for Prometheus, which only knows the names.
NOT_REAL = "lo|veth.*|docker.*|br[-0-9].*|virbr.*|vnet.*|tap.*|tun.*|bond.*|team.*|vlan.*|.*[.].*|cni.*|flannel.*|cali.*|ib.*"


def read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def ports() -> list[Path]:
    try:
        return sorted(PORTS.glob("*/ports/*"))
    except OSError:
        return []


def real_cards(names: Iterable[str]) -> list[str]:
    names = list(names)
    real = [name for name in names if (CARDS / name / "device").exists()]
    if not real:
        return [name for name in names if not VIRTUAL.search(name)]
    return [name for name in real if not (read(CARDS / name / "type") == IP_OVER_INFINIBAND and ports())]


def counters() -> tuple[int, int]:
    """Bytes received and sent since the server started."""
    every = psutil.net_io_counters(pernic=True)
    used = [every[name] for name in real_cards(every)]
    received, sent = sum(card.bytes_recv for card in used), sum(card.bytes_sent for card in used)
    for port in ports():
        # These counters count words of four bytes.
        received += 4 * int(read(port / "counters" / "port_rcv_data") or 0)
        sent += 4 * int(read(port / "counters" / "port_xmit_data") or 0)
    return received, sent


def link_bytes_per_sec() -> int:
    """What all connected cards together can carry in one direction. 0 when no card tells its speed."""
    cards = psutil.net_if_stats()
    megabits = sum(cards[name].speed for name in real_cards(cards) if cards[name].isup)
    for port in ports():
        speed = re.match(r"[\d.]+", read(port / "rate"))
        # A port for RoCE belongs to a network card that is already counted.
        if speed and read(port / "link_layer") == "InfiniBand" and "ACTIVE" in read(port / "state"):
            megabits += float(speed.group()) * 1000
    return round(megabits * 125_000)


# --- the same for all nodes, from Prometheus -------------------------------------------------

def rate_query(way: str, window: str) -> str:
    """Bytes per second of every card of every node. way: "receive" or "transmit"."""
    port = {"receive": "received", "transmit": "transmitted"}[way]
    return f'(rate(node_network_{way}_bytes_total{{device!~"{NOT_REAL}"}}[{window}]) or rate(node_infiniband_port_data_{port}_bytes_total[{window}]))'


# Nodes with InfiniBand have cards named ib0 and so on. Without one the ports are RoCE, which the network cards already cover.
LINK_QUERY = (
    f'sum by (instance, job) ((node_network_speed_bytes{{device!~"{NOT_REAL}"}} > 0 and node_network_up{{device!~"{NOT_REAL}"}} == 1)'
    ' or (node_infiniband_rate_bytes_per_second and on (instance) node_network_info{device=~"ib.*"}))'
)
