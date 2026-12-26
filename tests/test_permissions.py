"""Checks of permission tables saved by older versions, and of who is still signed in. They need neither root nor Slurm."""

import asyncio
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException, Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import d_aquila  # noqa: E402
from backend.d_aquila import complete_permissions, default_permission_matrix  # noqa: E402

OLD = {
    "dashboard.view": ["admin", "operator", "viewer"],
    "jobs.view": ["admin", "operator", "viewer"],
    "jobs.submit": ["admin", "operator"],
    "approvals.request": ["admin", "operator", "viewer"],
    "access.manage": ["admin"],
}


class SavedPermissions(unittest.TestCase):
    def test_nothing_saved_gives_the_defaults(self):
        self.assertEqual(complete_permissions({}), default_permission_matrix())

    def test_old_table_keeps_viewing_and_does_not_open_submitting(self):
        table = complete_permissions(OLD)
        for key in ("dashboard.view", "jobs.view", "approvals.request"):
            self.assertIn("user", table[key], key)
        self.assertNotIn("user", table["jobs.submit"])
        self.assertNotIn("user", table["ops.view"])
        self.assertIn("user", table["racks.view"])

    def test_opening_submitting_later_keeps_viewing(self):
        table = complete_permissions(OLD)
        table["jobs.submit"] = [*table["jobs.submit"], "user"]
        again = complete_permissions(table)
        self.assertEqual(again, table)
        self.assertIn("user", again["jobs.view"])

    def test_shutting_everyone_out_is_respected(self):
        table = {key: ["admin"] for key in default_permission_matrix()}
        self.assertEqual(complete_permissions(table), table)


class SignedIn(unittest.TestCase):
    def setUp(self):
        self.gone = mock.Mock(return_value=False)
        for target, name, value in (
            (d_aquila, "AUTH_MODE", "pam"), (d_aquila, "SESSIONS", {"token": {"username": "hana", "expires_at": time.time() + 3600}}),
            (d_aquila, "may_enter", lambda user: user == "hana"), (d_aquila.accounts, "is_gone", self.gone),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_an_account_that_is_gone_ends_the_session(self):
        """Whoever gets the same name later is another person. While nobody can be asked, nothing ends: just then somebody has to look."""
        self.assertEqual(d_aquila.session_user("token"), "hana")
        self.gone.side_effect = HTTPException(status_code=503, detail="nobody answers")
        self.assertEqual(d_aquila.session_user("token"), "hana")
        self.gone.side_effect, self.gone.return_value = None, True
        self.assertIsNone(d_aquila.session_user("token"))
        self.gone.return_value = False
        self.assertIsNone(d_aquila.session_user("token"))

    def test_a_role_that_nobody_can_prove_right_now_comes_back(self):
        """A screen on the wall has nobody who signs in again."""
        with mock.patch.object(d_aquila, "may_enter", return_value=False):
            self.assertIsNone(d_aquila.session_user("token"))
        self.assertEqual(d_aquila.session_user("token"), "hana")

    def test_its_own_time_ends_it(self):
        d_aquila.SESSIONS["token"]["expires_at"] = time.time() - 1
        self.assertIsNone(d_aquila.session_user("token"))
        self.assertEqual(d_aquila.SESSIONS, {})

    def test_a_notebook_never_holds_up_the_others(self):
        """The question about the account can take seconds. All pages share the one thread in which the answers begin."""
        asked = []
        self.gone.side_effect = lambda name: asked.append(threading.get_ident()) or True
        request = Request({"type": "http", "method": "GET", "path": "/jupyter/1/lab", "headers": [(b"cookie", f"{d_aquila.SESSION_COOKIE}=token".encode())], "query_string": b""})
        d_aquila.SESSIONS["other"] = dict(d_aquila.SESSIONS["token"])
        socket = mock.Mock(cookies={d_aquila.SESSION_COOKIE: "other"}, headers={}, close=mock.AsyncMock())

        async def both():
            answer = await d_aquila.jupyter_http("1", request)
            await d_aquila.jupyter_websocket(socket, "1")
            return answer.status_code
        self.assertEqual(asyncio.run(both()), 401)
        socket.close.assert_awaited_once_with(code=1008)
        self.assertEqual((len(asked), threading.get_ident() in asked), (2, False))


if __name__ == "__main__":
    unittest.main()
