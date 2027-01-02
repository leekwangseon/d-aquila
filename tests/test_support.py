"""The file for a question to somebody who helps. What must never be in it: passwords, people, mail addresses."""

from __future__ import annotations

import ast
import dataclasses
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from datetime import date
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import d_aquila, language, support

ROOT = Path(__file__).resolve().parents[1]


def plant(value, seen: list[str], name: str = "x"):
    """The same settings with a secret of its own in every text."""
    if isinstance(value, dict):
        return {key: plant(one, seen, key) for key, one in value.items()}
    if isinstance(value, list):
        return [plant(one, seen, name) for one in value]
    if isinstance(value, str):
        seen.append(f"S3CRET-{len(seen)}-{name}")
        return seen[-1]
    return value


FULL = {
    "alert_channels": {**d_aquila.default_alert_channels(), "email_recipients": ["a", "b"], "telegram_chats": [{"id": "1", "name": "n"}]},
    "access_model": {**d_aquila.default_access_model(), "admin_users": ["kim"], "viewer_users": ["bora"]},
    "storage_arrays": [{"name": "me5", "address": "10.0.0.9", "username": "u", "password": "p", "cipher": "c"}],
    "gear": [{"name": "leaf1", "address": "10.0.0.8", "user": "u", "community": "c", "cipher": "c"}],
    "services": [{"id": "1", "name": "portal", "address": "https://x/y?token=1", "kind": "web"}], "kubernetes": [{"id": "8", "name": "lab", "address": "https://10.0.0.6:6443", "ca": "c", "token": "k", "added": 1}], "tasks": [{"id": "2", "name": "backup", "key": "k"}],
    "report": {**d_aquila.default_report(), "recipients": ["a"], "customer": "c"}, "site": {"name": "s", "facility": "f"}, "ondemand_url": "https://x", "prometheus_read_url": "http://u:p@x:9090",
    "clusters": [{"id": "3", "name": "c", "key": "k", "page": "p"}], "centers": [{"id": "4", "name": "c", "key": "k", "address": "a"}], "job_templates": [{"id": "t", "name": "n", "script": "s"}],
    "approvals": [{"id": "a", "username": "u", "job_name": "j"}], "installation": "i", "restored": {}, "unwatched": ["n"], "storage_limits": {"n1:/var": 95}, "facility_layout": {"racks": [{"name": "r"}]}, "admin_lifecycle": {}, "job_policy": {"enabled": True},
    "prometheus": {"url": "http://x:9090"}, "planned_work": [{"id": "5", "name": "firmware", "servers": ["n1"], "by": "kim", "repeat": ""}], "server_notes": {"n1": {"text": "call kim", "by": "kim", "time": 1}}, "readers": [{"id": "6", "name": "zabbix", "made": 1, "key": "k"}],
    "screens": [{"id": "7", "name": "lobby", "made": 1, "from": "10.0.0.7", "key": "k"}], "troubles_cleared": {"until": 1, "by": "kim", "at": 1},
}


class Allowed(unittest.TestCase):
    def test_every_setting_is_decided(self):
        """A new setting may hold a password. Somebody has to say whether anything of it may be told."""
        self.assertEqual(set(support.SETTINGS), set(d_aquila.complete_settings({})))
        self.assertLessEqual(support.NO_SECRET, set(support.SETTINGS))
        self.assertEqual(set(FULL), set(support.SETTINGS))

    def test_nothing_of_what_people_typed(self):
        seen: list[str] = []
        planted = plant(FULL, seen)
        self.assertGreater(len(seen), 40)
        told = str(support.settings(planted))
        self.assertNotIn("S3CRET", told)
        self.assertIn("('더한 저장소 장비', '1')", told)
        # And where one of them turns up in another place, such as the answer of a mail server, it is taken out there.
        clean = support.cleaner(support.typed(planted, d_aquila.complete_settings({})))
        for key in set(FULL) - support.NO_SECRET:
            own = [one for one in seen if one in str({name: value for name, value in planted[key].items() if name != "permissions"} if isinstance(planted[key], dict) else planted[key]) and one.split("-", 2)[2] not in support.CHOSEN]
            for secret in own:
                self.assertNotIn(secret, clean(f"535 refused '{secret}'이 아닙니다 {secret}."), key)

    def test_what_a_helper_needs_stays_readable(self):
        """The templates that D-aquila brings along use the partitions cpu and gpu, and these words stand in every other line."""
        said = ("gres/gpu count reported lower than configured (3 < 4)", "GRES gpu:4", "파티션 cpu, gpu, a100", "GPU 기본 작업", "16G 02:00:00")
        usual = d_aquila.complete_settings({})
        own = {"id": "t", "name": "minji 학습", "partition": "a100", "memory": "200G", "time": "1-00:00:00", "script": "python /data/minji.py"}
        for config in (usual, {**usual, "job_templates": [*usual["job_templates"], own], "alert_channels": {**usual["alert_channels"], "smtp_password": "S3CRET"}}):
            clean = support.cleaner(support.typed(config, usual))
            self.assertEqual([clean(one) for one in said], list(said))
        self.assertEqual(clean("minji 학습, python /data/minji.py, S3CRET"), "(…), (…), (…)")

    def test_addresses_and_people(self):
        clean = support.cleaner({"kim", "ab", "true", "node01", "정답은 여름"}, keep={"node01"})
        for text, wanted in {
            "kim이 만든 작업, kimchi": "(…)이 만든 작업, kimchi", "ab true node01": "ab true node01", "보낸 사람 a.b+c@mail.example.org 거절": "보낸 사람 (…) 거절",
            "http://admin:pw@10.0.0.1:9090": "http://(…)@10.0.0.1:9090", "https://hooks.example.com/services/T0/B0/xyz 오류": "https://hooks.example.com/(…) 오류",
            "/home/lee/run.sh 없음": "/home/(…)/run.sh 없음", "정답은 여름": "(…)", "http://localhost:9090": "http://localhost:9090",
            "http://a:p@ss@prom:9090/x 거절": "http://(…)@prom:9090/(…) 거절", "/home2/lee, /Users/lee/x, share nas01:/people/lee": "/home2/(…) /Users/(…)/x, share nas01:/people/(…)",
            "root@gpu01: Permission denied, lee@[fe80::1]": "(…)@gpu01: Permission denied, (…)@[fe80::1]", "10.0.0.1@o2ib 응답 없음": "10.0.0.1@o2ib 응답 없음",
            "Authorization: Basic bGVlOng=, bearer eyJhb.x-Y_z": "Authorization: Basic (…), bearer (…)", "invalid bearer token": "invalid bearer token", "x?token=abc&user=1 password = abc": "x?token=(…)&user=1 password = (…)",
        }.items():
            self.assertEqual(clean(text), wanted)

    def test_the_accounts_of_the_server(self):
        clean = support.cleaner((), keep={"gpu01", "bora"}, people=["lee", "hj", "kim.minji", "CAMPUS\\park", "choi@campus.example", "gpu01", "bora", "root"])
        for text, wanted in {
            "jupyter-lee.service 멈춤, home-kim_x.mount": "jupyter-(…).service 멈춤, home-kim_x.mount", "/scratch/hj/x, hj가 쓰는 /data/kim.minji.": "/scratch/(…)/x, (…)가 쓰는 /data/(…).",
            "park, choi, CAMPUS\\park": "(…), (…), CAMPUS\\(…)", "sleeping, lee-01, root, gpu01, bora": "sleeping, lee-01, root, gpu01, bora",
        }.items():
            self.assertEqual(clean(text), wanted)

    def test_the_names_of_services(self):
        """What stands in front of the @ is a program there, and no account. Without it nobody knows which service it is."""
        clean = support.cleaner((), people=["lee"], units=["getty@tty1", "postgresql@15-main", "code@lee", "sshd"])
        for text, wanted in {
            "login01 getty@tty1, postgresql@15-main.service": "login01 getty@tty1, postgresql@15-main.service", "code@lee": "code@(…)",
            "root@gpu01, getty@mail.example.org, sshd@gpu01": "(…)@gpu01, (…), (…)@gpu01",
        }.items():
            self.assertEqual(clean(text), wanted)

    def test_the_way_to_a_chat(self):
        """Where nobody gave it a name, the answer of Telegram begins with the number."""
        chats = [{"id": "-1001234567890", "name": ""}]
        for channels in ({"telegram_chats": chats}, {"next_chats": chats}, {"places": {"way:abcdefgh": {"name": "", "way": "telegram", "chats": chats, "groups": ["storage"]}}}):
            clean = support.cleaner(support.typed({"alert_channels": channels, "services": [{"id": "3f2a11", "name": "portal"}]}, {}), keep={"portal"})
            self.assertEqual(clean("-1001234567890: chat not found, 3f2a11 portal"), "(…): chat not found, 3f2a11 portal", channels)

    def test_why_a_node_gets_no_jobs(self):
        """What Slurm says there helps. What a person wrote does not have to, and may be anything."""
        clean, hidden = support.cleaner(()), "Slurm 상태 DOWN*, 사유: (적어 둔 이유는 뺐습니다)"
        for said in ("Not responding", "Low RealMemory (reported:250000 < 100.00% of configured:515000)", "gres/gpu count reported lower than configured (3 < 4)", "Low socket*core*thread count, Low CPUs", "Reboot ASAP : reboot issued"):
            for by in ("", " [slurm@2026-12-20T10:00:00]"):
                self.assertEqual(clean(f"Slurm 상태 DOWN*, 사유: {said}{by}"), f"Slurm 상태 DOWN*, 사유: {said}")
        for said in ("fan, call Minji 010-1234-5678 [drhana@2026-12-20T10:00:00]", "Not responding [CAMPUS\\han a@2026-12-20T10:00:00] ask Minji", "Not responding, ask Minji", "NHC: 'drhana' has processes", "rack 3\nMinji"):
            self.assertEqual(clean(f"Slurm 상태 DOWN*, 사유: {said}"), hidden)
        self.assertEqual(language.say(hidden, "en"), "Slurm state DOWN*, reason: (left out of this file)")


class Errors(unittest.TestCase):
    def setUp(self):
        self.log = logging.Logger("test")
        self.heard = support.Heard()
        self.log.addHandler(self.heard)

    def test_only_the_sentence_of_the_program(self):
        for name in ("kim@example.org", "lee"):
            self.log.warning("Could not send a message (%s): %s", name, "535 S3CRET")
        self.log.info("nothing to see")
        try:
            raise ValueError("S3CRET")
        except ValueError as exc:
            self.log.exception("Could not look at a service")
            self.log.error(exc)
        said = self.heard.lines(lambda _: "12:00")
        self.assertEqual(said[-1], ("12:00", "Could not send a message (…): … (2x)"))
        self.assertRegex(said[1][1], r"^Could not look at a service \[ValueError: test_support\.py:\d+ test_only")
        self.assertEqual(said[0][1], "ValueError")
        self.assertNotIn("S3CRET", str(said))

    def test_it_does_not_grow(self):
        for number in range(500):
            self.log.error(f"sentence {number}")
        self.assertEqual((len(self.heard.rows), self.heard.lines(str)[0][1]), (support.Heard.MOST, "sentence 499"))

    def test_no_sentence_of_the_program_holds_a_name(self):
        """A log line that is put together before it is handed over would bring the names along."""
        for path in (ROOT / "backend").glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"warning", "error", "exception"} and ast.unparse(node.func.value).endswith("log") and node.args:
                    self.assertTrue(not isinstance(node.args[0], (ast.JoinedStr, ast.BinOp, ast.Call)), f"{path.name}:{node.lineno}")


class Questions(unittest.TestCase):
    def test_what_hangs_is_left_out_and_not_asked_again(self):
        asked, stop, started = support.Asked(), threading.Event(), []

        def hangs():
            started.append(1)
            stop.wait(30)

        self.addCleanup(stop.set)
        begin = time.monotonic()
        for _ in range(2):
            answers = asked({"a": lambda: [("x", "1")], "b": hangs, "c": lambda: 1 / 0}, limit=0.3)
            self.assertEqual((answers["a"], type(answers["c"]).__name__, "b" in answers), ([("x", "1")], "ZeroDivisionError", False))
        self.assertLess(time.monotonic() - begin, 5)
        self.assertEqual(len(started), 1)


SHEET = {"groups": [{"rows": [
    {"name": "GPU", "state": "ok", "says": ["지금 읽지 못했습니다."], "wrong": [], "needs": ""},
    {"name": "디스크", "state": "bad", "says": [], "wrong": [{"title": "mds01 디스크 고장", "detail": "S3CRET-0-webhook_url"}], "needs": ""},
    {"name": "서버 부품", "state": "unknown", "says": [], "wrong": [], "needs": "지금 읽지 못했습니다."},
]}]}


class TheFile(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(d_aquila.app)
        self.user, self.audit = "root", mock.Mock()
        self.roles = {"root": ["admin"], "alice": ["user"], "op": ["operator"]}
        d_aquila.INSPECTED[1] = {"time": time.time(), **SHEET}
        self.addCleanup(d_aquila.INSPECTED.clear)
        seen: list[str] = []
        self.config = {**d_aquila.complete_settings({}), **plant({key: FULL[key] for key in ("alert_channels", "report", "approvals", "site", "installation")}, seen)}
        self.config["alert_channels"]["enabled_events"] = ["node.down"]

        def refuse(user, permission):
            if self.roles.get(user) != ["admin"]:
                raise HTTPException(status_code=403, detail="no")

        for name, value in {"session_user": lambda _: self.user, "require_permission": refuse, "audit": self.audit, "RUNTIME_CONFIG": self.config}.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_who_may_have_it(self):
        for user in ("alice", "op"):
            self.user = user
            self.assertEqual(self.client.get("/api/support").status_code, 403)
        self.audit.assert_not_called()

    def test_it_says_what_is_in_it(self):
        for reader, wanted in (("ko", ("이 파일에는 서버의 이름과 주소가 들어 있습니다.", "== 점검 결과", "== 자료", "남은 공간: ")), ("en", ("The names and addresses of servers are in this file.", "== Inspection", "Free space: "))):
            answer = self.client.get("/api/support", cookies={"d_aquila_language": reader})
            self.assertEqual(answer.status_code, 200, answer.text)
            said = answer.json()["text"]
            for text in wanted:
                self.assertIn(text, said)
            self.assertNotIn("S3CRET", said)
            self.assertNotIn("Error\n", said.split("== ")[1] + said.split("== ")[2])
        self.assertRegex(answer.json()["name"], r"^d-aquila-support-\d{4}-\d\d-\d\d\.txt$")
        self.assertEqual(self.audit.call_args[0][:2], ("support.make", "root"))
        self.assertNotRegex(said, "[가-힣]")

    def test_what_is_not_here_is_not_told(self):
        """An installation that only watches has the settings of the jobs as well, and nobody can use them there."""
        for name, there in (("full", True), ("monitor", False)):
            with mock.patch.object(d_aquila, "MODE", dataclasses.replace(d_aquila.MODE, name=name)):
                self.assertEqual("작업 제출 기능: " in d_aquila.support_text("ko"), there, name)

    def test_one_at_a_time(self):
        with d_aquila.SUPPORT_LOCK:
            self.assertEqual(self.client.get("/api/support").status_code, 409)

    def test_a_part_that_fails_does_not_take_the_others_away(self):
        trouble = {"title": "n7 응답 없음", "detail": ""}
        with mock.patch.object(d_aquila, "support_files", side_effect=OSError("S3CRET")), mock.patch.object(d_aquila, "inspect", side_effect=ValueError("S3CRET")), mock.patch.object(d_aquila.WATCHER.problems, "now", return_value=[trouble]):
            said = d_aquila.support_text("ko")
        self.assertIn("== 지금 이어지는 장애\n  - n7 응답 없음", said)
        self.assertIn("== 자료\n  OSError", said)
        self.assertIn("== 점검 결과\n  ValueError", said)
        self.assertIn("버전: ", said)
        self.assertNotIn("S3CRET", said)

    def test_which_service_it_is(self):
        there = [{"title": "n8 서비스 멈춤: postgresql@15-main", "detail": "root@n8"}]
        with (
            mock.patch.object(d_aquila, "inspect", side_effect=ValueError), mock.patch.object(d_aquila.WATCHER.problems, "now", return_value=there),
            mock.patch.dict(d_aquila.INSIDE, {"servers": {"n8": {"stopped": [{"unit": "postgresql@15-main"}]}, "n9": {"stopped": None}}}),
        ):
            self.assertIn("  - n8 서비스 멈춤: postgresql@15-main | (…)@n8\n", d_aquila.support_text("ko"))

    def test_nobody_is_named(self):
        """The file says so of itself. Accounts stand in the reasons of nodes, and in the names of folders and services."""
        there, people = [
            {"title": "n7 점검 상태", "detail": "Slurm 상태 IDLE+DRAIN, 사유: fan, call Minji 010-1234-5678 [drhana@2026-12-20T10:00:00]"},
            {"title": "n8 서비스 멈춤: jupyter-lee.service", "detail": "/data1/kim_x, /scratch/seo"},
        ], {"users": [{"name": "lee"}, {"name": "root"}], "groups": []}
        jobs = {date(2026, 12, 20): {"rows": [["kim_x", "lab", "gpu", "completed", 1, 0, 0, 0, 0, 0]]}}
        with (
            mock.patch.object(d_aquila.accounts, "choices", return_value=people), mock.patch.object(d_aquila.LEDGER, "jobs", return_value=jobs), mock.patch.dict(d_aquila.SESSIONS, {"t": {"username": "seo", "expires_at": 0}}),
            mock.patch.object(d_aquila, "inspect", side_effect=ValueError), mock.patch.object(d_aquila.WATCHER.problems, "now", return_value=there),
        ):
            said = d_aquila.support_text("ko")
            d_aquila.accounts.choices.side_effect = HTTPException(status_code=503)  # The directory is away.
            self.assertIn("/data1/(…), /scratch/(…)", d_aquila.support_text("ko"))
        self.assertIn("  - n7 점검 상태 | Slurm 상태 IDLE+DRAIN, 사유: (적어 둔 이유는 뺐습니다)\n  - n8 서비스 멈춤: jupyter-(…).service | /data1/(…), /scratch/(…)\n", said)
        self.assertNotIn("accounts of this server", said)


@unittest.skipUnless(shutil.which("node"), "needs node")
class TheWindow(unittest.TestCase):
    def shown(self, commands: str) -> list:
        page = """
          const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text)), careData = {}, saved = [], answers = [];
          const made = (id) => ({ id, dataset: {}, on: {}, addEventListener(name, does) { this.on[name] = does; }, showModal() { this.open = true; }, close() { this.open = false; this.on.close({ target: this }); } });
          const parts = {}, element = (id) => (parts[id] ||= made(id)), apiGet = () => new Promise((yes, no) => answers.push([yes, no]));
          globalThis.document = { createElement: () => ({ click() { saved.push(this.download); } }) };
          globalThis.Blob = class { constructor([text]) { saved.push(text); } };
          URL.createObjectURL = () => "blob:"; URL.revokeObjectURL = () => {}; globalThis.setTimeout = () => {};
          const state = () => [element("supportText").textContent, element("supportSave").disabled], open = () => element("supportOpen").on.click();
        """
        done = subprocess.run(["node", "-"], input="\n".join([page, (ROOT / "keep.js").read_text(encoding="utf-8"), f"(async () => {{ {commands} }})();"]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_what_is_saved_is_what_was_read(self):
        waiting, there, saved, closed, late, failed = self.shown("""
          let done = open(); const waiting = state();
          answers.pop()[0]({ text: "all of it", name: "a.txt" }); await done; const there = state();
          element("supportSave").on.click();
          element("supportDialog").close(); const closed = state();
          done = open(); const [answer] = answers.pop(); element("supportDialog").close(); answer({ text: "too late", name: "b.txt" }); await done; const late = state();
          done = open(); answers.pop()[1](new Error("no")); await done;
          console.log(JSON.stringify([waiting, there, saved, closed, late, state()]));
        """)
        self.assertEqual((waiting[1], there, saved, closed, late, failed), (True, ["all of it", False], ["all of it", "a.txt"], ["", True], ["", True], ["no", True]))

    def test_signing_in_again_keeps_it(self):
        [kept, emptied] = self.shown("""
          const done = open(); answers.pop()[0]({ text: "all of it", name: "a.txt" }); await done;
          element("supportDialog").dataset.covered = ""; element("supportDialog").close(); const kept = state();
          resetSupport(); console.log(JSON.stringify([kept, state()]));
        """)
        self.assertEqual((kept, emptied), (["all of it", False], ["", True]))


LOG = """INFO:     10.0.0.7:5000 - "GET /api/files?path=/home/kim HTTP/1.1" 200 OK
WARNING:  Could not send a message (mail): 535 kim.lee@example.org refused
WARNING:  Could not send a message (slack): https://hooks.example.com/services/T0/B0/xyz said 404
ERROR:    Could not write /home/kim/x: Permission denied, asked by kim. (bora)
OSError: [Errno 98] address already in use ('0.0.0.0', 8000)
ERROR:    Could not ask http://reader:S3CRET-7@S3CRET-8@10.0.0.6:9090/S3CRET-9 (Authorization: Bearer S3CRET-10)
ERROR:    Could not ask kim@gpu01 and 10.0.0.7@o2ib: \033[31m/home2/minji/x is not there"""
SETTINGS = """D_AQUILA_MODE=monitor
D_AQUILA_PROMETHEUS_URL=http://reader:S3CRET-1@10.0.0.5:9090
D_AQUILA_ADMIN_USERS='bora, root'
D_AQUILA_SITE_NAME=S3CRET-2
D_AQUILA_SMTP_PASSWORD=S3CRET-3
D_AQUILA_RUN_DIRS='/run/nslcd'
D_AQUILA_TLS_KEY='/etc/ssl/S3CRET-4.key'
# S3CRET-5"""


@unittest.skipUnless(shutil.which("bash") and hasattr(os, "geteuid") and os.geteuid() == 0, "needs a Linux shell, and to be root as with sudo")
class TheScript(unittest.TestCase):
    """install.sh --support, for the day on which the pages do not open."""

    def made(self, docker: str, installed: bool = True, prepare: Callable[[Path], object] = lambda _place: None, **env: str) -> str:
        with tempfile.TemporaryDirectory() as folder:
            place = Path(folder)
            for name, does in {"docker": docker, "getent": "echo 'kim:x:1500:1500::/home/kim:/bin/bash'; echo 'daemon:x:1:1::/:/bin/sh'", "curl": "printf 000", "ss": ":", "systemctl": "echo inactive; exit 3"}.items():
                program = place / "bin" / name
                program.parent.mkdir(exist_ok=True)
                program.write_text(f"#!/bin/bash\n{does}\n", encoding="utf-8")
                program.chmod(0o755)
            if installed:
                (place / "app/generated").mkdir(parents=True)
                (place / "app/.env").write_text(SETTINGS, encoding="utf-8")
                (place / "app/VERSION").write_text("2026-12-27 6d3e437c\n", encoding="utf-8")
                (place / "app/generated/audit.log").write_text("S3CRET-6", encoding="utf-8")
            prepare(place)
            done = subprocess.run(
                ["bash", str(ROOT / "scripts/install.sh"), "--support"], cwd=folder, capture_output=True, encoding="utf-8", timeout=100,
                env={"PATH": f"{place / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin", "D_AQUILA_INSTALL_DIR": str(place / "app"), **env},
            )
            self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
            [file] = place.glob("d-aquila-support-*.txt")
            self.assertIn(str(file), done.stdout)
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            return file.read_text(encoding="utf-8")

    def test_nothing_of_people_and_all_of_the_trouble(self):
        said = self.made(f"case \"$*\" in logs*prometheus) ;; logs*) cat <<'LOG'\n{LOG}\nLOG\n;; *) echo 27.1 ;; esac")
        for text in ("2026-12-27 6d3e437c", "D_AQUILA_MODE=monitor", "http://(...)@10.0.0.5:9090", "D_AQUILA_ADMIN_USERS=(set, value left out)", "D_AQUILA_SMTP_PASSWORD=(set, value left out)", "D_AQUILA_RUN_DIRS='/run/nslcd'", "address already in use",
                     "https://hooks.example.com/(...) said 404", "/home/(...)/x: Permission denied, asked by (...). ((...))", "audit.log", "8000: nobody listens",
                     "Could not ask http://(...)@10.0.0.6:9090/(...) (Authorization: Bearer (...)", "Could not ask (...)@gpu01 and 10.0.0.7@o2ib: [31m/home2/(...)/x is not there"):
            self.assertIn(text, said)
        for text in ("S3CRET", "kim", "bora", "minji", "example.org", "GET /api", "T0/B0", "\033"):
            self.assertNotIn(text, said)

    def test_root_follows_no_link(self):
        """D-aquila itself can write in its folder, and the folder where somebody types the command may belong to anybody."""
        note = lambda place: place / "app/generated/copy-away.json"  # noqa: E731
        with tempfile.NamedTemporaryFile("w", encoding="utf-8") as other:
            other.write("S3CRET-11")
            other.flush()
            self.assertNotIn("S3CRET", self.made("exit 1", prepare=lambda place: note(place).symlink_to(other.name)))
            self.made("exit 1", prepare=lambda place: os.mkfifo(note(place)))  # Nobody ever writes into this one.
            self.assertIn('"folder": "/mnt/copies"', self.made("exit 1", prepare=lambda place: note(place).write_text('{"folder": "/mnt/copies"}', encoding="utf-8")))
            # A link takes the place of the file while that is being written.
            self.made(f'for f in d-aquila-support-*.txt; do mv "$f" away; ln -s {other.name} "$f"; done; exit 1', SUDO_UID="1500", SUDO_GID="1500")
            self.assertEqual(os.stat(other.name).st_uid, 0)

    def test_without_docker_and_without_an_installation(self):
        said = self.made("exit 1", installed=False)
        self.assertIn("Docker is not there, or gives no answer", said)
        self.assertIn("nothing in ", said)
        self.assertNotIn("Log of D-aquila", said)


if __name__ == "__main__":
    unittest.main()
