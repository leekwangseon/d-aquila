from __future__ import annotations

import errno
import socket
import threading
import time
import unittest
from unittest import mock

from backend import reach


class KnockTests(unittest.TestCase):
    """Real connections, but only within this server. The address of a server that is off is 192.0.2.1, which nobody has."""

    def setUp(self):
        self.door = socket.socket()
        self.addCleanup(self.door.close)
        self.door.bind(("127.0.0.1", 0))
        self.door.listen(20)
        self.port = self.door.getsockname()[1]
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            self.closed = other.getsockname()[1]

    def test_a_server_that_opens_or_refuses_is_there(self):
        self.assertEqual(reach.knock({"open": (["127.0.0.1"], [self.port]), "refuses": (["127.0.0.1"], [self.closed])}), {"open": True, "refuses": True})

    def test_many_at_once_need_no_longer_than_one(self):
        places = {f"n{number}": ([f"192.0.2.{number % 250 + 1}"], [9100, 9400]) for number in range(300)} | {"here": (["127.0.0.1"], [self.closed])}
        begin = time.monotonic()
        found = reach.knock(places, wait=0.8)
        self.assertLess(time.monotonic() - begin, 5)
        self.assertEqual((len(found), found["here"], sum(found.values())), (301, True, 1))

    def test_one_port_that_answers_is_enough(self):
        self.assertEqual(reach.knock({"n1": (["192.0.2.1", "127.0.0.1"], [self.closed])}, wait=0.8), {"n1": True})

    def test_ssh_is_only_asked_when_nothing_else_answers(self):
        asked, connect = [], socket.socket.connect_ex

        class Spy(socket.socket):
            def connect_ex(self, place):
                asked.append(place[1])
                return connect(self, place)

        with mock.patch.object(reach.socket, "socket", Spy):
            reach.knock({"n1": (["127.0.0.1"], [self.closed])})
            self.assertEqual(asked, [self.closed])
            reach.knock({"n1": (["192.0.2.1"], [9100])}, wait=0.8)
        self.assertEqual(asked[1:], [9100, 22])

    def test_what_says_nothing_about_the_server(self):
        # Without a port, with an address that is none, and where this server itself may not ask.
        self.assertEqual(reach.knock({"n1": ([], [9100]), "n2": (["bad"], [70000])}, wait=0.3), {})
        with mock.patch.object(socket.socket, "connect_ex", return_value=errno.EPERM):
            self.assertEqual(reach.knock({"n1": (["127.0.0.1"], [9100])}, wait=0.3), {})
        with mock.patch.object(socket.socket, "connect_ex", return_value=errno.EHOSTUNREACH):
            self.assertEqual(reach.knock({"n1": (["127.0.0.1"], [9100])}, wait=0.3), {"n1": False})

    def test_names(self):
        def look_up(name, *_args, **_more):
            if name == "slow":
                wait.wait(5)
            if name == "nas01" and not gone:
                return [(0, 0, 0, "", ("127.0.0.1", 0)), (0, 0, 0, "", ("127.0.0.9", 0)), (0, 0, 0, "", ("::1", 0, 0, 0))]
            raise socket.gaierror(-2, "Name or service not known")

        wait, gone, names = threading.Event(), [], reach.Names()
        self.addCleanup(wait.set)
        with mock.patch.object(reach.socket, "getaddrinfo", look_up), mock.patch.object(reach, "NAMES", names):
            self.assertEqual(names.of(["nas01", "nobody"], 2), {"nas01": ["127.0.0.1", "::1"]})
            gone.append(1)  # The name server is away. What it said last still counts.
            begin = time.monotonic()
            self.assertEqual(names.of(["nas01", "slow", "nobody"], 0.2), {"nas01": ["127.0.0.1", "::1"]})
            self.assertLess(time.monotonic() - begin, 2)
            self.assertEqual(reach.ask({"a": ("nas01", [self.port]), "b": ("nobody", [1]), "c": ("", [1]), "d": ("127.0.0.1", [self.port])}), {"a": True, "d": True})
        self.assertEqual(reach.ask({}), {})

    def test_a_server_without_a_process_left_asks_for_the_names_later(self):
        names = reach.Names()
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            for _ in range(names.MOST + 1):
                self.assertEqual(names.of(["nas01"], 0), {})
        with mock.patch.object(reach.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("127.0.0.1", 0))]):
            self.assertEqual(names.of(["nas01"], 5), {"nas01": ["127.0.0.1"]})
