"""Checks of account lookup and login that need no LDAP server. They need Linux, but not root."""

import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import accounts, host_login  # noqa: E402

PASSWD = {
    "alice": "alice:*:1000:1000:Alice:/home/alice:/bin/bash",
    "1000": "alice:*:1000:1000:Alice:/home/alice:/bin/bash",
    "20231234": None,  # As a uid it does not exist.
    "7001": "20231234:*:7001:7000:Student:/home/20231234:/bin/bash",
    "hana@example.com": "hana:*:7002:7000:Hana:/home/hana:/bin/bash",
    "hana": "hana:*:7002:7000:Hana:/home/hana:/bin/bash",
    "kiosk": "kiosk:*:7003:7000:Kiosk:/home/kiosk:/usr/sbin/nologin",
}
UIDS = {"20231234": "7001", "1000": "1000"}
GROUPS = {"1000": "alice:*:1000:", "7000": "domain users:*:7000:hana,20231234", "7100": "hpc-admins:*:7100:hana"}


class FakeServer:
    """Answers like getent and id do."""

    def __init__(self):
        self.calls = 0
        self.login = "ok"
        self.checked = []

    def __call__(self, command, request=b"", timeout=0):
        self.calls += 1
        key = command[-1]
        if command[:2] == ["getent", "passwd"]:
            text = PASSWD.get(key) or ""
        elif command[:2] == ["id", "-u"]:
            text = UIDS.get(key, "")
        elif command[:2] == ["id", "-G"]:
            text = {"alice": "1000", "hana": "7000 7100"}.get(key, "7000")
        else:
            text = "\n".join(GROUPS[gid] for gid in command[3:] if gid in GROUPS)
        return subprocess.CompletedProcess(command, 0 if text else 2, text.encode() + b"\n", b"")

    def helper(self, python, request, timeout):
        self.checked.append(request["user"])
        return {"result": self.login}


class Accounts(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        accounts._cache.clear()
        for name, value in (
            ("on_server", self.server),
            ("_run_login_helper", self.server.helper),
            ("pam_service", lambda: "sshd"),
        ):
            patch = mock.patch.object(accounts, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def refused(self, status, *args):
        with self.assertRaises(HTTPException) as caught:
            accounts.sign_in(*args)
        self.assertEqual(caught.exception.status_code, status)

    def test_groups_come_with_their_names(self):
        hana = accounts.lookup_account("hana")
        self.assertEqual((hana.uid, hana.groups), (7002, (7000, 7100)))
        self.assertEqual(hana.group_names, ("domain users", "hpc-admins"))

    def test_a_number_is_a_name_and_never_a_uid(self):
        self.assertEqual(accounts.lookup_account("20231234").uid, 7001)
        self.assertIsNone(accounts.find("1000"))

    def test_odd_names_are_not_even_asked_about(self):
        for name in ("", "-u", "+1000", " alice", "a:b", "../alice", "alice\nroot", "x" * 121):
            self.assertIsNone(accounts.find(name), name)
            self.refused(401, name, "secret")
        self.assertEqual((self.server.calls, self.server.checked), (0, []))

    def test_login_uses_the_name_the_server_knows(self):
        self.assertEqual(accounts.sign_in("hana@example.com", "secret"), "hana")
        self.assertEqual(self.server.checked, ["hana"])

    def test_unknown_people_never_get_in(self):
        self.refused(401, "nobody-here", "secret")
        self.assertEqual(self.server.checked, ["nobody-here"])

    def test_refusals(self):
        for result, status in (("wrong", 401), ("refused", 403), ("renew", 403), ("more", 403), ("unavailable", 503), ("error", 503)):
            self.server.login = result
            self.refused(status, "alice", "secret")

    def test_account_without_a_login_shell_stays_out(self):
        self.refused(403, "kiosk", "secret")

    def test_lookups_are_kept_but_a_login_asks_again(self):
        accounts.find("alice")
        before = self.server.calls
        accounts.find("alice")
        self.assertEqual(self.server.calls, before)
        accounts.sign_in("alice", "secret")
        self.assertGreater(self.server.calls, before)


class Directory:
    """A server with its own files and an LDAP server that may be out of reach."""

    FILES = {"passwd": ["root:x:0:0::/root:/bin/bash", "kim:x:1000:1000::/home/kim:/bin/bash"], "group": ["root:x:0:", "sudo:x:27:kim", "kim:x:1000:"]}

    def __init__(self):
        self.state = "up"
        self.nscd = []  # The groups that nscd remembers. Nobody asks it when getent is told where to look.
        self.ldap = {"passwd": ["hana:x:20001:20001::/home/hana:/bin/bash"], "group": ["hana:x:20001:", "hpc-admins:x:20100:hana,kim", "users2:x:20200:hana"]}

    def __call__(self, command, request=b"", timeout=20, secrets=None):
        nscd = [] if command[1] == "-s" else self.nscd
        command = [word for word in command if word not in {"-s", "group:files ldap"}]
        book, wanted = command[1], command[3:]
        if command[0] == "id":
            book, wanted = "group", []
        rows = self.FILES[book] + (self.ldap[book] if self.state == "up" else nscd if book == "group" else [])
        if command[0] == "id":
            person = next(row.split(":") for row in self.FILES["passwd"] + self.ldap["passwd"] if row.startswith(command[-1] + ":"))
            text = " ".join([person[3], *(row.split(":")[2] for row in rows if person[0] in row.split(":")[3].split(","))])
        else:
            text = "\n".join(row for row in rows if {row.split(":")[0], row.split(":")[2]} & set(wanted))
        # id asks the directory for more groups of a local account too, so it waits as well.
        if self.state == "hangs" and (command[0] == "id" or not text):
            raise HTTPException(status_code=503, detail="late")
        return subprocess.CompletedProcess(command, 0 if text else 2, text.encode(), b"")


class AccountServerAway(unittest.TestCase):
    """Just when something is broken, whoever is signed in must be able to look."""

    def setUp(self):
        self.server, self.minutes, self.looks_in = Directory(), 0.0, accounts._looks_in
        accounts._cache.clear()
        start = accounts.time.monotonic()
        for target, name, value in (
            (accounts, "on_server", self.server),
            (accounts, "_own_names", lambda file: {row.split(":")[0] for row in Directory.FILES[file]}),
            (accounts, "_looks_in", lambda book: "files ldap"),
            (accounts.time, "monotonic", lambda: start + self.minutes * 60),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(accounts._cache.clear)
        accounts.find("hana"), accounts.find("kim")

    def groups(self, name, minutes):
        self.minutes += minutes
        account = accounts.find(name)
        return set(account.group_names) if account else None

    def test_they_stay_who_they_were(self):
        for state in ("refuses", "hangs"):
            self.server.state = state
            self.assertEqual(self.groups("hana", 2), {"hana", "hpc-admins", "users2"}, state)
            self.assertEqual(self.groups("hana", 120), {"hana", "hpc-admins", "users2"}, state)
            self.assertEqual(self.groups("kim", 0), {"kim", "sudo", "hpc-admins"}, state)
            self.server.state = "up"
            self.groups("hana", 2), self.groups("kim", 0)

    def test_not_for_ever(self):
        self.server.state = "refuses"
        self.groups("hana", 2)
        self.assertIsNone(self.groups("hana", 9 * 60))

    def test_a_real_change_counts_within_a_minute(self):
        self.server.ldap["group"][1] = "hpc-admins:x:20100:kim"
        self.assertEqual(self.groups("hana", 2), {"hana", "users2"})
        self.server.ldap["passwd"].clear()
        self.assertIsNone(self.groups("hana", 2))
        self.server.ldap["group"][1] = "hpc-admins:x:20100:"
        self.assertEqual(self.groups("kim", 0), {"kim", "sudo"})

    def test_a_deleted_group_does_not_look_like_an_outage_for_long(self):
        del self.server.ldap["group"][1]
        self.assertEqual(self.groups("hana", 2), {"hana", "users2"})
        self.assertIn("hpc-admins", self.groups("kim", 0))  # For somebody without another group of the directory nobody can tell.
        self.assertEqual(self.groups("kim", 20), {"kim", "sudo"})

    def test_an_account_of_the_server_itself_is_gone_at_once(self):
        with mock.patch.dict(Directory.FILES, {"passwd": Directory.FILES["passwd"][:1], "group": Directory.FILES["group"][:1]}):
            self.assertIsNone(self.groups("kim", 2))

    def test_whoever_nobody_can_ask_about_is_not_gone(self):
        """Hana has no group of the directory besides her own. An account that was deleted looks the same, so she keeps her groups for a short time only, and her session for all of it."""
        self.server.ldap["group"] = ["hana:x:20001:"]
        self.groups("hana", 2)
        self.server.state = "refuses"
        self.assertEqual((self.groups("hana", 2), accounts.is_gone("hana")), ({"hana"}, False))
        for minutes in (20, 300, 600):
            self.assertEqual((self.groups("hana", minutes), accounts.is_gone("hana")), (None, False), minutes)
        self.server.state = "up"
        self.assertEqual((self.groups("hana", 2), accounts.is_gone("hana")), ({"hana"}, False))

    def test_what_nscd_remembers_is_no_sign_of_the_directory(self):
        """It forgets people after ten minutes and groups after an hour. In between hana looks like somebody who was deleted."""
        self.server.state, self.server.nscd = "refuses", self.server.ldap["group"]
        self.assertEqual((self.groups("hana", 12), accounts.is_gone("hana")), ({"hana", "hpc-admins", "users2"}, False))
        self.server.nscd = []
        self.assertEqual((self.groups("hana", 60), accounts.is_gone("hana")), ({"hana", "hpc-admins", "users2"}, False))
        self.server.state, self.server.nscd = "up", self.server.ldap["group"]
        self.server.ldap["passwd"].clear()
        self.assertEqual((self.groups("hana", 2), accounts.is_gone("hana")), (None, True))

    def test_where_the_server_looks(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(accounts, "host_root", lambda: root):
            looks_in = self.looks_in
            self.assertEqual(looks_in("group"), "")
            (Path(root) / "etc").mkdir()
            (Path(root) / "etc/nsswitch.conf").write_text("# group: nis\npasswd:  files sss\ngroup:\tfiles [SUCCESS=merge] systemd sss # as authselect wrote it\nnetgroup: nis\n", encoding="utf-8")
            self.assertEqual((looks_in("group"), looks_in("passwd"), looks_in("shadow")), ("files [SUCCESS=merge] systemd sss", "files sss", ""))

    def test_who_is_gone_stays_gone(self):
        self.server.ldap["passwd"].clear()
        self.minutes += 2
        self.assertTrue(accounts.is_gone("hana"))
        for state in ("refuses", "hangs"):  # The directory says nothing now. What it said before still counts.
            self.server.state = state
            self.minutes += 20
            self.assertTrue(accounts.is_gone("hana"), state)
        self.server.state = "up"
        self.server.ldap["passwd"].append("hana:x:20009:20001::/home/hana:/bin/bash")
        self.minutes += 2
        self.assertFalse(accounts.is_gone("hana"))
        self.assertEqual(accounts.find("hana").uid, 20009)

    def test_a_page_that_is_still_open_does_not_ask_with_every_question(self):
        self.server.ldap["passwd"].clear()
        self.minutes += 2
        self.assertTrue(accounts.is_gone("hana"))
        with mock.patch.object(accounts, "on_server", side_effect=AssertionError("asked again")):
            self.assertTrue(accounts.is_gone("hana"))
            self.assertIsNone(accounts.find("hana"))

    def test_a_question_that_could_not_be_asked_is_no_answer(self):
        """chroot says 125 to 127 when it cannot start the program, and below 0 the kernel ended it for want of memory."""
        for code in (125, 127, -9):
            with mock.patch.object(accounts, "on_server", lambda command: subprocess.CompletedProcess(command, code, b"", b"")):
                self.assertEqual(self.groups("kim", 2), {"kim", "sudo", "hpc-admins"}, code)
                self.assertFalse(accounts.is_gone("kim"))
                with self.assertRaises(HTTPException) as caught:
                    accounts.find("somebody-new")
                self.assertEqual(caught.exception.status_code, 503)

    def test_a_sign_in_that_fails_meanwhile_ends_no_session(self):
        self.server.state = "refuses"
        self.assertIsNone(accounts.find("hana", fresh=True))
        self.assertIn("hpc-admins", self.groups("hana", 2))

    def test_nobody_waits_long(self):
        ready = threading.Event()
        self.addCleanup(ready.set)
        hana = accounts.find("hana")
        with mock.patch.object(accounts, "_find", lambda name: ready.wait(20) and hana), mock.patch.object(accounts, "PATIENCE", 0.05):
            begin = time.perf_counter()
            self.assertIn("hpc-admins", self.groups("hana", 2))
            self.assertIn("hpc-admins", self.groups("hana", 0))
            self.assertLess(time.perf_counter() - begin, 2)
            ready.set()
            accounts._asking["hana"].join(5)


class Checker(unittest.TestCase):
    def test_a_failed_check_does_not_give_up_pam(self):
        answers = [{"result": "ready", "service": "sshd"}, {"result": "error"}]
        fresh = {"python": None, "service": "", "expires_at": 0.0}
        with mock.patch.object(accounts, "_checker", fresh), \
                mock.patch.object(accounts, "host_root", lambda: ""), \
                mock.patch.object(accounts, "_run_login_helper", lambda *_: answers.pop(0)):
            self.assertEqual(accounts.pam_service(), "sshd")
            fresh["expires_at"] = 0.0
            self.assertEqual(accounts.pam_service(), "sshd")
        self.assertEqual(answers, [])


class FakePam:
    """A PAM library that asks the given questions, one after the other."""

    def __init__(self, questions, account=0, final_user=None):
        self.questions, self.account, self.final_user = questions, account, final_user
        self.answers = []

    def pam_start(self, service, user, conversation, handle):
        self.user, self.conversation = user, conversation._obj
        return 0

    def pam_authenticate(self, handle, flags):
        for style, text in self.questions:
            message = host_login.Message(style, text)
            responses = ctypes.POINTER(host_login.Response)()
            code = self.conversation.talk(1, ctypes.pointer(ctypes.pointer(message)), ctypes.pointer(responses), None)
            if code:
                return 7
            if style == host_login.ECHO_OFF:
                self.answers.append(ctypes.string_at(responses[0].text))
        return 0 if all(answer == b"secret" for answer in self.answers) else 7

    def pam_acct_mgmt(self, handle, flags):
        return self.account

    def pam_get_item(self, handle, item, value):
        value._obj.value = self.final_user or self.user

    def pam_set_item(self, *_):
        return 0

    def pam_end(self, *_):
        return 0


@unittest.skipIf(os.name == "nt", "PAM exists on Linux only")
class Questions(unittest.TestCase):
    def result(self, *questions, password=b"secret", **options):
        return host_login.check_password(FakePam(questions, **options), "sshd", b"hana", password, b"")[0]

    def test_password_questions_are_answered(self):
        self.assertEqual(self.result((1, b"Password: ")), "ok")
        self.assertEqual(self.result((4, b"Welcome"), (1, "암호: ".encode())), "ok")
        self.assertEqual(self.result((1, b"Password: "), (1, b"LDAP Password: ")), "ok")
        self.assertEqual(self.result((1, b"Password: "), password=b"other"), "wrong")

    def test_a_second_factor_is_never_given_the_password(self):
        for question in ((1, b"Verification code: "), (1, b"One-time password (OATH): "), (2, b"Token: "), (1, b"PIN: ")):
            self.assertEqual(self.result((1, b"Password: "), question), "more", question)
        self.assertEqual(self.result((1, b"Verification code: ")), "more")

    def test_rules_after_the_password(self):
        self.assertEqual(self.result((1, b"Password: "), account=13), "refused")
        self.assertEqual(self.result((1, b"Password: "), account=6), "refused")
        self.assertEqual(self.result((1, b"Password: "), account=12), "renew")

    def test_login_that_turns_into_someone_else_fails(self):
        self.assertEqual(self.result((1, b"Password: "), final_user=b"root"), "error")


class LoginHelper(unittest.TestCase):
    def test_session_rules_follow_includes(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "sshd").write_text("auth required a.so\n@include common\nsession include shared # note\n")
            Path(folder, "common").write_text("-session [default=1 ignore=ignore] pam_x.so\n")
            Path(folder, "shared").write_text("session optional pam_mkhomedir.so umask=0027\nsession include shared\n")
            join = os.path.join
            with mock.patch.object(host_login.os.path, "join", lambda _, name: join(folder, name)):
                rules = [" ".join(words) for words in host_login.session_rules("sshd")]
        self.assertEqual(rules[0], "-session [default=1 ignore=ignore] pam_x.so")
        self.assertIn("session optional pam_mkhomedir.so umask=0027", rules)

    def test_helper_has_no_syntax_newer_than_python_2(self):
        text = Path(host_login.__file__).read_text(encoding="utf-8")
        for sign in ('f"', "f'", "nonlocal", ":=", "yield from", "async "):
            self.assertNotIn(sign, text)


if __name__ == "__main__":
    unittest.main()
