"""Checks of the files that D-aquila keeps for itself: damaged, half written, on a disk that is full. They need neither root nor Slurm."""

from __future__ import annotations

import errno
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import alerts, d_aquila, metrics_history, own_files

try:
    import resource
except ImportError:  # Windows
    resource = None

FULL = OSError(errno.ENOSPC, "No space left on device")


class InAFolder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def room(self, size: int):
        """No file can grow beyond this, as if the disk ended there."""
        before = resource.getrlimit(resource.RLIMIT_FSIZE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_FSIZE, before)
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, before[1]))
        return lambda: resource.setrlimit(resource.RLIMIT_FSIZE, before)


class Settings(InAFolder):
    def setUp(self):
        super().setUp()
        self.path = self.folder / "d-aquila-config.json"
        for name, value in {"GENERATED_DIR": self.folder, "CONFIG_PATH": self.path, "RUNTIME_CONFIG": {}}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def start(self) -> dict:
        d_aquila.RUNTIME_CONFIG.clear()
        d_aquila.RUNTIME_CONFIG.update(d_aquila.load_runtime_config())
        return d_aquila.RUNTIME_CONFIG

    def saved(self) -> dict:
        self.start()["alert_channels"].update(smtp_host="mail.example.org", recipients=["alice@example.org"])
        d_aquila.save_runtime_config()
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_a_damaged_file_costs_nothing(self):
        for damaged in ("", '{"site": {"name": "Ha', "[]", '{"access_model": [1]}', '{"alert_channels": "none"}', "\x00" * 4096):
            with self.subTest(damaged[:20]), self.assertLogs("uvicorn.error", "WARNING"):
                self.saved()
                self.path.write_text(damaged, encoding="utf-8")
                self.assertEqual(self.start()["alert_channels"]["recipients"], ["alice@example.org"])
                self.assertEqual(d_aquila.RUNTIME_CONFIG["restored"]["from"], "copy")
                self.assertEqual((self.folder / "d-aquila-config.broken.json").read_text(encoding="utf-8"), damaged)

    def test_a_file_that_is_gone_comes_back_too(self):
        """On a full disk the damaged file was put aside, and nothing could be written in its place."""
        self.saved()
        self.path.write_text("{", encoding="utf-8")
        for _ in range(2):
            with self.assertLogs("uvicorn.error", "WARNING"):
                self.assertEqual(self.start()["alert_channels"]["recipients"], ["alice@example.org"])
            self.assertFalse(self.path.exists())

    def test_without_a_copy_it_says_that_everything_is_gone(self):
        self.path.write_text("{", encoding="utf-8")
        with self.assertLogs("uvicorn.error", "ERROR"):
            self.assertEqual(self.start()["restored"]["from"], "nothing")
        self.assertEqual(d_aquila.RUNTIME_CONFIG["job_templates"], d_aquila.default_templates())

    def test_what_happened_is_known_after_the_next_restart(self):
        self.saved()
        self.path.write_text("{", encoding="utf-8")
        with self.assertLogs("uvicorn.error", "WARNING"):
            when = self.start()["restored"]["time"]
        d_aquila.save_runtime_config()
        self.assertEqual(self.start()["restored"], {"from": "copy", "time": when})

    def test_settings_of_an_older_version_get_their_copy_at_the_start(self):
        self.path.write_text('{"site": {"name": "Hall 2"}}', encoding="utf-8")
        self.assertEqual(self.start()["restored"], {})
        self.path.write_text("", encoding="utf-8")
        with self.assertLogs("uvicorn.error", "WARNING"):
            self.assertEqual(self.start()["site"], {"name": "Hall 2"})

    @unittest.skipIf(os.name == "nt", "Windows has other rights")
    def test_nobody_else_can_read_them(self):
        self.saved()
        for file in self.folder.iterdir():
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600, file.name)


class GrowingList(InAFolder):
    def setUp(self):
        super().setUp()
        self.lines, self.path = own_files.Lines(), self.folder / "audit.log"

    def test_what_could_not_be_written_comes_later_and_in_order(self):
        self.lines.add(self.path, "one")
        with mock.patch.object(Path, "open", side_effect=FULL), self.assertLogs("uvicorn.error", "WARNING"):
            self.lines.add(self.path, "two")
            self.lines.add(self.path, "three")
        self.assertIn("No space", self.lines.trouble)
        self.lines.add(self.path, "four")
        self.assertEqual((self.path.read_text(), self.lines.trouble), ("one\ntwo\nthree\nfour\n", ""))

    @unittest.skipUnless(resource, "only on Linux")
    def test_no_half_line_stays(self):
        self.lines.add(self.path, "one")
        more = self.room(10)
        with self.assertLogs("uvicorn.error", "WARNING"):
            self.lines.add(self.path, "a longer line")
        self.assertEqual(self.path.read_text(), "one\n")
        more()
        self.lines.add(self.path, "two")
        self.assertEqual(self.path.read_text(), "one\na longer line\ntwo\n")


class Databases(InAFolder):
    @unittest.skipIf(os.name == "nt", "Windows has other rights")
    def test_nobody_else_can_read_the_records(self):
        path = self.folder / "metrics.sqlite3"
        path.touch(mode=0o644)
        path.chmod(0o644)
        history = metrics_history.History(path)
        self.addCleanup(history.close)
        history.add({"cpu": 1.0})
        self.assertEqual({stat.S_IMODE(file.stat().st_mode) for file in self.folder.iterdir()}, {0o600})
        self.assertEqual(len(list(self.folder.iterdir())), 3)

    def test_graphs_that_are_damaged_start_again(self):
        path = self.folder / "metrics.sqlite3"
        path.write_bytes(b"this is no database" * 400)
        history = metrics_history.History(path)
        self.addCleanup(history.close)
        with self.assertLogs("uvicorn.error", "WARNING"):
            history.add({"cpu": 1.0}, 1_800_000_000)
        self.assertEqual([values for _, values in history.rows(0)], [{"cpu": 1.0}])
        self.assertTrue(path.with_suffix(".broken").read_bytes().startswith(b"this is no database"))

    def test_a_full_disk_is_told_and_ends(self):
        history = metrics_history.History(self.folder / "metrics.sqlite3")
        self.addCleanup(history.close)
        with mock.patch.object(history, "_add", side_effect=sqlite3.OperationalError("database or disk is full")), self.assertRaises(sqlite3.Error):
            history.add({"cpu": 1.0})
        self.assertIn("가득 찼습니다", own_files.in_words(history.trouble))
        history.add({"cpu": 1.0})
        self.assertEqual(history.trouble, "")


class Judged(unittest.TestCase):
    def judge(self, writing="", restored=None, report=None, now=1_800_000_000.0, copy="", damaged=None):
        return own_files.judge_own(writing, restored or {}, report, now, lambda seconds: "12월 1일 08:00", copy, damaged)

    def bad(self, **what):
        return [(problem.place, alerts.is_urgent(problem.key)) for problem in self.judge(**what).bad]

    def test_nothing_is_wrong(self):
        found = self.judge()
        self.assertEqual((found.bad, found.good), ([], {"aquila.trouble:writing", "aquila.trouble:copy weak", "aquila.trouble:report weak"}))

    def test_a_night_without_a_copy(self):
        self.assertEqual(self.bad(copy="디스크에 남은 공간이 부족합니다."), [("copy weak", False)])
        self.assertEqual(self.bad(copy="디스크에 남은 공간이 부족합니다.", writing="disk is full"), [("writing", True)])  # One thing to do, so one message.

    def test_a_file_that_nobody_can_read_any_more(self):
        self.assertEqual(self.bad(damaged=["ledger.sqlite3"]), [("damaged weak", False)])
        self.assertIn("ledger.sqlite3", self.judge(damaged=["ledger.sqlite3"]).bad[0].detail)
        self.assertIn("aquila.trouble:damaged weak", self.judge(damaged=[]).good)

    def test_a_full_disk(self):
        self.assertEqual(self.bad(writing="[Errno 28] No space left on device"), [("writing", True)])
        self.assertIn("읽기 전용", self.judge(writing="attempt to write a readonly database").bad[0].detail)
        self.assertIn("database is locked", self.judge(writing="database is locked").bad[0].detail)

    def test_settings_that_came_back_from_the_copy_wake_nobody(self):
        now = 1_800_000_000.0
        self.assertEqual(self.bad(restored={"from": "copy", "time": now - 60}), [("settings weak", False)])
        self.assertEqual(self.bad(restored={"from": "nothing", "time": now - 60}), [("settings", True)])
        found = self.judge(restored={"from": "copy", "time": now - 4 * 86400})
        self.assertEqual((found.bad, found.gone), ([], {"aquila.trouble:settings", "aquila.trouble:settings weak"}))

    def test_the_monthly_mail_may_take_a_day(self):
        now = 1_800_000_000.0
        late = {"ok": False, "why": "메일 서버에 연결하지 못했습니다.", "time": now - 60, "since": now - 3600}
        found = self.judge(report=late)
        self.assertEqual((found.bad, "aquila.trouble:report weak" in found.good), ([], False))
        self.assertEqual(self.bad(report={**late, "since": now - 90000}), [("report weak", False)])
        self.assertIn("aquila.trouble:report weak", self.judge(report={"ok": True, "why": "", "time": now}).good)


class OnAFullDisk(unittest.TestCase):
    """People have to get in just then."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, value in {
            "GENERATED_DIR": Path(folder.name), "AUDIT_LOG_PATH": Path(folder.name) / "audit.log", "AUDIT": own_files.Lines(), "SESSIONS": {},
            "authenticate_os_user": lambda name, *_: name, "may_enter": lambda name: True, "user_role": lambda name: "admin",
        }.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.client = TestClient(d_aquila.app)

    def test_the_sign_in_works(self):
        with mock.patch.object(own_files, "keep_private", side_effect=FULL), self.assertLogs("uvicorn.error", "WARNING"):
            answer = self.client.post("/api/auth/login", json={"username": "alice", "password": "x"}, headers={"Origin": "http://testserver"})
        self.assertEqual((answer.status_code, answer.json()["username"]), (200, "alice"))
        self.assertTrue(d_aquila.AUDIT.trouble)
        d_aquila.audit("auth.logout", "alice")
        self.assertEqual([json.loads(line)["action"] for line in d_aquila.AUDIT_LOG_PATH.read_text().splitlines()], ["auth.login", "auth.logout"])

    def test_what_cannot_be_saved_does_not_count(self):
        """It would have worked until the next start, although the answer was that it is not saved."""
        config = d_aquila.complete_settings({})
        before = json.dumps(config, sort_keys=True)
        forms = {"/api/approvals": {"template_id": "cpu-basic", "parameters": {}}, "/api/prometheus/config": {"node_targets": ["n9"], "dcgm_targets": [], "ipmi_targets": []}}
        for name, value in {"session_user": lambda token: "root", "has_permission": lambda user, permission: True, "RUNTIME_CONFIG": config}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        with mock.patch.object(own_files, "save_settings", side_effect=FULL):
            for path, form in forms.items():
                with self.subTest(path):
                    self.assertEqual(self.client.post(path, json=form, headers={"Origin": "http://testserver"}).status_code, 507)
                    self.assertEqual(json.dumps(config, sort_keys=True), before)

    def test_an_approval_that_cannot_be_saved_can_be_given_again(self):
        config = d_aquila.complete_settings({"approvals": [{"id": "a1", "template_id": "cpu-basic", "requester": "bob", "status": "pending", "parameters": {}}]})
        before = json.dumps(config, sort_keys=True)
        decide = lambda: self.client.post("/api/approvals/a1/decision", json={"action": "approve"}, headers={"Origin": "http://testserver"}).status_code  # noqa: E731
        with mock.patch.object(d_aquila, "CONFIG_PATH", d_aquila.GENERATED_DIR / "config.json"), mock.patch.object(d_aquila, "session_user", return_value="root"), mock.patch.object(d_aquila, "has_permission", return_value=True), mock.patch.object(d_aquila, "RUNTIME_CONFIG", config):
            with mock.patch.object(own_files, "save_settings", side_effect=FULL):
                self.assertEqual(decide(), 507)
            self.assertEqual(json.dumps(config, sort_keys=True), before)
            self.assertEqual((decide(), config["approvals"][0]["status"]), (200, "approved"))

    def approvals(self, status, **policy):
        """Requests of a full disk, and what Slurm was given. A job that it has cannot be taken back, so it gets none that nobody can write down."""
        path = d_aquila.GENERATED_DIR / "config.json"
        config, given = d_aquila.complete_settings({"approvals": [{"id": "a1", "template_id": "cpu-basic", "requester": "bob", "status": status, "parameters": {}}]}), []
        config["job_policy"] = {**d_aquila.default_policy(), **policy}
        for patch in (
            mock.patch.object(d_aquila, "CONFIG_PATH", path), mock.patch.object(d_aquila, "session_user", return_value="bob"), mock.patch.object(d_aquila, "has_permission", return_value=True), mock.patch.object(d_aquila, "notify_event"),
            mock.patch.object(d_aquila, "RUNTIME_CONFIG", config), mock.patch.object(d_aquila, "run_sbatch_request", side_effect=lambda *_, **__: given.append(1) or {"job_id": "7"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        d_aquila.save_runtime_config()
        ask = lambda way, **body: self.client.post(f"/api/approvals/a1/{way}", json=body, headers={"Origin": "http://testserver"}).status_code  # noqa: E731
        return ask, given, lambda: (config["approvals"][0]["status"], json.loads(path.read_text(encoding="utf-8"))["approvals"][0]["status"])

    def test_no_job_goes_in_while_its_approval_cannot_be_saved(self):
        """It went to Slurm, was still waiting after the next start, and could be approved a second time."""
        for way, status, body in (("decision", "pending", {"action": "approve"}), ("submit", "approved", {})):
            with self.subTest(way):
                ask, given, states = self.approvals(status, auto_submit_approved=True)
                with mock.patch.object(own_files, "save_settings", side_effect=FULL):
                    self.assertEqual((ask(way, **body), given, states()), (507, [], (status, status)))
                self.assertEqual((ask(way, **body), given, states()), (200, [1], ("submitted", "submitted")))

    def test_a_disk_that_is_full_after_the_job_went_in(self):
        for way, status, body in (("decision", "pending", {"action": "approve"}), ("submit", "approved", {})):
            with self.subTest(way):
                ask, given, states = self.approvals(status, auto_submit_approved=True)
                with mock.patch.object(own_files, "save_settings", side_effect=[None, FULL]):
                    self.assertEqual((ask(way, **body), given, states()[0]), (200, [1], "submitted"))
                self.assertEqual((ask(way, **body), given), (409, [1]))

    def test_what_is_refused_does_not_count_after_the_next_start_either(self):
        """The settings were written, and then there was no room for the list that Prometheus reads."""
        path, form = d_aquila.GENERATED_DIR / "config.json", {"node_targets": ["n9:9100"], "dcgm_targets": [], "ipmi_targets": []}
        with mock.patch.object(d_aquila, "CONFIG_PATH", path), mock.patch.object(d_aquila, "session_user", return_value="root"), mock.patch.object(d_aquila, "has_permission", return_value=True), mock.patch.object(d_aquila, "RUNTIME_CONFIG", d_aquila.complete_settings({})):
            d_aquila.save_runtime_config()
            before = json.loads(path.read_text(encoding="utf-8"))
            with mock.patch.object(d_aquila, "write_whole", side_effect=FULL):
                self.assertEqual(self.client.post("/api/prometheus/config", json=form, headers={"Origin": "http://testserver"}).status_code, 507)
        self.assertEqual([json.loads(file.read_text(encoding="utf-8")) for file in (path, own_files.copy_of(path))], [before, before])

    def test_a_setting_that_cannot_be_saved_says_why(self):
        for wrong, words in ((FULL, "가득 찼습니다"), (OSError(errno.EROFS, "Read-only file system"), "읽기 전용")):
            with self.subTest(words), mock.patch.object(d_aquila, "save_runtime_config", side_effect=wrong), mock.patch.object(d_aquila, "session_user", return_value="root"), mock.patch.object(d_aquila, "RUNTIME_CONFIG", {}):
                answer = self.client.post("/api/ondemand", json={"url": "https://ondemand.example.org"}, headers={"Origin": "http://testserver"})
                self.assertEqual(answer.status_code, 507, answer.text)
                self.assertIn(words, answer.json()["detail"])


if __name__ == "__main__":
    unittest.main()
