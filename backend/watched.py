"""Which servers D-aquila's own Prometheus asks, and under which address.

The nodes of Slurm come into its lists by themselves and leave them again. An administrator can add other servers and
take nodes out. Nothing here reads or writes a file; d_aquila.py does that.

A target is a server and a port, such as "gpu01:9100".
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from backend.hardware import expand_hosts


class Watched(NamedTuple):
    """A list, and what has to be remembered to make it again after the installer wrote only the nodes of Slurm into it."""

    targets: list[str]
    by_hand: list[str]  # Targets that somebody added.
    left_out: list[str]  # Nodes of Slurm that somebody took out.


def server_of(target: str) -> str:
    """The server of a target, the way names are compared."""
    return re.sub(r":\d+$", "", target).lower()


MOST_TYPED = 2000  # Servers at once.
ONE = re.compile(r"([A-Za-z0-9_.-]+|\[(?=[^\]]*[:.])[0-9A-Fa-f:.]+\])(:\d{1,5})?")
RANGES = re.compile(r"[^\[\]]*(\[\d{1,9}(-\d{1,9})?(,\d{1,9}(-\d{1,9})?)*\][^\[\]]*)+")


def typed(text: str) -> tuple[list[str], str, bool]:
    """What somebody typed: every name of "gpu[01-20], nas1", the first word that is no server, and whether they are too many at once.

    The page has the same rule in ranges.js.
    """
    found: dict[str, None] = {}
    for word in filter(None, map(str.strip, re.findall(r"(?:[^\r\n,\[\]]|\[[^\[\]\r\n]*\]|[\[\]])+", text))):
        names = [word] if ONE.fullmatch(word) else expand_hosts(word, MOST_TYPED) if RANGES.fullmatch(word) else []
        if not names or not all(map(ONE.fullmatch, names)):
            return [], word, False
        if len(found) <= MOST_TYPED:
            found |= dict.fromkeys(names)
    return ([], "", True) if len(found) > MOST_TYPED else (list(found), "", False)


def after_an_update(now: Iterable[str], by_hand: Iterable[str], left_out: Iterable[str]) -> list[str]:
    """The installer wrote every node of Slurm into the list. Add what somebody added, and take out what somebody took out."""
    left = set(left_out)
    return sorted({target for target in now if server_of(target) not in left} | set(by_hand))


def after_a_choice(now: Iterable[str], shown: Iterable[str], typed: Iterable[str], by_hand: Iterable[str], left_out: Iterable[str], port: int) -> Watched:
    """Somebody changed the list on the screen from `shown` to `typed`. Nodes that came in since then stay."""
    now, shown, typed, by_hand, left_out = set(now), set(shown), set(typed), set(by_hand), set(left_out)
    taken, added = shown - typed, typed - shown
    back = {target for target in added if server_of(target) in left_out and target.endswith(f":{port}")}  # Nodes of Slurm again.
    return Watched(
        targets=sorted((now - taken) | added),
        by_hand=sorted((by_hand | added) - taken - back),
        left_out=sorted((left_out | {server_of(target) for target in taken - by_hand}) - {server_of(target) for target in back}),
    )


def after_a_look(now: Iterable[str], nodes: Iterable[str], by_hand: Iterable[str], left_out: Iterable[str], port: int) -> Watched:
    """Slurm has these nodes. What somebody added before it became a node of Slurm leaves the list together with the node."""
    now, names, by_hand = set(now), {node.lower(): node for node in nodes}, set(by_hand)
    left = {name for name in left_out if name in names}
    there = {server_of(target): target for target in sorted(by_hand)}
    there |= {server_of(target): target for target in sorted(now - by_hand)}
    found = {there.get(name) or f"{node}:{port}" for name, node in names.items() if name not in left}
    return Watched(targets=sorted(found | by_hand), by_hand=sorted(by_hand - found), left_out=sorted(left))


# ---------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------


def is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return "%" not in text  # Such an address means nothing without the name of a network card.


def lines_of(hosts: str) -> list[tuple[str, list[str]]]:
    """The addresses in the text of /etc/hosts, each with its names."""
    lines = [line.split("#", 1)[0].split() for line in hosts.splitlines()]
    return [(words[0], words[1:]) for words in lines if len(words) > 1 and is_address(words[0])]


def names_in(hosts: str) -> dict[str, str]:
    """Name -> address, from the text of /etc/hosts. The first line with a name counts, and IPv4 comes before IPv6."""
    found: dict[int, dict[str, str]] = {4: {}, 6: {}}
    for address, names in lines_of(hosts):
        for name in names:
            found[ipaddress.ip_address(address).version].setdefault(name.lower(), address)
    return {**found[6], **found[4]}


def short_names_in(hosts: str) -> dict[str, str]:
    """The same for names without their domain: "oss01" for oss01.example.org. A name that stands there just like that comes first."""
    lines = [(address, [name.split(".")[0] for name in names]) for address, names in lines_of(hosts)]
    return {**names_in("\n".join(" ".join([address, *names]) for address, names in lines)), **names_in(hosts)}


def servers_in(hosts: str) -> dict[str, str]:
    """Address -> name, from the text of /etc/hosts. The first name of a line is the real one, the others are short forms."""
    found: dict[str, str] = {}
    for address, names in lines_of(hosts):
        found.setdefault(address, names[0])
    return found


def not_found(errors: Iterable[str]) -> set[str]:
    """The names that Prometheus could not look up, from what it says about its targets."""
    return {name.lower() for error in errors for name in re.findall(r"\blookup ([^\s:]+)", error)}


def places(now: Mapping[str, str], targets: Iterable[str], known: Mapping[str, str], slurm: Mapping[str, str] | None, unknown: Iterable[str]) -> dict[str, str]:
    """Target -> its address, or "" where Prometheus looks up the name by itself.

    It runs in a container that keeps the /etc/hosts of its start. Names in the file of today (`known`) are looked up here
    instead. Some clusters have the address only in slurm.conf (`slurm`, None while nobody asked). It is used once Prometheus
    did not find the name (`unknown`), and from then on, which shows in what the list holds `now`.
    """
    found, unknown = {}, set(unknown)
    for target in targets:
        server = server_of(target)
        way = now.get(target, "") if slurm is None else slurm.get(server, "")
        found[target] = known.get(server) or (way if is_address(way) and (server in unknown or now.get(target)) else "")
    return found


def entries(groups: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Target -> its address, or "" where the list holds the name, from a list as Prometheus reads it."""
    found = {}
    for group in groups:
        name = (group.get("labels") or {}).get("instance")
        for target in group["targets"]:
            found[name or target] = re.sub(r":\d+$", "", target).strip("[]") if name else ""
    return found


def groups(job: str, place: Mapping[str, str]) -> list[dict[str, Any]]:
    """A list as Prometheus reads it. Where it holds an address, the graphs still go by the name."""
    by_name, by_address = [], []
    for target, address in place.items():
        port = re.search(r":\d+$", target)
        if address and port:
            by_address.append({"labels": {"job": job, "instance": target}, "targets": [(f"[{address}]" if ":" in address else address) + port[0]]})
        else:
            by_name.append(target)
    return ([{"labels": {"job": job}, "targets": by_name}] if by_name else []) + by_address
