"""Checks of the limit on wrong passwords. They need neither Slurm nor root."""

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import login_guard  # noqa: E402


class Limits(unittest.TestCase):
    def setUp(self):
        self.guard = login_guard.LoginGuard()
        self.now = 1000.0
        clock = mock.patch.object(login_guard.time, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def attempt(self, name="hana", peer="a", status=401):
        """Try once and return the status. 200 is the right password, 503 a problem of the server."""
        try:
            with self.guard.attempt(name, peer):
                if status != 200:
                    raise HTTPException(status_code=status, detail="x")
        except HTTPException as exc:
            return exc.status_code
        return 200

    def test_five_mistakes_and_a_wait(self):
        for _ in range(5):
            self.assertEqual(self.attempt(), 401)
            self.now += 60
        self.assertEqual(self.attempt(status=200), 429)
        with self.assertRaises(HTTPException) as refusal, self.guard.attempt("hana", "a"):
            pass
        self.assertIn("5분", refusal.exception.detail)
        self.assertEqual(refusal.exception.headers["Retry-After"], "300")
        self.assertEqual(self.attempt(peer="b", status=200), 200, "other addresses still work")
        self.assertEqual(self.attempt(name="alice", status=200), 200, "other people still work")
        self.now += 301
        self.assertEqual(self.attempt(status=200), 200)

    def test_the_right_password_clears_the_count(self):
        for _ in range(3):
            for _ in range(4):
                self.assertEqual(self.attempt(), 401)
            self.assertEqual(self.attempt(status=200), 200)

    def test_only_wrong_passwords_count(self):
        for status in (403, 503) * 10:
            self.assertEqual(self.attempt(status=status), status)
        self.assertEqual(self.attempt(status=200), 200)

    def test_one_person_from_many_addresses(self):
        statuses = [self.attempt(peer=str(number)) for number in range(25)]
        self.assertEqual(statuses, [401] * 20 + [429] * 5)

    def test_many_people_from_one_address(self):
        statuses = [self.attempt(name=str(number)) for number in range(55)]
        self.assertEqual(statuses, [401] * 50 + [429] * 5)
        self.assertEqual(self.attempt(name="hana", peer="b", status=200), 200)

    def test_one_person_on_the_server_does_not_shut_out_all_who_come_through_a_tunnel(self):
        for here in ("127.0.0.1", "::1"):
            self.assertEqual({self.attempt(name=f"{here}-{number}", peer=here) for number in range(120)}, {401})
            self.assertEqual(self.attempt(peer=here, status=200), 200)
        self.assertEqual([self.attempt(name="alice", peer="127.0.0.1") for _ in range(6)], [401] * 5 + [429])  # The limit of each person stays.


class ManyAtOnce(unittest.TestCase):
    def together(self, guard, count, status, expected=1):
        """Start `count` checks at once and return their statuses and how many ran side by side.

        Each check takes until `expected` of them are running, so a slow machine gives the same answer.
        """
        results, running, most, lock, enough = [], 0, 0, threading.Lock(), threading.Event()

        def one():
            nonlocal running, most
            try:
                with guard.attempt("hana", "a"):
                    with lock:
                        running += 1
                        most = max(most, running)
                        if most >= expected:
                            enough.set()
                    enough.wait(10)
                    time.sleep(0.1)  # One too many would come in now.
                    with lock:
                        running -= 1
                    if status != 200:
                        raise HTTPException(status_code=status, detail="x")
                results.append(200)
            except HTTPException as exc:
                results.append(exc.status_code)

        threads = [threading.Thread(target=one) for _ in range(count)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        return sorted(results), most

    def test_a_shared_account(self):
        self.assertEqual(self.together(login_guard.LoginGuard(), 30, 200, expected=30), ([200] * 30, 30))

    def test_right_passwords_wait_for_their_turn_after_a_mistake(self):
        guard = login_guard.LoginGuard()
        self.together(guard, 1, 401)
        results, most = self.together(guard, 20, 200, expected=4)
        self.assertEqual(results, [200] * 20)
        self.assertGreaterEqual(most, 4)

    def test_guessing(self):
        guard = login_guard.LoginGuard()
        self.together(guard, 1, 401)
        self.assertEqual(self.together(guard, 10, 401, expected=4), ([401] * 4 + [429] * 6, 4))
        self.assertEqual(self.together(guard, 3, 200)[0], [429] * 3)


if __name__ == "__main__":
    unittest.main()
