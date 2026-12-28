"""Checks of the televisions on the wall: they stay signed in for months, so they must be able to see the wall and nothing else, and only when an administrator said so."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from backend import d_aquila, screens, tasks
from tests import test_mode
from tests.test_watched_services import BROWSER, part


ROOT = Path(__file__).resolve().parents[1]
APP, INDEX = ((ROOT / name).read_text(encoding="utf-8") for name in ("app.js", "index.html"))


class Numbers(unittest.TestCase):
    def setUp(self):
        self.now, self.rows = 0.0, []
        self.screens = screens.Screens(lambda: self.rows, clock=lambda: self.now)

    def test_a_number_counts_for_ten_minutes(self):
        number, key = self.screens.ask("10.0.0.7")
        self.assertRegex(number, r"\A\d{6}\Z")
        self.assertEqual(self.screens.shows(number), {"key": tasks.fingerprint(key), "from": "10.0.0.7", "until": 600})
        self.now = 599
        self.assertTrue(self.screens.shows(number))
        self.now = 600
        self.assertIsNone(self.screens.shows(number))

    def test_nobody_can_use_up_the_numbers(self):
        first, *_ = (self.screens.ask("10.0.0.7")[0] for _ in range(screens.WAITING_THERE + 1))
        self.assertIsNone(self.screens.shows(first))  # The oldest of the same address made room.
        for host in range(screens.WAITING - screens.WAITING_THERE):
            self.assertTrue(self.screens.ask(f"10.0.1.{host}"))
        self.assertIsNone(self.screens.ask("10.0.2.1"))
        self.assertTrue(self.screens.ask("10.0.0.7"))
        self.now = 600
        self.assertTrue(self.screens.ask("10.0.2.1"))

    def test_the_key_says_which_one_it_is(self):
        number, key = self.screens.ask("10.0.0.7")
        self.assertIsNone(self.screens.who(key))  # Nobody has typed the number in.
        self.rows = [{"id": "a1", "name": "lobby", "key": self.screens.shows(number)["key"]}, {"id": "b2", "name": "broken", "key": None}]
        self.assertEqual((self.screens.who(key), self.screens.name("screen:a1")), ("screen:a1", "lobby"))
        for wrong in (None, "", "-", key[:-1], "키", self.rows[0]["key"]):
            self.assertIsNone(self.screens.who(wrong), wrong)
        self.assertEqual([(row["id"], row["last"] is None) for row in self.screens.rows()], [("a1", False), ("b2", True)])
        self.assertNotIn(self.rows[0]["key"], json.dumps(self.screens.rows()))


# A television and an administrator, each with a browser of their own.
CONNECT = """
            import re
            from backend import screens, slurm_jobs
            mock.patch.object(accounts, "sign_in", lambda name, password, peer="", make_home=True: name).start()
            tv = TestClient(d_aquila.app, base_url="http://localhost:8000")
            assert client.post("/api/auth/login", json={"username": "root", "password": "right"}).status_code == 200
            asked = tv.post("/api/auth/screen").json()
            number = asked["number"]
            connect = lambda number, name="lobby": client.post("/api/screens", json={"number": number, "name": name})
"""


class OnAServer(unittest.TestCase):
    setUp, start, ask = test_mode.Watching.setUp, test_mode.Watching.start, test_mode.Watching.ask

    def test_it_gets_what_the_wall_shows_and_nothing_else(self):
        """Every address is tried, so one that comes to D-aquila later is closed as well."""
        program = f"""{CONNECT}
            answer["before"] = [asked["minutes"], tv.get("/api/auth/me").json()["authenticated"], tv.get("/api/system").status_code]
            made = connect(f" {{number[:3]}} {{number[3:]}} ", "  lobby   door ").json()["screens"]
            answer["made"] = [[row["name"], row["from"], sorted(row)] for row in made]
            me = tv.get("/api/auth/me")
            answer["me"] = {{key: me.json()[key] for key in ("authenticated", "username", "role", "permissions", "clusters", "as_root")}}
            answer["cookie"] = sorted(part.strip() for part in me.headers["set-cookie"].split(";"))[:-1]
            public = {{"/api/health", "/api/auth/login", "/api/auth/logout", "/api/auth/me", "/api/auth/screen", "/api/clusters/news", "/api/beat/{{key}}", "/api/beat/{{key}}/{{code}}"}}
            tried = [(method, route.path) for route in d_aquila.app.router.routes for method in sorted(getattr(route, "methods", None) or ()) if route.path.startswith("/api/") and route.path not in public]
            status = {{f"{{method}} {{path}}": tv.request(method, re.sub(r"[{{][^}}]*[}}]", "x", path), **({{"json": {{}}}} if method not in ("GET", "HEAD") else {{}})).status_code for method, path in tried}}
            answer["many"] = len(status) > 90
            answer["open"] = sorted(what for what, code in status.items() if code != 403)
            client.post("/api/readers", json={{"name": "zabbix"}})
            answer["metrics"] = tv.get("/metrics").status_code
        """
        for mode in ("monitor", "full"):
            self.setUp()
            answer = self.ask(program, D_AQUILA_MODE=mode)
            self.assertEqual(answer.pop("before"), [10, False, 401])
            self.assertEqual(answer.pop("made"), [["lobby door", "testclient", ["from", "id", "last", "made", "name"]]])
            self.assertEqual(answer.pop("me"), {"authenticated": True, "username": "lobby door", "role": "screen", "permissions": ["ops.view"], "clusters": False, "as_root": False})
            self.assertEqual(answer.pop("cookie")[:4], ["HttpOnly", "Max-Age=34560000", "Path=/", "SameSite=lax"])
            self.assertEqual(answer, {"many": True, "open": sorted(f"GET {page}" for page in screens.PAGES), "metrics": 401}, mode)

    def test_it_stays_after_a_restart_and_ends_when_it_is_taken_away(self):
        answer = self.ask(f"""{CONNECT}
            row = connect(number).json()["screens"][0]
            d_aquila.SESSIONS.clear()
            d_aquila.RUNTIME_CONFIG.clear()
            d_aquila.RUNTIME_CONFIG.update(d_aquila.load_runtime_config())
            d_aquila.SCREENS = screens.Screens(d_aquila.typed_screens)
            answer["after a start"] = [client.get("/api/screens").status_code, tv.get("/api/system").status_code]
            key = tv.cookies[d_aquila.SESSION_COOKIE]
            answer["written down"] = [key in path.read_text() for path in (d_aquila.CONFIG_PATH, d_aquila.AUDIT_LOG_PATH)]
            client.post("/api/auth/login", json={{"username": "root", "password": "right"}})
            answer["seen"] = client.get("/api/screens").json()["screens"][0]["last"] > 0
            answer["left"] = client.post("/api/screens/remove", json={{"id": row["id"]}}).json()
            answer["gone"] = [tv.get("/api/auth/me").json()["authenticated"], tv.get("/api/system").status_code, client.post("/api/screens/remove", json={{"id": row["id"]}}).status_code]
            lines = [json.loads(line) for line in d_aquila.AUDIT_LOG_PATH.read_text().splitlines()]
            answer["log"] = [[line["action"], line["user"], line["detail"]] for line in lines if line["action"].startswith("screens")]
        """)
        self.assertEqual(answer, {
            "after a start": [401, 200], "written down": [False, False], "seen": True, "left": {"screens": []}, "gone": [False, 401, 404],
            "log": [["screens.add", "root", {"name": "lobby", "from": "testclient"}], ["screens.remove", "root", {"name": "lobby"}]],
        })

    def test_only_an_administrator_lets_one_in(self):
        answer = self.ask(f"""{CONNECT}
            answer["wrong"] = [connect(wrong).status_code for wrong in ("000000" if number != "000000" else "111111", "x", number[:5])]
            client.post("/api/access-model", json={{"admin_users": [], "viewer_users": ["vera"], "operator_users": ["olaf"], "admin_groups": ["root"], "operator_groups": [], "viewer_groups": []}})
            for name in ("vera", "olaf"):
                other = TestClient(d_aquila.app, base_url="http://localhost:8000")
                other.post("/api/auth/login", json={{"username": name, "password": "right"}})
                answer[name] = [other.get("/api/screens").status_code, other.post("/api/screens", json={{"number": number, "name": "mine"}}).status_code]
            answer["nobody"] = tv.post("/api/screens", json={{"number": number, "name": "mine"}}).status_code
            answer["right"] = connect(number).status_code
            answer["itself"] = tv.post("/api/screens", json={{"number": number, "name": "mine"}}).status_code
            again = connect(number, "second")
            answer["twice"] = [again.status_code, "10" in again.json()["detail"]]
            other = TestClient(d_aquila.app, base_url="http://localhost:8000").post("/api/auth/screen").json()["number"]
            answer["same name"] = [connect(other).status_code, connect(other, "second").status_code]
        """, D_AQUILA_LOGIN="everyone")
        self.assertEqual(answer, {"wrong": [404] * 3, "vera": [403, 403], "olaf": [403, 403], "nobody": 401, "right": 200, "itself": 403, "twice": [404, True], "same name": [409, 200]})

    def test_who_works_on_what_stays_here(self):
        """Everybody who walks by reads the screen, and the key is in a browser that nobody looks after."""
        answer = self.ask(f"""{CONNECT}
            connect(number)
            row = {{"id": "7", "name": "secret-study", "user": "kim", "account": "lab", "status": "RUNNING", "nodelist": "n[1-2]", "gpus": 2, "array_tasks": 1, "workdir": "/home/kim"}}
            mock.patch.object(slurm_jobs, "queue", lambda account: [dict(row)]).start()
            answer["jobs"] = tv.get("/api/jobs").json()
            mock.patch.object(d_aquila.planned, "shown", lambda *_: [{{"name": "firmware", "by": "kim", "now": None}}]).start()
            answer["plans"] = [len(who.get("/api/problems").json()["plans"]) for who in (client, tv)]
            seen = tv.get("/api/problems").json()
            answer["problems"] = [seen[key] for key in ("pauses", "unwatched", "drill", "own_limits", "may")]
        """)
        self.assertEqual(answer, {"jobs": {"jobs": [{"id": "7", "status": "RUNNING", "nodelist": "n[1-2]", "gpus": 2, "array_tasks": 1}]}, "plans": [1, 0], "problems": [[], [], None, [], False]})

    def test_it_can_sign_off_and_the_place_is_free_again(self):
        answer = self.ask(f"""{CONNECT}
            connect(number)
            answer["off"] = [tv.post("/api/auth/logout").status_code, tv.get("/api/system").status_code, client.get("/api/screens").json()]
            answer["person"] = [client.post("/api/auth/logout").status_code, client.get("/api/system").status_code]
        """)
        self.assertEqual(answer, {"off": [200, 401, {"screens": []}], "person": [200, 401]})

    def test_there_is_nothing_to_connect_without_a_login(self):
        answer = self.ask('answer["ask"] = client.post("/api/auth/screen").status_code', D_AQUILA_AUTH_MODE="disabled", D_AQUILA_BIND="127.0.0.1")
        self.assertEqual(answer, {"ask": 404})


@unittest.skipUnless(shutil.which("node"), "needs node")
class OnTheScreen(unittest.TestCase):
    def run_page(self, commands: str):
        asked_with = re.search(r"^async function askWith.*?^}$", (ROOT / "services.js").read_text(encoding="utf-8"), re.M | re.S).group(0)
        browser = BROWSER.replace("const drawCare = () => drawServicesPage();", "")
        self.assertNotEqual(browser, BROWSER)
        program = "\n".join([
            browser, part("settings.js", "CARE_MARKS", "careMark", "careRow"), part("clusters.js", "clusterAgo"), asked_with,
            """let currentUser = { role: "" }; const started = []; const startSession = (auth) => { started.push(auth.role); currentUser = auth; };
               let clock = 0; globalThis.performance = { now: () => clock }; const steps = [], wait = () => new Promise((done) => steps.push(done));
               const next = async (seconds = 3) => { clock += seconds * 1000; steps.shift()?.(); for (let n = 0; n < 6; n += 1) await 0; };
               const screen = () => [element("loginForm").hidden, element("screenCard").hidden, element("screenNumber").textContent, element("screenLeft").textContent, element("screenAgain").hidden];
               const press = (id) => heard[`${id} click`]({ currentTarget: element(id) }); const submit = () => heard["screenForm submit"]({ preventDefault() {} });""",
            (ROOT / "screens.js").read_text(encoding="utf-8"), f"(async () => {{ {commands} }})().then((found) => console.log(JSON.stringify(found)));",
        ])
        done = subprocess.run(["node", "-"], input=program, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_the_number_stands_there_until_somebody_has_typed_it_in(self):
        found = self.run_page("""
            answer = { number: "012345", minutes: 10 }; press("screenAsk"); await next(0); const first = screen();
            answer = { authenticated: false }; await next(); await next(120); const later = screen();
            answer = { authenticated: true, role: "screen" }; await next(); await next();
            return [first, later, started, isScreen(), sent.slice(0, 2)];
        """)
        first, later, started, screen, sent = found
        self.assertEqual(first, [True, False, "012 345", "10분 안에 적으세요. 연결되면 이 화면이 저절로 바뀝니다.", True])
        self.assertEqual(later[3], "8분 안에 적으세요. 연결되면 이 화면이 저절로 바뀝니다.")
        self.assertEqual((started, screen, sent), (["screen"], True, [["/api/auth/screen", {}], ["/api/auth/me"]]))

    def test_an_old_number_is_taken_away(self):
        """Somebody would type it in and wonder why it is wrong."""
        found = self.run_page("""
            answer = { number: "012345", minutes: 10 }; press("screenAsk"); await next(0); await next(601); await next(); const over = screen();
            answer = { number: "777888", minutes: 10 }; press("screenAgain"); await next(0); await next(0); return [over, screen()];
        """)
        self.assertEqual(found, [[True, False, "--- ---", "이 번호를 쓸 수 있는 시간이 지났습니다.", False], [True, False, "777 888", "10분 안에 적으세요. 연결되면 이 화면이 저절로 바뀝니다.", True]])

    def test_whoever_goes_back_is_not_taken_to_the_wall(self):
        found = self.run_page("""
            answer = { number: "012345", minutes: 10 }; press("screenAsk"); await next(0); press("screenCancel"); const back = screen().slice(0, 2);
            answer = { authenticated: true, role: "screen" }; await next(); await next(); return [back, started, element("screenAsk").disabled];
        """)
        self.assertEqual(found, [[False, True], [], False])

    def test_a_television_is_connected_and_removed(self):
        found = self.run_page("""
            const says = () => element("screenSays").textContent; const seen = [];
            const type = async (number, name) => { element("screenTyped").value = number; element("screenName").value = name; submit(); await next(0); seen.push(says()); };
            await type("12 34", "lobby"); await type("012 345", " "); const before = sent.length;
            answer = { screens: [{ id: "a", name: "<lobby>", made: 5, from: "10.0.0.7", last: 999990 }, { id: "b", name: "door", made: 5, from: "", last: 996400 }, { id: "c", name: "old", made: 5, from: "", last: null }] };
            await type("012 345", " lobby "); const rows = pieces.screenRows.html;
            answer = { screens: [] }; heard["screenRows click"]({ target: { closest: () => ({ dataset: { screenOut: "a" } }) } }); await next(0);
            return [seen, before, sent, rows, pieces.screenRows.html];
        """)
        seen, before, sent, rows, left = found
        self.assertEqual(seen, ["TV에 나온 번호 여섯 자리를 적으세요.", "TV의 이름을 적으세요.", "연결했습니다: lobby. TV에 곧 라이브 화면이 나옵니다."])
        self.assertEqual((before, sent, left), (0, [["/api/screens", {"number": "012345", "name": "lobby"}], ["/api/screens/remove", {"id": "a"}]], ""))
        self.assertIn("지금 켜져 있습니다 · 10.0.0.7", rows)
        self.assertIn("&lt;lobby>", rows)
        self.assertIn("마지막으로 켜져 있던 때: 1시간 전", rows)
        self.assertIn("D-aquila가 켜진 뒤로 아직 켜지지 않았습니다", rows)

    def test_the_card_is_only_for_those_who_can_use_it(self):
        self.assertEqual(self.run_page("""
            const shown = () => { drawScreens(); return !element("screensCard").hidden; }; const seen = [shown()];
            careData.links = { auth: { mode: "disabled" } }; seen.push(shown()); careData.links = null; mine = false; seen.push(shown());
            mine = true; careData.screens = { failed: "no answer" }; drawScreens(); return [...seen, pieces.screenRows.html.includes("no answer")];
        """), [True, False, False, True])


class InThePage(unittest.TestCase):
    def test_a_television_asks_for_nothing_that_it_does_not_get(self):
        """Each of them would be refused every 15 seconds, for months."""
        asked = re.search(r"^async function refreshData\(\).*?askForTroubles\(\)", APP, re.M | re.S).group(0)
        everybody = {path.partition("?")[0] for path in re.findall(r'loadOptional\("([^"]+)"', asked)} | {path for path in re.findall(r'loadWhere\(usesSlurm\(\), "([^"]+)"', asked)}
        self.assertEqual(everybody | {"/api/problems", "/api/live", "/api/history"}, screens.PAGES)
        for path in re.findall(r'loadWhere\((?!usesSlurm)([^"]+), "', asked):
            self.assertIn("!isScreen()", path)
        self.assertIn('return loadWhere(can("ops.view") && !isScreen(), path, fallback);', APP)

    def test_it_has_no_other_screen(self):
        self.assertIn('if (isScreen() && view !== "overview") return;', re.search(r"^function openView\(view\).*?^}", APP, re.M | re.S).group(0))
        self.assertIn("if (isScreen()) return undefined;", part("dashboards.js", "showNode"))

    def test_the_scripts_are_there_in_time(self):
        self.assertIn("screens.js", d_aquila.PAGE_FILES)
        for before, after in (("services.js", "screens.js"), ("clusters.js", "app.js"), ("screens.js", "app.js")):
            self.assertLess(INDEX.index(f"./{before}"), INDEX.index(f"./{after}"))


if __name__ == "__main__":
    unittest.main()
