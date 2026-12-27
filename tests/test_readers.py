"""Checks of what other programs read: who may, what stands on the page, and what the settings show of it."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import d_aquila, readers, request_origin, serve
from tests.test_watched_services import BROWSER, ROLES, part


ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000.0
MEASURED = {
    "nodes": {"all": 10, "usable": 7, "busy": 4, "idle": 3, "drained": 1, "down": 1}, "servers": {"all": 12, "up": 10, "unknown": 1},
    "cpu": {"percent": 41.25, "all": 640, "used": 320}, "gpu": {"percent": None, "all": 16, "used": 9}, "memory": {"percent": 50.0, "total_bytes": 1024**4},
    "hottest": {"server": "gpu07", "celsius": 81.5}, "jobs": {"running": 5, "waiting": None}, "watts": None,
    "storage": [{"name": "/home", "percent": 71.5, "total_bytes": 10**15}, {"name": "/home", "percent": 1.0, "total_bytes": 5}], "disks": {"all": 24, "failed": 1, "warn": 2}, "parts": None,
}
# A name, its labels and a number: what Prometheus takes.
LINE = re.compile(r'[a-z_]+(\{[a-z]+="([^"\\\n]|\\["\\n])*"(,[a-z]+="([^"\\\n]|\\["\\n])*")*\})? -?[0-9.]+(e[+-]?\d+)?')


def problem(kind="node.down", server="n1", since=NOW - 600, place=None, **more):
    return {"key": f"{kind}:{server if place is None else place}", "kind": kind, "server": server, "since": since, "sure": True, "urgent": True, "title": "비밀", "detail": "비밀", "taken": {"by": "alice"}, **more}


class ThePage(unittest.TestCase):
    def write(self, problems=(), measured=MEASURED, looked=NOW - 20, cluster="Atlas"):
        text = readers.write(cluster, "2027-01-02 · abc", measured, list(problems), looked, NOW)
        self.assertTrue(text.endswith("\n"))
        lines = [line for line in text.splitlines() if not line.startswith("#")]
        for line in lines:
            self.assertRegex(line, rf"\A{LINE.pattern}\Z")
        self.assertEqual(len({line.rpartition(" ")[0] for line in lines}), len(lines))
        # Each kind of number is explained once, before its first line.
        names = re.findall(r"^# TYPE (\w+) gauge$", text, re.M)
        self.assertEqual(names, list(dict.fromkeys(re.split(r"[ {]", line)[0] for line in lines)))
        return dict(line.rsplit(" ", 1) for line in lines)

    def test_the_numbers(self):
        found = self.write([problem()])
        self.assertEqual(found, {
            'd_aquila_info{cluster="Atlas",version="2027-01-02 · abc"}': "1", "d_aquila_last_look_timestamp_seconds": "1799999980",
            'd_aquila_problems{urgent="yes"}': "1", 'd_aquila_problems{urgent="no"}': "0", 'd_aquila_problems_by_kind{kind="node.down",server="n1"}': "1", 'd_aquila_problem_since_timestamp_seconds{kind="node.down",server="n1"}': "1799999400",
            'd_aquila_nodes{state="idle"}': "3", 'd_aquila_nodes{state="busy"}': "4", 'd_aquila_nodes{state="drained"}': "1", 'd_aquila_nodes{state="down"}': "1", 'd_aquila_nodes{state="other"}': "1",
            'd_aquila_servers{state="up"}': "10", 'd_aquila_servers{state="down"}': "1", 'd_aquila_servers{state="unknown"}': "1",
            "d_aquila_cpu_usage_percent": "41.25", "d_aquila_cpus": "640", "d_aquila_cpus_allocated": "320", "d_aquila_gpus": "16", "d_aquila_gpus_allocated": "9",
            "d_aquila_memory_usage_percent": "50", "d_aquila_memory_bytes": "1099511627776", 'd_aquila_jobs{state="running"}': "5", 'd_aquila_hottest_celsius{server="gpu07"}': "81.5",
            'd_aquila_storage_usage_percent{name="/home"}': "71.5", 'd_aquila_storage_bytes{name="/home"}': "1e+15",
            'd_aquila_disks{state="ok"}': "21", 'd_aquila_disks{state="warn"}': "2", 'd_aquila_disks{state="failed"}': "1",
        })

    def test_what_nobody_measured_is_no_zero(self):
        self.assertEqual(list(self.write(measured={}, looked=None)), ['d_aquila_info{cluster="Atlas",version="2027-01-02 · abc"}'])
        self.assertEqual([name for name in self.write([problem()], measured={}, looked=NOW - 301) if "problem" in name], [])  # Nobody has looked since.
        self.assertIn('d_aquila_problems{urgent="yes"}', self.write(measured={}))

    def test_strange_names_stay_on_their_line(self):
        for name, shown in (('n"1', 'n\\"1'), ("n\\", "n\\\\"), ("n\n# HELP x", "n # HELP x"), ("n\r\u2028\x00\x85x", "n x"), ('"} 1\nd_aquila_nodes{state="', '\\"} 1 d_aquila_nodes{state=\\"'), ("서버 1", "서버 1"), ("n\ud800", "n?"), ("x" * 900, "x" * 200)):
            with self.subTest(name):
                self.assertIn(f'd_aquila_problem_since_timestamp_seconds{{kind="node.down",server="{shown}"}}', self.write([problem(server=name)], cluster=name))

    def test_only_what_kind_where_and_since_when(self):
        found = self.write([problem(since=NOW - 50), problem(since=NOW - 900), problem("disk.failed", ""), problem("node.drain", "n2", urgent=False), problem("server.hot", "n3", sure=False), problem("cluster.silent", "")])
        self.assertEqual([(name, value) for name, value in found.items() if "problem" in name], [
            ('d_aquila_problems{urgent="yes"}', "2"), ('d_aquila_problems{urgent="no"}', "1"),
            ('d_aquila_problems_by_kind{kind="node.down",server="n1"}', "1"), ('d_aquila_problems_by_kind{kind="disk.failed",server=""}', "1"), ('d_aquila_problems_by_kind{kind="node.drain",server="n2"}', "1"),
            ('d_aquila_problem_since_timestamp_seconds{kind="node.down",server="n1"}', "1799999100"), ('d_aquila_problem_since_timestamp_seconds{kind="disk.failed",server=""}', "1799999400"),
            ('d_aquila_problem_since_timestamp_seconds{kind="node.drain",server="n2"}', "1799999400"),
        ])
        many = self.write([problem(server=f"n{number}", urgent=number % 2 == 0) for number in range(2000)])
        self.assertEqual((many['d_aquila_problems{urgent="yes"}'], many['d_aquila_problems{urgent="no"}'], sum("since" in name for name in many)), ("1000", "1000", readers.TROUBLES))


    # Three disks in one box and one in another, two shared storages of which one lacks room and files, and a server with two broken parts.
    SEVERAL = [
        problem("disk.failed", "", place="box1:3"), problem("disk.failed", "", place="box1:4"), problem("disk.failed", "", place="box1:7 weak", urgent=False), problem("disk.failed", "n1", place="box2:1", paused=True),
        problem("disk.full", "", place="/home severe", since=NOW - 900), problem("disk.full", "", place="/home files", since=NOW - 800), problem("disk.full", "", place="/scratch", since=NOW - 50), problem("disk.full", "", place="/scratch OST weak", since=NOW - 40, urgent=False),
        problem("part.failed", "n2", place="n2:fan:1"), problem("part.failed", "n2", place="n2:psu:1 weak", urgent=False), problem("disk.full", "n2", place="n2:/", urgent=False), problem("disk.full", "n2", place="n2:/var", paused=True),
    ]

    def test_it_counts_as_the_screens_do(self):
        """Six stood here where the screen had three lines, and a second full storage was not to be seen at all."""
        found = self.write(self.SEVERAL)
        self.assertEqual({name.removeprefix("d_aquila_problems"): value for name, value in found.items() if name.startswith("d_aquila_problems")}, {
            '{urgent="yes"}': "5", '{urgent="no"}': "1", '_by_kind{kind="disk.failed",server=""}': "1", '_by_kind{kind="disk.failed",server="n1"}': "1", '_by_kind{kind="disk.full",server=""}': "2",
            '_by_kind{kind="part.failed",server="n2"}': "1", '_by_kind{kind="disk.full",server="n2"}': "1",
        })
        self.assertEqual(found['d_aquila_problem_since_timestamp_seconds{kind="disk.full",server=""}'], "1799999100")

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_page_puts_the_same_ones_together(self):
        rows = [{**row, "place": row["key"].partition(":")[2]} for row in self.SEVERAL]
        done = subprocess.run(["node", "-"], input=f"{part('troubles.js', 'mildestKey', 'whoseTrouble')}\nconsole.log(JSON.stringify({json.dumps(rows)}.map(whoseTrouble)));", capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(done.stderr, "")
        self.assertEqual(json.loads(done.stdout), [readers.whose(row) for row in rows])


class Asking(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file, self.audit = Path(folder.name) / "config.json", []
        self.config = {**d_aquila.RUNTIME_CONFIG, "readers": []}
        self.now = 1000.0
        for name, value in (
            ("RUNTIME_CONFIG", self.config), ("CONFIG_PATH", self.file), ("session_user", lambda name: name), ("has_permission", lambda user, wanted: wanted in ROLES.get(user, set())),
            ("audit", lambda action, user=None, detail=None, status="ok": self.audit.append((action, user, detail))),
            ("READERS", readers.Readers(d_aquila.typed_readers, clock=lambda: self.now)), ("measured_lately", lambda wait: MEASURED), ("refuse_reader", lambda *_: None),
        ):
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, path="/api/readers", role="admin", status=200, **values):
        answer = TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: role}).request("POST" if values else "GET", path, **({"json": values} if values else {}))
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    def read(self, key=None, **headers):
        return TestClient(d_aquila.app).get("/metrics", headers={**({"Authorization": f"Bearer {key}"} if key else {}), **headers})

    def make(self, name="zabbix"):
        return self.ask(name=name)["made"]

    def test_nobody_reads_until_there_is_a_key(self):
        self.assertEqual(self.read("anything").status_code, 404)
        made = self.make()
        for refused in (self.read(), self.read("anything"), self.read(made["key"][:-1]), self.read(**{"Authorization": f"Basic {made['key']}"}), self.read(d_aquila.tasks.fingerprint(made["key"]))):
            self.assertEqual((refused.status_code, refused.headers["WWW-Authenticate"]), (401, "Bearer"))
            self.assertNotIn("d_aquila", refused.text)
        self.assertEqual(TestClient(d_aquila.app).get(f"/metrics?key={made['key']}").status_code, 401)  # An address stands in the logs of everybody on the way.
        self.assertEqual(TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: "admin"}).get("/metrics").status_code, 401)
        answer = self.read(made["key"])
        self.assertEqual((answer.status_code, answer.headers["content-type"], answer.headers["cache-control"].split(",")[0]), (200, readers.KIND, "no-store"))
        self.assertIn("d_aquila_cpus 640\n", answer.text)

    def test_only_the_fingerprint_is_kept(self):
        made = self.make()
        self.assertNotIn(made["key"], self.file.read_text(encoding="utf-8"))
        self.assertNotIn(made["key"], json.dumps(self.ask()))
        self.assertNotIn(self.config["readers"][0]["key"], json.dumps(self.ask()))
        self.assertEqual(self.audit, [("readers.add", "admin", {"name": "zabbix"})])
        self.assertEqual(self.config["readers"], json.loads(self.file.read_text(encoding="utf-8"))["readers"])
        with mock.patch.object(d_aquila, "CONFIG_PATH", self.file):
            self.assertEqual([row["name"] for row in d_aquila.load_runtime_config()["readers"]], ["zabbix"])

    def test_who_read_it_last(self):
        first, second = self.make("zabbix"), self.make("grafana")
        self.read(second["key"])
        self.assertEqual([(row["name"], row["last"] is None) for row in self.ask()["readers"]], [("grafana", False), ("zabbix", True)])
        self.assertEqual([row["name"] for row in self.ask("/api/readers/remove", id=second["id"])["readers"]], ["zabbix"])
        self.assertEqual((self.read(second["key"]).status_code, self.read(first["key"]).status_code), (401, 200))
        self.ask("/api/readers/remove", id=first["id"])
        self.assertEqual(self.read(first["key"]).status_code, 404)
        self.ask("/api/readers/remove", id=first["id"], status=404)

    def test_who_asks_too_often_waits_and_holds_up_nobody_else(self):
        first, second = self.make("zabbix"), self.make("grafana")
        self.assertEqual([self.read(first["key"]).status_code for _ in range(readers.READS + 1)][-2:], [200, 429])
        self.assertEqual([self.read("wrong").status_code for _ in range(readers.MISTAKES + 1)][-2:], [401, 429])
        self.assertEqual(self.read(second["key"]).status_code, 200)
        self.now += 61
        self.assertEqual((self.read(first["key"]).status_code, self.read("wrong").status_code), (200, 401))

    def test_who_may_make_one(self):
        for role in ("viewer", "user"):
            self.ask(role=role, status=403)
            self.ask(role=role, status=403, name="x")
            self.ask("/api/readers/remove", role=role, status=403, id="x")
        self.make()
        self.ask(name="zabbix", status=409)
        self.ask(name="   ", status=422)
        for number in range(readers.MOST - 1):
            self.make(f"p{number}")
        self.assertIn("10개까지 만들", self.ask(name="one more", status=422)["detail"])

    def test_where_the_way_is_encrypted_no_key_goes_beside_it(self):
        """The other door leads people on. A program would follow, and its key would be readable every minute."""
        app = request_origin.OnlyEncrypted(d_aquila.app, 8443)
        made = self.make()
        client = TestClient(app, base_url="http://head01.example.org:8000", follow_redirects=False)
        answer = client.get("/metrics", headers={"Authorization": f"Bearer {made['key']}"})
        self.assertEqual(answer.status_code, 403)
        self.assertIn("https://head01.example.org:8443", answer.json()["detail"])
        self.assertEqual(client.get("/").status_code, 307)
        # Nor does one that wrote the address a little differently.
        for path in ("/metrics/", "/metrics//", "/", "/index.html"):
            self.assertEqual(client.get(path, headers={"Authorization": f"bearer {made['key']}"}).status_code, 403, path)
        self.assertEqual(client.get("/metrics/").status_code, 403)
        self.assertEqual(TestClient(app, base_url="https://head01.example.org:8443").get("/metrics", headers={"Authorization": f"Bearer {made['key']}"}).status_code, 200)

    def test_the_log_tells_only_what_went_wrong(self):
        def stays(status):
            return serve.NotLive().filter(logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "", ("10.0.0.5:1", "GET", "/metrics", "1.1", status), None))

        self.assertEqual((stays(200), stays(401)), (False, True))


@unittest.skipUnless(shutil.which("node"), "needs node")
class OnTheScreen(unittest.TestCase):
    def run_page(self, commands: str, rows=({"id": "a", "name": "zabbix", "made": 5, "last": None},), **way):
        data = {"readers": list(rows), "way": {"host": "head01", "plain": 8000, "port": 8000, "encrypted": False, "local_only": False, **way}}
        pieces = [part("settings.js", "CARE_MARKS", "careMark", "careRow"), part("clusters.js", "clusterAgo"), re.search(r"^async function askWith.*?^}$", (ROOT / "services.js").read_text(encoding="utf-8"), re.M | re.S).group(0), (ROOT / "readers.js").read_text(encoding="utf-8")]
        browser = BROWSER.replace("const drawCare = () => drawServicesPage();", "")
        self.assertNotEqual(browser, BROWSER)
        program = "\n".join([browser, *pieces, f"const data = {json.dumps(data)}; careData.readers = data;", "const press = (dataset) => heard['readersCard click']({ target: { closest: () => ({ dataset, disabled: false }) } });",
                             f"(async () => {{ {commands} }})().then((found) => console.log(JSON.stringify(found)));"])
        done = subprocess.run(["node", "-"], input=program, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_the_key_is_there_once(self):
        found = self.run_page("""answer = { ...data, made: { id: "a", name: "zabbix", key: "KEY" } }; element("readerName").value = " zabbix "; heard["readerForm submit"]({ preventDefault() {} }); await 0; await 0; await 0;
            const first = pieces.readerMade.html; data.readers[0].last = 999940; drawReaders(); const read = pieces.readerMade.html; press({ readerClose: "" });
            return [sent, first, read, pieces.readerMade.html, pieces.readerRows.html];""")
        self.assertEqual(found[0], [["/api/readers", {"name": "zabbix"}]])
        self.assertIn("<code>KEY</code>", found[1])
        self.assertIn("zabbix에서 읽어 갔습니다", found[2])
        self.assertNotIn("KEY", found[2])
        self.assertEqual(found[3], "")
        self.assertIn("마지막으로 읽음: 방금", found[4])

    def test_the_address(self):
        look = "drawReaders(); return pieces.readerPlace.html;"
        self.assertEqual(self.run_page(look, rows=()), "")
        self.assertIn("<code>http://aquila.example.com:8000/metrics</code>", self.run_page(look))
        self.assertIn("<code>http://127.0.0.1:8000/metrics</code>", self.run_page(look, local_only=True, encrypted=True, port=8443))
        self.assertIn("<code>https://head01:8443/metrics</code>", self.run_page('location.hostname = "localhost"; ' + look, encrypted=True, port=8443))

    def test_a_key_is_taken_away(self):
        self.assertEqual(self.run_page("""answer = { ...data, readers: [] }; await press({ readerOut: "a" }); return [sent, pieces.readerRows.html];"""), [[["/api/readers/remove", {"id": "a"}]], ""])


if __name__ == "__main__":
    unittest.main()
