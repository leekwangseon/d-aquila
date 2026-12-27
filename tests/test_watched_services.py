"""Checks of the settings screen for services and tasks: what it may, what it shows, and what becomes of it in the alarms, the report and the inspection."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import alerts, certificates, d_aquila, inspection, ledger, request_origin, serve, service_days, services, tasks
from tests.test_inspection import facts as all_is_well, problem, rows as lines_of
from tests.test_report import BEGIN, END, NOW, Case


ROOT = Path(__file__).resolve().parents[1]
# As little of a browser as the page needs: every element is a bag of values, and what is written into it stays there.
BROWSER = """
const pieces = {}, heard = {}, sent = [];
const element = (id) => (pieces[id] ||= { id, html: "", value: "", checked: false, hidden: false, textContent: "", reset() {}, focus() {}, scrollIntoView() {}, addEventListener: (what, work) => { heard[`${id} ${what}`] = work; } });
const t = (text, ...values) => (typeof text === "string" ? text : text.reduce((all, part, index) => all + values[index - 1] + part));
const put = (id, html) => { element(id).html = html; };
const setText = (selector, text) => { element(selector.slice(1)).textContent = text; };
const [escapeHtml, fromServer, logIcon, LOCALE] = [(text) => String(text ?? "").replace(/</g, "&lt;"), (text) => text, () => "", "ko-KR"];
const serverSeconds = () => 1000000;
const formatWhen = (time) => `at ${time / 1000}`;
const Charts = { format: (value, unit) => `${value} ${unit}` };
const TONE = { cpu: "c", idle: "green", warn: "yellow", down: "red", other: "grey" };
const window = { confirm: () => true };
const location = { hostname: "aquila.example.com", origin: "http://aquila.example.com:8000", port: "8000" };
let [careTurn, mine, drawn] = [0, true, []];
const careData = {};
const can = () => mine;
const onWindows = () => false;
const drawLines = (...all) => drawn.push(all);
const drawCare = () => drawServicesPage();
let answer = {};
const apiPost = async (path, values) => { sent.push([path, values]); return answer; };
const apiGet = async (path) => { sent.push([path]); return answer; };
const click = (dataset) => heard["servicesPage click"]({ target: { closest: () => ({ dataset, disabled: false }) } });
"""


def part(file: str, *names: str) -> str:
    text = (ROOT / file).read_text(encoding="utf-8")
    return "\n".join(re.search(rf"^(function {name}\(.*?^}}|const {name} = .*?;)$", text, re.M | re.S).group(0) for name in names)


ROLES = {"admin": {"admin.manage", "ops.view"}, "viewer": {"ops.view"}, "user": set()}
WELL = {"why": "", "value": None, "ms": 12.0, "ends": None, "own": False, "tried": True}


class Page(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.config, self.asked, self.seen = {**d_aquila.RUNTIME_CONFIG, "services": [], "tasks": [], "alert_channels": d_aquila.default_alert_channels(), "ondemand_url": ""}, [], dict(WELL)
        self.audit = []
        for name, value in (
            ("RUNTIME_CONFIG", self.config), ("CONFIG_PATH", self.folder / "config.json"), ("session_user", lambda name: name), ("has_permission", lambda user, wanted: wanted in ROLES.get(user, set())),
            ("audit", lambda action, user=None, detail=None, status="ok": self.audit.append((action, user, detail))), ("server_file", lambda path: ""),
            ("SERVICES", services.Services(d_aquila.typed_services, wait=0)), ("TASKS", tasks.Tasks(d_aquila.typed_tasks, self.folder / "tasks.json", d_aquila.keep_on_disk)),
        ):
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(services, "look", self.look)
        patch.start()
        self.addCleanup(patch.stop)

    def look(self, address, word="", *_args, **_more):
        self.asked.append((address, word))
        return dict(self.seen)

    def ask(self, path="/api/services", role="admin", status=200, **values):
        answer = TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: role} if role else {}).request("POST" if values else "GET", path, **({"json": values} if values else {}))
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    def add(self, name="portal", address="https://portal.example.org/", **values):
        return self.ask(name=name, address=address, **values)


class Services(Page):
    def test_a_service_is_added_and_asked_at_once(self):
        row, = self.add(word=" 로그인 ", minutes=5, urgent=False)["services"]
        self.assertEqual(self.asked, [("https://portal.example.org/", "로그인")])
        self.assertEqual({key: row[key] for key in ("name", "address", "word", "minutes", "urgent", "certificate", "state", "ms")}, {
            "name": "portal", "address": "https://portal.example.org/", "word": "로그인", "minutes": 5, "urgent": False, "certificate": True, "state": "ok", "ms": 12.0,
        })
        self.assertEqual([one["name"] for one in json.loads((self.folder / "config.json").read_text(encoding="utf-8"))["services"]], ["portal"])
        self.assertEqual(self.audit, [("services.add", "admin", {"name": "portal"})])

    def test_it_is_kept_also_while_it_does_not_answer(self):
        self.seen.update(why="refused", value=443, ms=None)
        row, = self.add()["services"]
        self.assertEqual((row["state"], row["said"][:20]), ("bad", "서버는 켜져 있지만 443번 포트를 받는"[:20]))

    def test_a_change_keeps_what_is_known_of_it(self):
        first = self.add()["services"][0]["id"]
        row, = self.add(id=first, name="Portal  1", address="ldap01:389")["services"]
        self.assertEqual((row["id"], row["name"], row["address"]), (first, "Portal 1", "ldap01:389"))
        self.assertEqual(self.ask("/api/services/remove", id=first)["services"], [])
        self.assertEqual([action for action, *_ in self.audit], ["services.add", "services.change", "services.remove"])
        for path in ("/api/services/remove", "/api/tasks/remove", "/api/tasks/key"):
            self.ask(path, status=404, id=first)
        self.ask(status=404, id=first, name="x", address="a:1")

    def test_what_is_refused(self):
        self.add()
        for status, values, says in (
            (409, {"address": "http://other/"}, "같은 이름"), (422, {"name": " ", "address": "a:1"}, "이름을 적으세요"), (422, {"name": "x", "address": "ftp://a"}, "http://나"), (422, {"name": "x", "address": "http://me:pw@a/"}, "비밀번호"),
        ):
            with self.subTest(values):
                self.assertIn(says, self.ask(status=status, **{"name": "portal", **values})["detail"])
        self.ask(status=422, name="x", address="a:1", minutes=2)
        self.assertIn("http", self.ask("/api/services/try", status=422, address="file:///etc/passwd")["detail"])
        with mock.patch.object(services, "MOST", 1):
            self.assertIn("1개까지", self.ask(status=422, name="x", address="a:1")["detail"])
        self.assertEqual(len(self.config["services"]), 1)

    def test_who_may(self):
        self.add(address="https://portal.example.org/?token=abc", word="secret word")
        shown = self.ask(role="viewer")
        self.assertNotIn("token", json.dumps(shown))
        self.assertNotIn("secret word", json.dumps(shown))
        self.assertEqual(shown["found"], [])
        self.ask(role="user", status=403)
        self.ask(role="", status=401)
        for path, values in (("/api/services", {"name": "x", "address": "a:1"}), ("/api/services/try", {"address": "a:1"}), ("/api/services/remove", {"id": "x"}), ("/api/tasks", {"name": "x"}), ("/api/tasks/key", {"id": "x"}), ("/api/tasks/remove", {"id": "x"})):
            self.ask(path, role="viewer", status=403, **values)
        self.assertEqual(len(self.asked), 1)

    def test_the_name_of_the_server_stays_with_the_administrators(self):
        self.seen.update(why="name", ms=None)
        self.add(address="https://secret-host.internal/x")
        self.assertNotIn("secret-host", json.dumps(self.ask(role="viewer")) + str(d_aquila.look_at_services().bad))
        self.assertIn("IP 주소를 찾지 못했습니다", self.ask(role="viewer")["services"][0]["said"])

    def test_looking_now(self):
        self.assertEqual(self.ask("/api/services/try", address=" ldap01:636 "), {"ok": True, "said": "", "ms": 12.0, "until": None})
        self.seen.update(why="status", value=503, ms=None)
        self.assertIn("503번", self.ask("/api/services/try", address="http://a/")["said"])
        self.assertEqual(self.config["services"], [])

    def test_what_could_be_added(self):
        files = {
            "/etc/sssd/sssd.conf": "[domain/x]\nldap_uri = ldaps://ldap01.example.org, ldap://ldap02:3389/\n#ldap_uri = ldap://old\nldap_search_base = dc=x\n", "/etc/openldap/ldap.conf": "URI ldap://ldap01.example.org ldap://[2001:db8::1]\n",
            "/proc/1/mounts": "nfs01:/export /data nfs4 rw 0 0\nnfs01:/other /more nfs rw 0 0\n/dev/sda1 / xfs rw 0 0\n",
        }
        self.config.update(ondemand_url="https://portal.example.org", alert_channels={"page_url": "https://aquila.example.org:8443"})
        with mock.patch.object(d_aquila, "server_file", lambda path: files.get(path, "")):
            found = self.ask()["found"]
            self.assertEqual([(row["name"], row["address"]) for row in found], [
                ("D-aquila", "https://aquila.example.org:8443"), ("Open OnDemand", "https://portal.example.org"), ("LDAP ldap01.example.org", "ldap01.example.org:636"), ("LDAP ldap02", "ldap02:3389"),
                ("LDAP ldap01.example.org 389", "ldap01.example.org:389"), ("LDAP [2001:db8::1]", "[2001:db8::1]:389"), ("NFS nfs01", "nfs01:2049"),
            ])
            self.assertNotIn("Open OnDemand", [row["name"] for row in self.add()["found"]])  # It is on the list now.
        self.assertEqual(len(self.config["services"]), 1)

    def test_every_suggestion_can_be_added(self):
        """The same server at two ports, a name that is taken, and two long names that begin in the same way."""
        long = "a-server-with-a-very-long-name-that-never-ends"
        files = {"/etc/sssd/sssd.conf": f"ldap_uri = ldaps://ldap01, ldap://{long}1, ldap://{long}2, ldap://{long}3\n", "/etc/ldap.conf": "URI ldap://ldap01\n"}
        self.add(name="D-aquila", address="ldap09:389")
        with mock.patch.object(d_aquila, "server_file", lambda path: files.get(path, "")):
            found = self.ask()["found"]
            self.assertEqual([row["name"] for row in found if row["address"].startswith("ldap01")], ["LDAP ldap01", "LDAP ldap01 389"])
            while found:
                self.assertLessEqual(len(found[-1]["name"]), 40)
                found = self.add(**found[0])["found"]
        self.assertEqual(len(self.config["services"]), 7)

    def test_the_kinds_of_alarms_are_shown_once_there_is_something(self):
        shown = lambda: [kind for kind in d_aquila.alert_events() if kind in {*services.KINDS, *tasks.KINDS}]
        self.assertEqual(shown(), [])
        self.add()
        self.assertEqual(shown(), list(services.KINDS))
        self.ask("/api/tasks", name="backup")
        self.assertEqual(shown(), [*services.KINDS, *tasks.KINDS])

    def test_the_graphs(self):
        name = self.add()["services"][0]["id"]
        with mock.patch.object(d_aquila, "LEDGER", ledger.Ledger(self.folder / "ledger.sqlite3")) as book:
            service_days.Days(book).look(d_aquila.SERVICES.rows(time.time()), [], {}, time.time())
            found = self.ask(f"/api/services/history?id={name}&days=30")
            self.assertEqual([value for value in found["series"]["ms"] if value is not None], [12.0])
            self.ask("/api/services/history?id=nobody", status=404)
            self.ask(f"/api/services/history?id={name}&days=7", status=422)
            book.close()


class Tasks(Page):
    def test_the_key_is_told_once(self):
        answer = self.ask("/api/tasks", name="backup", every=24, late=60)
        key = answer["made"]["key"]
        self.assertGreaterEqual(len(key), 32)
        self.assertEqual((answer["tasks"][0]["state"], answer["tasks"][0]["last"]), ("new", None))
        text = (self.folder / "config.json").read_text(encoding="utf-8")
        for hidden in (key, tasks.fingerprint(key)):
            self.assertNotIn(hidden, json.dumps(self.ask()))
        self.assertNotIn(key, text + json.dumps(self.audit))
        changed = self.ask("/api/tasks", id=answer["made"]["id"], name="nightly backup", every=168)
        self.assertEqual((changed["made"], changed["tasks"][0]["name"], changed["tasks"][0]["every"]), (None, "nightly backup", 168))
        self.assertEqual(self.beat(key), 200)

    def test_a_shorter_time_does_not_make_it_late(self):
        made = self.ask("/api/tasks", name="backup")["made"]
        self.assertEqual(self.beat(made["key"]), 200)
        d_aquila.TASKS.known[made["id"]]["last"] -= 20 * 3600
        self.assertEqual(self.ask("/api/tasks", id=made["id"], name="backup", every=1)["tasks"][0]["state"], "ok")

    def beat(self, key, method="GET", **more):
        return TestClient(d_aquila.app).request(method, f"/api/beat/{key}", **more).status_code

    def test_a_script_says_that_it_is_done(self):
        answer = self.ask("/api/tasks", name="backup")
        key, name = answer["made"]["key"], answer["made"]["id"]
        for method in ("GET", "HEAD", "POST"):
            self.assertEqual(self.beat(key, method), 200, method)
        self.assertEqual(self.beat(key, "POST", content=b"x" * 1000), 200)
        self.assertEqual(self.ask()["tasks"][0]["state"], "ok")
        self.assertEqual(self.beat(f"{key}/1"), 200)
        self.assertEqual((self.ask()["tasks"][0]["state"], self.ask()["tasks"][0]["code"]), ("failed", 1))
        found = d_aquila.look_at_services()
        self.assertEqual([row.title for row in found.bad], ["backup 정기 작업 실패"])
        for wrong in ("something", f"{key}x", f"{key}/0/1", ""):
            self.assertEqual(self.beat(wrong), 404, wrong)
        new = self.ask("/api/tasks/key", id=name)["made"]["key"]
        self.assertEqual((self.beat(key), self.beat(new)), (404, 200))
        self.ask("/api/tasks/remove", id=name)
        self.assertEqual(self.beat(new), 404)
        self.assertEqual(json.loads((self.folder / "tasks.json").read_text(encoding="utf-8")), {})

    def test_the_way_there(self):
        """A script cannot check the certificate that D-aquila made itself, so it is let in without encryption, and nobody writes its address down."""
        passed = []

        async def inside(scope, _receive, _send):
            passed.append(scope["path"])

        async def nobody(*_args):
            pass

        door = request_origin.OnlyEncrypted(inside, 8443)
        for path in ("/api/beat/KEY/0", "/api/beatles"):
            scope = {"type": "http", "method": "GET", "path": path, "headers": [], "query_string": b"", "scheme": "http", "client": ("192.0.2.9", 5), "server": ("192.0.2.1", 8000)}
            with self.assertRaises(StopIteration):
                door(scope, nobody, nobody).send(None)
        self.assertEqual(passed, ["/api/beat/KEY/0"])
        self.assertTrue(tasks.PATH == request_origin.AS_BEFORE_BELOW)
        for status in (200, 404, 500):
            self.assertFalse(serve.NotLive().filter(logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("192.0.2.9:5", "GET", f"{tasks.PATH}KEY/0", "1.1", status), None)))


class Told(Page):
    def test_what_is_wrong_becomes_an_alarm(self):
        self.seen.update(why="silent", ms=None)
        self.add(minutes=1)
        d_aquila.SERVICES.clock = lambda: time.monotonic() + 90
        found = d_aquila.look_at_services()
        self.assertEqual([(row.kind, row.title) for row in found.bad], [("service.down", "portal 서비스 이상")])
        self.assertTrue(alerts.is_urgent(found.bad[0].key))

    def test_its_own_certificate_is_looked_after_elsewhere(self):
        self.seen.update(own=True, ends=time.time() + 86400)
        self.add(address="https://aquila:8443/")
        titles = lambda: [row.title for row in d_aquila.look_at_services().bad]
        self.assertEqual(titles(), ["portal 서비스 인증서 기간이 곧 끝남"])
        with mock.patch.object(certificates, "TLS", mock.Mock(on=True, port=8443)):
            self.assertEqual(titles(), [])


@unittest.skipUnless(shutil.which("node"), "needs node")
class OnTheScreen(unittest.TestCase):
    SERVICES = [
        {"id": "a", "name": "wiki", "state": "bad", "said": "답이 없습니다.", "since": 999000, "ms": None, "until": None, "certificate": True, "address": "http://wiki/", "word": "", "minutes": 3, "urgent": True},
        {"id": "b", "name": "portal", "state": "ok", "said": "", "since": None, "ms": 12.5, "until": 1000000 + 9.5 * 86400, "certificate": True, "address": "https://portal/", "word": "", "minutes": 3, "urgent": True},
    ]
    TASKS = [{"id": "c", "name": "backup", "state": "new", "last": None, "until": None, "code": None, "every": 24, "late": 60, "urgent": True}]

    def run_page(self, commands: str, **more):
        data = {"services": self.SERVICES, "tasks": self.TASKS, "cut_off": False, "found": [{"name": "NFS nfs01", "address": "nfs01:2049"}], "way": {"host": "head01", "port": 8000, "encrypted": False, "local_only": False}, **more}
        pieces = [part("settings.js", "CARE_MARKS", "careMark", "careRow", "careVerdict"), part("troubles.js", "inSentences"), (ROOT / "services.js").read_text(encoding="utf-8")]
        program = "\n".join([BROWSER, *pieces, f"const data = {json.dumps(data)}; careData.services = data;", f"(async () => {{ {commands} }})().then((found) => console.log(JSON.stringify(found)));"])
        done = subprocess.run(["node", "-"], input=program, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_the_page(self):
        found = self.run_page("""drawServicesPage(); const words = servicesCareState(data); mine = false; const rows = pieces.serviceRows.html; drawServicesPage();
            return { rows, words, hidden: pieces.serviceRows.html, found: pieces.serviceFound.html, verdict: pieces.servicesVerdict.html, tasks: pieces.taskRows.html };""")
        self.assertEqual(found["words"], ["bad", "문제 있음 1개"])
        self.assertIn("답이 없습니다. at 999000부터입니다. · http://wiki/", found["rows"])
        self.assertIn("12.5 ms 만에 답함 · 인증서가 9일 뒤에 끝납니다.", found["rows"])
        self.assertIn("data-service-out", found["rows"])
        self.assertNotIn("data-service-out", found["hidden"])
        self.assertIn("data-service-add", found["found"])
        self.assertIn("wiki", found["verdict"])
        self.assertIn("첫 신호를 기다리는 중", found["tasks"])

    def test_the_card_is_only_there_when_something_is_watched(self):
        found = self.run_page("""latestServices = {}; drawServicesPanel(); const none = pieces.servicesPanel.hidden; latestServices = data; drawServicesPanel();
            return [none, pieces.servicesPanel.hidden, pieces.servicesSum.textContent, pieces.servicesCards.html];""")
        self.assertEqual(found[:3], [True, False, "3개 가운데 1개에 문제가 있습니다."])
        self.assertLess(found[3].index("wiki"), found[3].index("portal"))

    def test_the_line_for_a_script(self):
        made = """answer = { ...data, made: { id: "c", name: "backup", key: "KEY" } }; await click({ taskKey: "c" }); await 0; await 0; """
        found = self.run_page(made + "const first = pieces.taskMade.html; data.tasks[0].last = 5; drawServicesPage(); return [sent, first, pieces.taskMade.html];")
        self.assertEqual(found[0], [["/api/tasks/key", {"id": "c"}]])
        self.assertIn('http://aquila.example.com:8000/api/beat/KEY/$?"', found[1])
        self.assertIn("신호가 왔습니다: backup", found[2])
        for way, address in (({"encrypted": True}, "http://aquila.example.com:8000/api/beat/KEY/"), ({"encrypted": True, "local_only": True}, "http://127.0.0.1:8000/api/beat/KEY/")):
            with self.subTest(way):
                self.assertIn(address, self.run_page(made + "return pieces.taskMade.html;", way={"host": "head01", "port": 8000, "encrypted": False, "local_only": False, **way}))

    def test_the_graph(self):
        found = self.run_page("""answer = { share: 99.5, times: 2, away: [[1, 2]], series: { ms: [1] } }; drawServicesPage(); await click({ serviceGraph: "b" });
            return [sent, drawn.length, pieces.serviceHistory.hidden, pieces.serviceHistorySay.textContent, pieces.serviceAway.html];""")
        self.assertEqual(found[:4], [[["/api/services/history?id=b&days=1"]], 1, False, "응답한 시간 99.5 %, 답하지 않은 횟수 2번"])
        self.assertIn("at 1부터 at 2까지", found[4])

    def test_the_chapter_of_the_report(self):
        services_of = [
            {"label": "wiki", "watched": True, "state": "bad", "share": 98.5, "silent_minutes": 90, "times": 2, "longest": 3000, "ms": 20.4, "until": "2026-12-01", "days": 9},
            {"label": "old", "watched": False, "state": None, "share": None, "silent_minutes": None, "times": None, "longest": None, "ms": None, "until": None, "days": None},
        ]
        tasks_of = [{"label": "backup", "watched": True, "state": "late", "every": 24, "came": 29, "failed": 1, "late": 1, "last": 5}]
        pieces = part("report.js", "REPORT_ROWS", "REPORT_SERVICES", "reportNumber", "reportPercent", "isKnown", "reportLasted", "reportSign", "reportTable", "reportPart", "reportSay", "reportServices")
        unknown = {"services": {"services": services_of[1:], "tasks": [{**tasks_of[0], "state": None, "came": None, "failed": None, "late": None, "last": None}]}}
        program = [BROWSER, "const reportTime = (time) => `at ${time}`;", pieces, f"const unknown = {json.dumps(unknown)};", f"const all = {json.dumps({'services': {'services': services_of, 'tasks': tasks_of}})};",
                   "console.log(JSON.stringify([reportServices({ services: { services: [], tasks: [] } }), reportServices(all), reportServices(unknown)]));"]
        done = subprocess.run(["node", "-"], input="\n".join(program), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        none, found, unknown = json.loads(done.stdout)
        self.assertEqual(none, "")
        for text in ("서비스 1개 가운데 1개가 답하지 않은 때가", "정기 작업 1개 가운데 1개가 늦거나", "98.5%", "가장 길게 50분", "지금은 지켜보지 않음", "2026-12-01</b>", "29번", "늦음"):
            self.assertIn(text, found)
        self.assertNotRegex(found, "null|undefined|NaN")
        self.assertNotIn("때가 없었습니다", unknown)
        self.assertNotRegex(unknown, "없음|null|undefined|NaN|0번")

    def test_what_is_typed_is_sent(self):
        found = self.run_page("""answer = data; const type = (id, value) => { element(id).value = value; };
            type("serviceName", " wiki "); type("serviceAddress", "http://wiki/"); type("serviceMinutes", "5"); element("serviceUrgent").checked = true;
            heard["serviceForm submit"]({ preventDefault() {} }); await new Promise((done) => setTimeout(done, 5)); return [sent, pieces.serviceSays.textContent];""")
        self.assertEqual(found[0], [["/api/services", {"id": "", "name": "wiki", "address": "http://wiki/", "word": "", "minutes": 5, "urgent": True, "certificate": False}]])
        self.assertEqual(found[1], "저장했습니다: wiki. 그런데 지금은 문제가 있습니다. 답이 없습니다.")


class InTheReport(Case):
    def test_the_chapter_the_advice_and_the_tables(self):
        self.assertEqual((self.make()["services"], self.make()["advice"]), ({"services": [], "tasks": []}, []))
        about = {"address": "http://a/", "own": False, "lost": False, "since": NOW - 600, "said": "", "looked": NOW, "certificate": True}
        self.facts["services"] = [
            {"id": "a", "name": "portal", "state": "bad", "why": "refused", "ms": None, "until": None, **about}, {"id": "b", "name": "wiki", "state": "ok", "why": "", "ms": 20.0, "until": NOW + 9.5 * 86400, **about},
        ]
        self.facts["tasks"] = [{"id": "c", "name": "backup", "state": "late", "last": NOW - 9 * 86400, "every": 24}]
        days = service_days.Days(self.book)
        for minute in range(5):
            days.look(self.facts["services"], self.facts["tasks"], {"c": [1, 0]}, ledger.start_of(END, self.book.zone) + 60 * minute)
        made = self.make()
        self.assertEqual([(row["code"], row["servers"]) for row in made["advice"]], [("service.down", ["portal"]), ("task.bad", ["backup"]), ("service.certificate", ["wiki"])])
        self.assertEqual([(row["label"], row["share"], row["days"]) for row in made["services"]["services"]], [("portal", 0.0, None), ("wiki", 100.0, 9)])
        self.assertIn(("services", "services-later"), {(row["chapter"], row["code"]) for row in made["missing"]})
        from backend import report

        sheets = {sheet.title: sheet for sheet in report.sheets_of(made, "en")}
        self.assertEqual([row[0] for row in sheets["Services"].rows], ["portal", "wiki"])
        self.assertEqual([row[:4] for row in sheets["Regular tasks"].rows], [["backup", 5, 0, 0]])
        self.assertTrue(report.excel(made, "ko", self.book.zone))
        self.assertGreater((END - BEGIN).days, 1)


class InTheInspection(unittest.TestCase):
    def line(self, *names, **more):
        return [row for row in lines_of(all_is_well(services=[{"id": name, "name": name, "state": state} for name, state in names], **more)) if row["id"] == "services"]

    def test_the_line(self):
        self.assertEqual(self.line(), [])
        [row] = self.line(("portal", "ok"), ("backup", "ok"))
        self.assertEqual((row["state"], row["count"]), ("ok", 0))
        [row] = self.line(("portal", "bad"), ("wiki", "bad"), problems=[problem("service.down:portal", "portal 서비스 이상")])
        self.assertEqual([one["title"] for one in row["wrong"]], ["portal 서비스 이상", "wiki 서비스 이상"])
        self.assertEqual([row["state"] for row in self.line(("portal", "ok"), ("backup", "new"))], ["ok", "unknown"])
        self.assertIn("services", inspection.AREAS)


if __name__ == "__main__":
    unittest.main()
