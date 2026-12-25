"""Which server an exporter speaks for, and what the lists call that server.

A server says its own name (nodename), and everything after the first dot is left away. That is right for one cluster. But one Prometheus
can ask two clusters that both have a node01, and freshly installed servers are all called "localhost". Then the numbers of one server would
stand at another one. And the same server can be asked twice, by two jobs of a Prometheus that was there before D-aquila.

Slurm can have names of its own for its nodes (NodeName and NodeHostName). The lists use those.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from backend import watched


NOTE = "node-name:"  # What is remembered over a restart: "node-name:compute01 n01"
SURE = 300  # So long two servers of one name have to differ. The clock of a server that is corrected looks like another start for a moment.
SAME_START = 5  # Seconds.


def host_in(instance: str) -> str:
    return re.sub(r":\d+$", "", instance).strip("[]")


def short(name: str) -> str:
    return name if watched.is_address(name) else name.split(".")[0]


def domain_of(name: str) -> str:
    return "" if watched.is_address(name) else name.partition(".")[2].lower().rstrip(".")


class Naming:
    """own: the names of this server, with their domains where it has one."""

    def __init__(self, own: Callable[[], Iterable[str]]) -> None:
        self.own = own
        self.nodes: list[Mapping[str, Any]] = []
        self._hosts: dict[str, str] = {}
        self._given: dict[tuple[str, str], str] = {}  # (exporter, name of the server) -> its name here, for those that are not simply cut.
        self._differ: dict[frozenset[str], float] = {}  # Two exporters of one name -> since when they are known to be two servers.

    # --- the names of Slurm ---

    def learn(self, rows: Iterable[Mapping[str, Any]]) -> None:
        """The nodes, as Slurm has just told them."""
        self.nodes = list(rows)
        behind: dict[str, set[str]] = {}
        for row in self.nodes:
            behind.setdefault(short(str(row.get("hostname") or "")), set()).add(str(row["name"]))
        names = {short(str(row["name"])) for row in self.nodes}
        # Several nodes on one server are a cluster to try things. There its name says nothing about the node.
        self._hosts = {host: next(iter(nodes)) for host, nodes in behind.items() if host and len(nodes) == 1 and host not in names}

    def words(self) -> set[str]:
        return {f"{NOTE}{host} {name}" for host, name in list(self._hosts.items())}

    def recall(self, words: Iterable[str]) -> None:
        self._hosts = dict(word.removeprefix(NOTE).split(" ", 1) for word in words if word.startswith(NOTE) and " " in word)

    def hosts(self) -> list[str]:
        return list(self._hosts)

    def in_lists(self, name: str) -> str:
        """The node of Slurm on this server, also while Slurm does not answer. Every other name stays what it is."""
        return self._hosts.get(name, name)

    # --- the names of the servers ---

    def cut(self, name: str) -> str:
        """A name without its domain, for exporters that name their server by themselves."""
        given = {other for (_, whole), other in list(self._given.items()) if whole == name} if "." in name else set()
        return given.pop() if len(given) == 1 else name.split(".")[0]

    def called(self, instance: str, name: str) -> str:
        return self._given.get((instance, name)) or name.split(".")[0]

    def decide(self, names: Mapping[str, str], started: Callable[[], Mapping[str, float]], now: bool = True) -> dict[str, str]:
        """Exporter -> name of its server. names: what each server calls itself. started: when each was switched on, for those that answer; only asked where it matters."""
        groups: dict[str, list[str]] = {}
        for instance, name in sorted(names.items()):
            groups.setdefault(name.split(".")[0], []).append(instance)
        found, starts = {}, None
        for name, group in groups.items():
            if len(group) > 1 and now:
                if starts is None:
                    starts = started()
                for place, one in enumerate(group):
                    for other in group[place + 1:]:
                        self._compare(one, other, names, starts)
                servers: list[list[str]] = []
                for instance in group:
                    same = next((server for server in servers if not any(self._are_two(instance, other) for other in server)), None)
                    servers.append([instance]) if same is None else same.append(instance)
                given = {} if len(servers) == 1 else {instance: its for server, its in zip(servers, self._names_for(name, servers, names)) for instance in server}
                for instance in group:
                    if instance in given:
                        self._given[instance, names[instance]] = given[instance]
                    else:
                        self._given.pop((instance, names[instance]), None)
            found.update({instance: self.called(instance, names[instance]) for instance in group})
        return found

    def _are_two(self, one: str, other: str) -> bool:
        since = self._differ.get(frozenset((one, other)))
        return since is not None and time.time() - since >= SURE

    def _compare(self, one: str, other: str, names: Mapping[str, str], starts: Mapping[str, float]) -> None:
        """One server answers under several addresses with the same time of its start."""
        pair, domains = frozenset((one, other)), {domain_of(names[instance]) for instance in (one, other)} - {""}
        if len(domains) > 1:
            self._differ[pair] = 0.0
        elif one in starts and other in starts:
            # Right after a start one of them may still tell of the time before.
            if abs(starts[one] - starts[other]) <= SAME_START or time.time() - max(starts[one], starts[other]) < SURE:
                self._differ.pop(pair, None)
            else:
                self._differ.setdefault(pair, time.time())

    def _names_for(self, name: str, servers: list[list[str]], names: Mapping[str, str]) -> list[str]:
        """The one of this cluster has the short name. Where nobody can tell which one that is, none has it: no number is better than the one of another server."""
        ours = self._ours(name, servers, names)
        domains = [next((domain for instance in server for domain in (domain_of(names[instance]), domain_of(host_in(instance))) if domain), "").split(".") for server in servers]
        place = next((place for place in range(max(map(len, domains))) if len({words[place] if place < len(words) else "" for words in domains}) > 1), 0)
        given: list[str] = []
        for number, (server, words) in enumerate(zip(servers, domains)):
            host = host_in(server[0])
            label = words[place] if place < len(words) else ""
            new = name if number == ours else f"{name}@{label or re.sub(r'[^A-Za-z0-9-]+', '-', host)}"
            given.append(new if new not in given else f"{name}@{re.sub(r'[^A-Za-z0-9-]+', '-', server[0])}")
        return given

    def _ours(self, name: str, servers: list[list[str]], names: Mapping[str, str]) -> int | None:
        nodes = [row for row in self.nodes if name in {short(str(row["name"])), short(str(row.get("hostname") or ""))}]
        places = {str(row.get(key) or "").lower() for row in nodes for key in ("addr", "hostname")} - {"", name.lower()}
        own = list(self.own())
        domains = {domain_of(one) for one in own} - {""}
        here = {"localhost", "127.0.0.1", "::1"} if name in map(short, own) else set()

        def only(fits: Callable[[str], bool]) -> int | None:
            found = [number for number, server in enumerate(servers) if any(map(fits, server))]
            return found[0] if len(found) == 1 else None

        return next((found for found in (
            only(lambda instance: host_in(instance) in here),
            only(lambda instance: bool({host_in(instance).lower(), names[instance].lower()} & places)),
            only(lambda instance: (domain_of(names[instance]) or domain_of(host_in(instance))) in (domains or {""})),
        ) if found is not None), None)
