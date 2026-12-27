"""Asks a server itself whether it is on. That is done once none of its exporters answers Prometheus any more.

A program that stopped and a server that is off look the same to Prometheus. But a server that is on answers whoever knocks at one
of its ports: it opens it, or it refuses at once. One that is off, or behind a network that is cut, says nothing.
"""

from __future__ import annotations

import errno
import selectors
import socket
import threading
import time
from collections import deque
from collections.abc import Iterable, Mapping
from itertools import chain, zip_longest

try:
    import resource
except ImportError:  # Windows, where nobody is asked.
    resource = None  # type: ignore[assignment]


SSH = 22
# Seconds to wait for a name, for a server, and before SSH is asked as well: the SSH of a server writes down everybody who knocks, and most have answered by then.
NAME_WAIT, WAIT, SSH_AFTER = 2.0, 3.5, 0.5
MOST_AT_ONCE = 800
# A server that refuses is there.
THERE = {0, errno.ECONNREFUSED, errno.ECONNRESET}
ON_ITS_WAY = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EAGAIN}
NOBODY = {errno.ETIMEDOUT, errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN, errno.ENETDOWN}


class Names:
    """The addresses of names. A name server that is away holds up nobody for long, and what it said last still counts."""

    MOST = 50  # So many are asked for at once, also when no answer ever comes.

    def __init__(self) -> None:
        self.known: dict[str, list[str]] = {}
        self._free = threading.Semaphore(self.MOST)

    def _ask(self, name: str) -> None:
        try:
            found = [str(answer[4][0]) for answer in socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)]
        except (OSError, UnicodeError):
            return  # Nobody knows this name, at least not now.
        # One of each kind is enough.
        self.known[name] = [*[one for one in found if ":" not in one][:1], *[one for one in found if ":" in one][:1]]

    def _work(self, waiting: deque[str]) -> None:
        try:
            while waiting:
                self._ask(waiting.popleft())
        except IndexError:
            pass  # Another one took the last.
        finally:
            self._free.release()

    def of(self, names: Iterable[str], wait: float = NAME_WAIT) -> dict[str, list[str]]:
        names, until = set(names), time.monotonic() + wait
        waiting, threads = deque(sorted(names, key=lambda name: name in self.known)), []
        while len(threads) < len(names) and self._free.acquire(blocking=False):
            thread = threading.Thread(target=self._work, args=(waiting,), name="name-of-server", daemon=True)
            try:
                thread.start()
            except RuntimeError:  # The server has no process left for the moment. What was known before still counts.
                self._free.release()
                break
            threads.append(thread)
        for thread in threads:
            thread.join(max(0.0, until - time.monotonic()))
        waiting.clear()
        return {name: self.known[name] for name in names if self.known.get(name)}


NAMES = Names()


def most_at_once() -> int:
    """Half of the files that this program may open. The page needs some for its readers."""
    limit = resource.getrlimit(resource.RLIMIT_NOFILE)[0] if resource else 0
    return MOST_AT_ONCE if limit <= 0 else max(16, min(MOST_AT_ONCE, limit // 2))


def knock(places: Mapping[str, tuple[list[str], list[int]]], wait: float = WAIT) -> dict[str, bool]:
    """Server -> whether it is there, from its addresses and the ports of its exporters. Whoever could not be asked is not in the answer."""
    def of_ports(own: bool) -> list[tuple[str, str, int]]:
        rows = [[(server, address, port) for port in (sorted(set(ports) - {SSH}) if own else [SSH]) for address in addresses] for server, (addresses, ports) in places.items()]
        return [row for row in chain.from_iterable(zip_longest(*rows)) if row]  # Every server gets its first turn before any gets a second one.

    waiting, later = deque(of_ports(True)), of_ports(False)
    begin, most = time.monotonic(), most_at_once()
    there: set[str] = set()
    silent: set[str] = set()

    def note(server: str, outcome: int) -> None:
        if outcome in THERE:
            there.add(server)
        elif outcome in NOBODY:
            silent.add(server)

    with selectors.DefaultSelector() as eyes:
        def close(connection: socket.socket) -> None:
            eyes.unregister(connection)
            connection.close()

        try:
            while (left := begin + wait - time.monotonic()) > 0:
                if later and (left <= wait - SSH_AFTER or not (waiting or eyes.get_map())):
                    waiting.extend(later)
                    later = []
                while waiting and len(eyes.get_map()) < most:
                    server, address, port = waiting.popleft()
                    if server in there or not 0 < port < 65536:
                        continue
                    try:
                        connection = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM)
                    except OSError:
                        break  # No more files. The next look asks again.
                    connection.setblocking(False)
                    try:
                        outcome = connection.connect_ex((address, port))
                    except OSError as exc:  # Such as an address that is none.
                        outcome = exc.errno or errno.EINVAL
                    if outcome in ON_ITS_WAY:
                        eyes.register(connection, selectors.EVENT_WRITE, server)
                    else:
                        connection.close()
                        note(server, outcome)
                if not eyes.get_map():
                    if not (waiting or later):
                        break
                    if not waiting:
                        continue
                for key, _ in eyes.select(min(left, 0.1 if later else 0.5)):
                    connection, server = key.fileobj, key.data
                    note(server, connection.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR))  # type: ignore[union-attr]
                    close(connection)  # type: ignore[arg-type]
                for key in [key for key in list(eyes.get_map().values()) if key.data in there]:
                    close(key.fileobj)  # type: ignore[arg-type]
        finally:
            for key in list(eyes.get_map().values()):
                silent.add(key.data)
                close(key.fileobj)  # type: ignore[arg-type]
    return {server: server in there for server in there | silent}


def ask(places: Mapping[str, tuple[str, list[int]]]) -> dict[str, bool]:
    """The same for a name or an address of each server. Nobody can say anything about one whose name is not known: it is not in the answer."""
    found = {address: [address] for address, _ in places.values() if ":" in address or address.replace(".", "").isdigit()}
    found |= NAMES.of({address for address, _ in places.values()} - found.keys() - {""}) if places else {}
    return knock({server: (found[address], ports) for server, (address, ports) in places.items() if address in found})
