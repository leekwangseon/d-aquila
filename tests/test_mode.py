"""What an installation for monitoring only leaves out, and whom it lets in. No server and no Slurm are needed."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

import windows_launcher
from backend import d_aquila, mode


ROOT = Path(__file__).resolve().parents[1]


class Settings(unittest.TestCase):
    def test_without_a_choice_everything_is_as_before(self):
        self.assertEqual(mode.read({}), mode.Mode())
        self.assertEqual(mode.read({"D_AQUILA_MODE": "", "D_AQUILA_BIND": "", "D_AQUILA_LOGIN": ""}), mode.Mode())
        self.assertFalse(mode.Mode().monitor or mode.Mode().local_only or mode.Mode().admins_only or mode.Mode().off)

    def test_monitoring_is_for_administrators_on_the_server_itself(self):
        chosen = mode.read({"D_AQUILA_MODE": "monitor"})
        self.assertTrue(chosen.monitor and chosen.local_only and chosen.admins_only)
        self.assertEqual((chosen.bind, chosen.collects, chosen.admin_groups), ("127.0.0.1", False, {"sudo"}))
        self.assertIn("prometheus.manage", chosen.off)
        self.assertLessEqual(chosen.off, set(d_aquila.default_permission_matrix()))

    def test_more_can_be_opened_one_by_one(self):
        chosen = mode.read({"D_AQUILA_MODE": "Monitor", "D_AQUILA_BIND": "10.0.0.5", "D_AQUILA_LOGIN": "everyone", "D_AQUILA_COLLECT": "true"})
        self.assertFalse(chosen.local_only or chosen.admins_only)
        self.assertEqual(chosen.off, mode.WORK)

    def test_the_words_of_the_installer_are_understood(self):
        self.assertEqual([mode.read({"D_AQUILA_MODE": "monitor", "D_AQUILA_BIND": word}).bind for word in ("all", "tunnel", "ALL")], ["0.0.0.0", "127.0.0.1", "0.0.0.0"])

    def test_administrators_are_named_with_commas(self):
        chosen = mode.read({"D_AQUILA_MODE": "monitor", "D_AQUILA_ADMIN_USERS": "hana, bora,", "D_AQUILA_ADMIN_GROUPS": "hpc-admins"})
        self.assertEqual((chosen.admin_users, chosen.admin_groups), ({"hana", "bora"}, {"hpc-admins"}))

    def test_a_guess_is_never_made(self):
        for name, value in (("MODE", "both"), ("BIND", "hub.example.org"), ("BIND", "10.0.0.5:8000"), ("LOGIN", "nobody"), ("ONDEMAND_URL", "ondemand.example.org"), ("ONDEMAND_URL", "javascript:alert(1)")):
            with self.subTest(name=name, value=value), self.assertRaises(SystemExit) as refused:
                mode.read({f"D_AQUILA_{name}": value})
            self.assertIn(value.lower(), str(refused.exception))


# Runs in a program of its own, because the mode is read once, when D-aquila starts.
WATCHING = '''
import json, sys
from unittest import mock
from backend import accounts, d_aquila, slurm_jobs
from fastapi.testclient import TestClient

GROUPS = {"root": ["root"], "hana": ["hana", "sudo"], "olaf": ["olaf"], "alice": ["alice"], "vera": ["vera"]}

def find(name):
    return accounts.Account(name, 1000, 1000, (1000,), "/home/" + name, "/bin/bash", tuple(GROUPS[name])) if name in GROUPS else None

def sign_in(name, password, peer="", make_home=True):
    assert not make_home
    if password != "right":
        raise d_aquila.HTTPException(status_code=401, detail="wrong")
    return name

mock.patch.object(accounts, "find", find).start()
mock.patch.object(accounts, "sign_in", sign_in).start()
client = TestClient(d_aquila.app, base_url="http://localhost:8000")
answer = {}
'''


class Watching(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Path(folder.name) / "d-aquila-config.json"
        self.audit = Path(folder.name) / "audit.log"

    def start(self, program: str, **settings: str) -> subprocess.CompletedProcess[str]:
        paths = f"""
            from pathlib import Path
            from backend import d_aquila
            d_aquila.GENERATED_DIR, d_aquila.CONFIG_PATH, d_aquila.AUDIT_LOG_PATH = Path({str(self.settings.parent)!r}), Path({str(self.settings)!r}), Path({str(self.audit)!r})
            d_aquila.RUNTIME_CONFIG.clear()
            d_aquila.RUNTIME_CONFIG.update(d_aquila.load_runtime_config())
        """
        environment = {name: value for name, value in os.environ.items() if not name.startswith("D_AQUILA_")}
        return subprocess.run(
            [sys.executable, "-c", f"{textwrap.dedent(paths)}\n{WATCHING}\n{textwrap.dedent(program)}\nprint(json.dumps(answer))"],
            capture_output=True, encoding="utf-8", timeout=60, cwd=ROOT, env={**environment, "D_AQUILA_MODE": "monitor", **settings},
        )

    def ask(self, program: str, **settings: str) -> dict:
        done = self.start(program, **settings)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.splitlines()[-1])

    def test_only_what_is_on_the_list_is_there(self):
        """The list and the program have to agree in both directions, so that nothing is forgotten and nothing is left over."""
        program = """
            there = [(method, route.path) for route in d_aquila.app.router.routes for method in sorted(getattr(route, "methods", None) or ["FOLDER"])]
            answer["there"] = sorted(there)
        """
        listed = sorted((method, path) for method, paths in d_aquila.WATCHING.items() for path in paths)
        folders = [("FOLDER", "/assets"), ("FOLDER", "/vendor")]
        self.assertEqual([tuple(part) for part in self.ask(program)["there"]], sorted(listed + folders))
        collecting = sorted((method, path) for method, paths in d_aquila.COLLECTING.items() for path in paths)
        self.assertEqual([tuple(part) for part in self.ask(program, D_AQUILA_COLLECT="true")["there"]], sorted(listed + folders + collecting))

    def test_a_false_host_opens_no_door(self):
        """The address of a request can be put together with the Host header, and then "x?" in it hides the path from whoever looks there."""
        program = """
            for host in ("localhost", "x?", "x/y", "x#", "a/api/health?"):
                answer[host] = [client.get(path, headers={"Host": host}).status_code for path in ("/api/audit", "/api/access-model", "/api/logs", "/api/history", "/api/health", "/app.js")]
            answer["me"] = client.get("/api/auth/me").json()["permissions"]
            answer["changes"] = [client.post(path, json={}, headers={"Host": "x?"}).status_code for path in ("/api/access-model", "/api/admin/check")]
        """
        for mode in ("monitor", "full"):
            answer = self.ask(program, D_AQUILA_MODE=mode)
            self.assertEqual((answer.pop("me"), answer.pop("changes")), ([], [401, 401]), mode)
            self.assertEqual(list(answer.values()), [[401, 401, 401, 401, 200, 200]] * 5, mode)

    def test_no_way_of_writing_an_address_opens_a_page_for_administrators(self):
        """For the router two ways of writing can be the same page, so every page is asked for in many of them."""
        program = """
            mock.patch.object(accounts, "sign_in", lambda name, password, peer="", make_home=True: name).start()
            assert client.post("/api/auth/login", json={"username": "alice", "password": "right"}).status_code == 200
            pages = sorted({route.path for route in d_aquila.app.router.routes if "GET" in (getattr(route, "methods", None) or ())} & d_aquila.OPS_PATHS)
            spellings = ("%s", "%s%%0a", "%s%%0d%%0a", "%s%%00", "%s/", "/%s", "%s%%20", "%s%%3f", "%s%%23", "%s%%09", "%s;a", "/.%s", "%s%%0b", "%s%%7f", "%s%%c2%%85", "%s%%e2%%80%%a8")
            answer["pages"] = len(pages)
            answer["open"] = [page + how for page in pages for how in spellings if client.get("http://localhost:8000" + how % page, follow_redirects=False).status_code not in (401, 403, 404, 307)]
            answer["upper"] = [page for page in pages if client.get(page.replace("/api/", "/API/")).status_code != 404]
            # The second lock holds without the first one as well.
            answer["names"] = sorted({d_aquila.page_asked_for({"type": "http", "method": "GET", "path": page + end, "root_path": "", "headers": []}) for page in pages for end in ("", chr(10))} - {""}) == pages
            answer["fine"] = [client.get(path).status_code for path in ("/api/auth/me", "/api/system", "/app.js")]
        """
        for mode in ("monitor", "full"):
            answer = self.ask(program, D_AQUILA_MODE=mode, D_AQUILA_LOGIN="everyone")
            self.assertGreater(answer.pop("pages"), 15)
            self.assertEqual(answer, {"open": [], "upper": [], "names": True, "fine": [200, 200, 200]}, mode)

    def test_a_file_of_the_page_is_always_sent_whole(self):
        """A list of thousands of parts would keep the server busy, and nobody has to sign in for it."""
        answer = self.ask("""
            import time
            whole = client.get("/app.js")
            began = time.monotonic()
            parts = client.get("/app.js", headers={"Range": "bytes=" + ",".join(f"{at}-{at}" for at in range(0, 16000, 2))})
            answer["same"] = [parts.status_code, parts.content == whole.content, time.monotonic() - began < 1]
            answer["folder"] = client.get("/" + next(path.relative_to(d_aquila.ROOT).as_posix() for path in (d_aquila.ROOT / "vendor").rglob("*.js")), headers={"Range": "bytes=0-1"}).status_code
        """)
        self.assertEqual(answer, {"same": [200, True, True], "folder": 200})

    def test_nobody_is_told_which_addresses_there_are(self):
        program = 'answer["lists"] = [client.get(path).status_code for path in ("/docs", "/redoc", "/openapi.json")]'
        for mode in ("monitor", "full"):
            self.assertEqual(self.ask(program, D_AQUILA_MODE=mode), {"lists": [404] * 3}, mode)

    def test_what_nobody_may_do_without_an_account(self):
        answer = self.ask("""
            answer["long"] = client.post("/api/auth/login", content=b'{"username": "' + b"x" * 70000 + b'"}').status_code
            answer["login"] = client.post("/api/auth/login", json={"username": "hana", "password": "wrong"}).status_code
            before = d_aquila.AUDIT_LOG_PATH.read_text()
            answer["logout"] = [client.post("/api/auth/logout").status_code for _ in range(3)]
            answer["quiet"] = d_aquila.AUDIT_LOG_PATH.read_text() == before
            answer["nobody"] = d_aquila.has_permission(None, "dashboard.view")
            page = client.get("/")
            answer["frame"] = [page.headers["X-Frame-Options"], page.headers["Content-Security-Policy"]]
        """)
        self.assertEqual(answer, {"long": 413, "login": 401, "logout": [200] * 3, "quiet": True, "nobody": False, "frame": ["SAMEORIGIN", "frame-ancestors 'self'"]})

    def test_a_request_for_approval_holds_a_job_and_nothing_else(self):
        """Everybody who works on approvals reads the list, so one bad row would close it for all of them."""
        answer = self.ask("""
            mock.patch.object(accounts, "sign_in", lambda name, password, peer="", make_home=True: name).start()
            d_aquila.audit = lambda *more, **others: None
            assert client.post("/api/auth/login", json={"username": "alice", "password": "right"}).status_code == 200
            deep = []
            for _ in range(200):
                deep = [deep]
            def request(**parameters):
                return client.post("/api/approvals", json={"template_id": "cpu-basic", "parameters": parameters}).status_code
            answer["bad"] = [request(cpu="many"), request(cpu=10 ** 9), request(name=deep), request(name={"a": 1}), request(script="x" * 300000)]
            answer["fine"] = request(cpu="4", name="first", extra=deep, gpu=None)
            answer["kept"] = [row["parameters"] for row in client.get("/api/approvals").json()["approvals"]]
            answer["many"] = sorted({request() for _ in range(49)}) + [request()]
        """, D_AQUILA_MODE="full")
        self.assertEqual(answer, {"bad": [400] * 5, "fine": 200, "kept": [{"cpu": 4, "name": "first"}], "many": [200, 429]})

    def test_nothing_that_works_on_jobs_or_files_is_on_the_list(self):
        for path in d_aquila.WATCHING["POST"] | d_aquila.COLLECTING["POST"]:
            self.assertNotRegex(path, r"job|files|jupyter|approvals|submit")
        for path in d_aquila.WATCHING["GET"]:
            self.assertNotRegex(path, r"files|jupyter|approvals|submit|script|output|docs|openapi")

    def test_slurm_is_only_asked(self):
        answer = self.ask("""
            run = mock.patch.object(slurm_jobs.subprocess, "run").start()
            for command in (["sbatch"], ["scancel", "1"], ["scontrol", "hold", "1"], ["scontrol", "update", "job=1"], ["scontrol", "write", "batch_script", "1"], ["sacctmgr", "show", "user"], ["scontrol"], ["sacctmgr", "-n", "-i", "add", "user"], ["sacctmgr", "delete", "event"], ["sreport", "-P", "user", "top"], ["sreport"]):
                try:
                    slurm_jobs._execute("local", command, None)
                except d_aquila.HTTPException as exc:
                    answer[" ".join(command)] = exc.status_code
            answer["ran"] = run.call_count
            for command in (["sinfo", "--version"], ["squeue"], ["sacct"], ["scontrol", "show", "node", "-o"], ["sacctmgr", "-n", "-P", "show", "event", "start=now-1days"], ["sreport", "-P", "cluster", "utilization"]):
                slurm_jobs._execute("local", command, None)
            answer["asked"] = run.call_count
        """)
        self.assertEqual((answer.pop("ran"), answer.pop("asked")), (0, 6))
        self.assertEqual((len(answer), set(answer.values())), (11, {403}))

    def test_administrators_come_in_and_others_do_not(self):
        answer = self.ask("""
            d_aquila.RUNTIME_CONFIG["access_model"]["operator_users"] = ["olaf"]
            for name in GROUPS:
                answer[name] = client.post("/api/auth/login", json={"username": name, "password": "right"}).status_code
            answer["often"] = [client.post("/api/auth/login", json={"username": "alice", "password": "right"}).status_code for _ in range(12)][-1]
            client.post("/api/auth/login", json={"username": "olaf", "password": "right"})
            answer["me"] = client.get("/api/auth/me").json()
            answer["queue"] = client.get("/api/access-model").status_code
            d_aquila.RUNTIME_CONFIG["access_model"]["operator_users"] = []
            answer["later"] = client.get("/api/access-model").status_code
        """)
        self.assertEqual([answer[name] for name in ("root", "hana", "olaf", "alice")], [200, 200, 200, 403])
        self.assertEqual(answer["often"], 403)  # The password was right each time, so nobody is locked out.
        self.assertEqual((answer["queue"], answer["later"]), (200, 401))  # Whoever loses the role is out at once.
        self.assertEqual((answer["me"]["mode"], answer["me"]["role"], answer["me"]["collects"]), ("monitor", "operator", False))
        self.assertFalse({"jobs.submit", "jobs.cancel", "files.manage", "prometheus.manage"} & set(answer["me"]["permissions"]))
        self.assertIn("ops.view", answer["me"]["permissions"])
        self.assertIn('"denied"', self.audit.read_text(encoding="utf-8"))

    def test_whoever_has_no_account_any_more_is_out(self):
        """A role may be given by name, and that name stays on the list when the account is gone."""
        answer = self.ask("""
            d_aquila.RUNTIME_CONFIG["access_model"]["admin_users"] = ["alice"]
            answer["in"] = client.post("/api/auth/login", json={"username": "alice", "password": "right"}).status_code
            answer["there"] = client.get("/api/access-model").status_code
            away = mock.patch.object(accounts, "find", side_effect=OSError("nobody can be asked"))
            away.start()
            answer["nobody knows"] = client.get("/api/auth/me").json()["authenticated"]
            away.stop()
            del GROUPS["alice"]
            answer["gone"] = client.get("/api/access-model").status_code
            GROUPS["alice"] = ["alice"]
            answer["again"] = client.get("/api/access-model").status_code
        """)
        self.assertEqual(answer, {"in": 200, "there": 200, "nobody knows": True, "gone": 401, "again": 401})

    def test_everybody_may_come_in_where_that_was_chosen(self):
        answer = self.ask("""
            answer["alice"] = client.post("/api/auth/login", json={"username": "alice", "password": "right"}).status_code
            answer["me"] = client.get("/api/auth/me").json()
            answer["logs"] = client.get("/api/logs").status_code
        """, D_AQUILA_LOGIN="everyone")
        self.assertEqual((answer["alice"], answer["logs"], answer["me"]["role"]), (200, 403, "user"))

    def test_the_settings_do_not_stand_in_the_way_of_the_other_mode(self):
        self.settings.write_text(json.dumps({"prometheus": {"url": "http://other.example.org:9090", "node_targets": []}, "access_model": {"permissions": {"jobs.submit": ["admin"]}}}), encoding="utf-8")
        answer = self.ask("""
            client.post("/api/auth/login", json={"username": "root", "password": "right"})
            shown = client.get("/api/access-model").json()["access_model"]
            answer["shown"] = sorted(shown["permissions"])
            answer["admins"] = shown.pop("installed_admins")
            answer["saved"] = client.post("/api/access-model", json=shown).status_code
            answer["prometheus"] = client.get("/api/health").json()["prometheus_url"]
        """, D_AQUILA_ADMIN_USERS="hana")
        self.assertNotIn("jobs.submit", answer["shown"])
        self.assertIn("jobs.view", answer["shown"])
        self.assertEqual((answer["admins"], answer["saved"]), ({"users": ["hana"], "groups": ["sudo"]}, 200))
        self.assertEqual(answer["prometheus"], "http://localhost:9090")  # The form for another one is not there.
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(saved["access_model"]["permissions"]["jobs.submit"], ["admin"])
        self.assertEqual(saved["prometheus"]["url"], "http://other.example.org:9090")
        self.assertNotIn("job_policy", saved)  # D_AQUILA_ENABLE_SUBMIT still decides once jobs are switched on.

    def test_the_way_to_open_ondemand(self):
        answer = self.ask("""
            client.post("/api/auth/login", json={"username": "root", "password": "right"})
            address = lambda: client.get("/api/auth/me").json()["ondemand_url"]
            save = lambda text: client.post("/api/ondemand", json={"url": text}).status_code
            answer["steps"] = [address(), save("ondemand"), address(), save(" https://b.example.org/ "), address(), save(""), address(), save("https://a.example.org"), address()]
        """, D_AQUILA_ONDEMAND_URL="https://a.example.org")
        self.assertEqual(answer["steps"], ["https://a.example.org", 400, "https://a.example.org", 200, "https://b.example.org/", 200, "", 200, "https://a.example.org"])
        self.assertIsNone(json.loads(self.settings.read_text(encoding="utf-8"))["ondemand_url"])

    def test_without_a_login_only_this_server_is_served(self):
        answer = self.ask("""
            answer["here"] = [client.get("/api/auth/me", headers={"host": host}).status_code for host in ("localhost:8000", "127.0.0.1:8000")]
            answer["elsewhere"] = client.get("/api/auth/me", headers={"host": "evil.example.org:8000"}).status_code
            answer["foreign page"] = client.post("/api/access-model", json={}, headers={"origin": "https://evil.example.org"}).status_code
        """, D_AQUILA_AUTH_MODE="disabled")
        self.assertEqual(answer, {"here": [200, 200], "elsewhere": 400, "foreign page": 403})
        refused = self.start("", D_AQUILA_AUTH_MODE="disabled", D_AQUILA_BIND="0.0.0.0")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("may only listen on 127.0.0.1", refused.stderr)

    def test_everybody_sees_what_keeps_jobs_from_working(self):
        """And whoever looks after the servers sees all of it."""
        answer = self.ask("""
            from backend import alerts
            found = [alerts.Problem(kind, "a", f"{kind} title", "why", server="a") for kind in ("node.down", "disk.failed", "gpu.failed", "storage.down")]
            answer["stranger"] = client.get("/api/problems").status_code
            d_aquila.WATCHER.problems.update(alerts.Findings(found), 1000.0)
            for name in ("alice", "root"):
                client.post("/api/auth/login", json={"username": name, "password": "right"})
                shown = client.get("/api/problems").json()
                answer[name] = [row["kind"] for row in shown["problems"]]
            answer["looked"], answer["limits"] = shown["looked"], shown["limits"]
        """, D_AQUILA_LOGIN="everyone")
        self.assertEqual(answer, {
            "stranger": 401, "alice": ["node.down", "storage.down"], "root": ["node.down", "disk.failed", "gpu.failed", "storage.down"], "looked": None, "limits": {"gpu": 85, "storage": 90, "room": 32, "places": {}},
        })

    def test_problems_are_taken_and_paused(self):
        """By administrators and operators. Whoever may only look sees who does what, and everybody else nothing of it."""
        self.settings.write_text(json.dumps({"access_model": {"operator_users": ["olaf"], "viewer_users": ["vera"]}}), encoding="utf-8")
        answer = self.ask("""
            import time
            from backend import alerts
            now = time.time()
            d_aquila.WATCHER = alerts.Watcher(d_aquila.GENERATED_DIR, [], dict, d_aquila.message_writer)
            d_aquila.nodes, d_aquila.disks_view = lambda: {"nodes": [{"name": "gpu01", "hostname": "node01.cluster", "addr": "10.0.0.1"}]}, lambda: []
            d_aquila.WATCHER.problems.update(alerts.Findings([alerts.Problem("node.down", "n1", "n1 꺼짐", server="n1"), alerts.Problem("disk.failed", "n2/x", "n2 디스크 고장", server="n2")]), now)
            def sign(name):
                client.post("/api/auth/login", json={"username": name, "password": "right"})
            def post(what, **body):
                return client.post("/api/problems/" + what, json=body)
            bodies = {"take": {"key": "node.down:n1", "on": True}, "pause": {"server": "", "until": now + 60}, "resume": {"id": "x"}}
            answer["stranger"] = [post(what, **body).status_code for what, body in bodies.items()]
            for name in ("alice", "vera"):
                sign(name)
                answer[name] = [post(what, **body).status_code for what, body in bodies.items()]
            sign("olaf")
            shown = post("take", key="node.down:n1", on=True).json()
            answer["taken"] = [(row["taken"] or {}).get("by") for row in shown["problems"]]
            shown = post("pause", server="N2.cluster", until=now + 3600, why="  new\\ndisk ").json()
            answer["paused"] = [row["paused"] for row in shown["problems"]]
            answer["pause"] = {key: value for key, value in shown["pauses"][0].items() if key in ("server", "by", "why")}
            answer["may"] = shown["may"]
            answer["other name"] = [row["server"] for row in post("pause", server="node01", until=now + 5000).json()["pauses"]]
            post("resume", id=client.get("/api/problems").json()["pauses"][-1]["id"])
            answer["wrong"] = [response.status_code for response in (
                post("take", key="node.down:n9", on=True), post("take", key="node.down:n1"), post("pause", server="n9", until=now + 60), post("pause", server=" ", until=now + 60), post("pause", until=now + 60),
                post("pause", server="", until=now - 5), post("pause", server="", until=now + 32 * 86400), post("pause", server="", until="soon"), post("pause", server="", until=now + 60, why="x" * 900),
                client.post("/api/problems/pause", content='{"server": "", "until": NaN}', headers={"Content-Type": "application/json"}), client.post("/api/problems/pause", content='{"server": "", "until": Infinity}', headers={"Content-Type": "application/json"}),
            )]
            for name in ("vera", "alice"):
                sign(name)
                seen = client.get("/api/problems").json()
                answer[name + " sees"] = [len(seen["problems"]), len(seen["pauses"]), [(row["taken"] or {}).get("by") for row in seen["problems"]], seen["may"]]
            sign("olaf")
            answer["resumed"] = [len(post("resume", id=id).json()["pauses"]) for id in (shown["pauses"][0]["id"], shown["pauses"][0]["id"])]
            answer["released"] = [row["taken"] for row in post("take", key="node.down:n1", on=False).json()["problems"]]
            answer["log"] = [[entry["user"], entry["action"], entry["detail"]["name"]] for entry in reversed(d_aquila.read_audit(20)) if entry["action"].startswith("alerts.")]
        """, D_AQUILA_LOGIN="everyone")
        self.assertEqual(answer, {
            "stranger": [401] * 3, "alice": [403] * 3, "vera": [403] * 3, "taken": ["olaf", None], "paused": [False, True], "pause": {"server": "n2", "by": "olaf", "why": "new disk"}, "may": True, "other name": ["n2", "gpu01"],
            "wrong": [404, 422, 404, 404, 422, 422, 422, 422, 422, 422, 422], "vera sees": [2, 1, ["olaf", None], False], "alice sees": [1, 0, [None], False], "resumed": [0, 0], "released": [None, None],
            "log": [["olaf", "alerts.take", "n1 꺼짐"], ["olaf", "alerts.pause", "n2"], ["olaf", "alerts.pause", "gpu01"], ["olaf", "alerts.resume", "gpu01"], ["olaf", "alerts.resume", "n2"], ["olaf", "alerts.release", "n1 꺼짐"]],
        })

    def test_a_service_that_nobody_has_to_watch(self):
        self.settings.write_text(json.dumps({"access_model": {"operator_users": ["olaf"], "viewer_users": ["vera"]}}), encoding="utf-8")
        answer = self.ask("""
            import time
            from backend import alerts
            now = time.time()
            d_aquila.WATCHER = alerts.Watcher(d_aquila.GENERATED_DIR, [], dict, d_aquila.message_writer)
            found = [("service.failed", "n1:lldpd.service weak", "n1"), ("service.failed", "n2:lldpd.service weak", "n2"), ("service.failed", "*:munge.service", ""), ("storage.down", "n1 folder /data", "n1"), ("disk.failed", "n2/x", "n2")]
            d_aquila.WATCHER.problems.update(alerts.Findings([alerts.Problem(kind, place, place, server=server) for kind, place, server in found]), now)
            def post(address, **body):
                return client.post("/api/problems/" + address, json=body)
            def left(shown):
                return [sorted(row["key"].partition(":")[2] for row in shown["problems"]), shown["unwatched"]]
            one = {"key": "service.failed:n1:lldpd.service weak", "everywhere": False}
            client.post("/api/auth/login", json={"username": "vera", "password": "right"})
            answer["vera"] = [post("ignore", **one).status_code, post("watch", server="", what="x").status_code]
            client.post("/api/auth/login", json={"username": "olaf", "password": "right"})
            answer["one"] = left(post("ignore", **one).json())
            answer["wrong"] = [post("ignore", **{**one, "key": key}).status_code for key in ("disk.failed:n2/x", "service.failed:n9:x.service", "x")]
            answer["all"] = left(post("ignore", key="service.failed:n2:lldpd.service weak", everywhere=True).json())
            post("ignore", key="service.failed:*:munge.service", everywhere=False)
            answer["folder"] = left(post("ignore", key="storage.down:n1 folder /data", everywhere=False).json())
            answer["again"] = [post("watch", server="", what="munge.service").json()["unwatched"] for _ in range(2)]
            answer["kept"] = json.loads(d_aquila.CONFIG_PATH.read_text(encoding="utf-8"))["unwatched"]
            answer["log"] = [[entry["action"], entry["detail"]["name"]] for entry in reversed(d_aquila.read_audit(20)) if entry["action"].startswith("alerts.")]
        """, D_AQUILA_LOGIN="everyone")
        lldpd, munge, data = {"server": "", "what": "lldpd.service"}, {"server": "", "what": "munge.service"}, {"server": "n1", "what": "/data"}
        others = ["*:munge.service", "n1 folder /data", "n2/x"]
        self.assertEqual(answer, {
            "vera": [403, 403], "one": [sorted([*others, "n2:lldpd.service weak"]), [{"server": "n1", "what": "lldpd.service"}]], "wrong": [404, 404, 404], "all": [others, [lldpd]],
            "folder": [["n2/x"], [lldpd, munge, data]], "again": [[lldpd, data]] * 2, "kept": [lldpd, data],
            "log": [["alerts.ignore", "n1 lldpd.service"], ["alerts.ignore", "lldpd.service"], ["alerts.ignore", "munge.service"], ["alerts.ignore", "n1 /data"], ["alerts.watch", "munge.service"]],
        })

    def test_alerts_speak_of_problems_only(self):
        self.settings.write_text(json.dumps({"alert_channels": {"enabled_events": ["node.down", "job.submit"], "known_problems": ["node.down"]}}), encoding="utf-8")
        answer = self.ask("""
            from backend import alerts
            client.post("/api/auth/login", json={"username": "root", "password": "right"})
            shown = client.get("/api/alert-channels").json()
            answer["kinds"] = sorted(set(alerts.PROBLEMS) - set(shown["events"]))
            form = {key: value for key, value in shown["alert_channels"].items() if key in d_aquila.AlertChannelsRequest.model_fields}
            answer["saved"] = client.post("/api/alert-channels", json=form).status_code
            answer["jobs"] = d_aquila.WATCHER.job_queue is None
        """)
        # These are only offered where there is something of the kind.
        self.assertEqual(answer, {"kinds": ["cluster.problem", "cluster.silent", "gear.down", "gear.failed", "kube.down", "kube.node", "kube.pod", "service.certificate", "service.down", "task.failed", "task.late", "ups.power"], "saved": 200, "jobs": True})
        self.assertIn("job.submit", json.loads(self.settings.read_text(encoding="utf-8"))["alert_channels"]["enabled_events"])


class Containers(unittest.TestCase):
    """What the container for monitoring may touch, and that its settings do not drift away from those of the other one."""

    def read(self, name: str) -> tuple[list[str], dict[str, str]]:
        text = (ROOT / name).read_text(encoding="utf-8")
        service = text.split("\n  d-aquila:\n")[1].split("\nvolumes:")[0]
        return re.findall(r"^      - (.+)$", service.split("volumes:\n")[1], re.M), dict(re.findall(r"^      (D_AQUILA_\w+): (.+)$", service, re.M))

    def test_monitoring_writes_nowhere_but_into_its_own_folder(self):
        self.assertEqual(self.read("docker-compose.monitor.yml")[0], ["./generated:/app/generated", "/:/host:ro"])

    def test_both_know_the_same_settings(self):
        monitor, full = self.read("docker-compose.monitor.yml")[1], self.read("docker-compose.yml")[1]
        self.assertEqual(set(monitor) - set(full), {"D_AQUILA_COLLECT"})
        self.assertEqual(
            {name for name in monitor.keys() & full.keys() if monitor[name] != full[name]},
            {"D_AQUILA_MODE", "D_AQUILA_BIND", "D_AQUILA_LOGIN", "D_AQUILA_SITE_AUTO"},
        )

    def test_the_program_reads_what_the_containers_set(self):
        program = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "backend").glob("*.py"))
        for name in ("docker-compose.monitor.yml", "docker-compose.yml"):
            for setting in self.read(name)[1]:
                self.assertIn(f'"{setting}"', program)


    def test_no_log_grows_without_end(self):
        for name, services in (("docker-compose.monitor.yml", 1), ("docker-compose.yml", 2)):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(text.count('    logging:\n      driver: json-file\n      options: { max-size: 10m, max-file: "3" }\n'), services, name)

    def test_the_prometheus_without_a_login_is_for_this_server(self):
        text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("--web.listen-address=${D_AQUILA_PROMETHEUS_BIND:-127.0.0.1}:", text)
        self.assertNotIn("--web.enable-lifecycle", text)


class WindowsPackages(unittest.TestCase):
    def test_they_carry_every_file_of_the_page(self):
        for name in ("package-windows.ps1", "package-windows-setup.ps1"):
            carried = set(re.findall(r'"([\w.-]+);\."', (ROOT / "scripts" / name).read_text(encoding="utf-8")))
            self.assertEqual((d_aquila.PAGE_FILES | {"VERSION"}) - carried, set(), name)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.program = self.folder / "built" / windows_launcher.EXE_NAME
        self.program.parent.mkdir()
        self.program.write_text("new", encoding="utf-8")
        for patch in (mock.patch.object(windows_launcher, "current_executable", lambda: self.program), mock.patch.object(windows_launcher, "default_install_dir", lambda: self.folder / "installed")):
            patch.start()
            self.addCleanup(patch.stop)

    def started(self, *words: str) -> str:
        """What the program does when somebody opens it: D-aquila itself, or the window that installs it."""
        done = []
        with mock.patch.object(windows_launcher, "run_app", lambda port, host: done.append("runs")), mock.patch.object(windows_launcher, "run_installer_gui", lambda: done.append("installs")):
            with mock.patch.object(sys, "argv", ["D-aquila-Windows.exe", *words]):
                windows_launcher.main()
        return " ".join(done)

    def test_what_opens_the_window_that_installs(self):
        self.assertEqual((self.started(), self.started("--run"), self.started("--setup")), ("installs", "runs", "installs"))
        (self.program.parent / "_internal").mkdir()  # Many programs have a folder of this name. One of them may lie in the folder with the downloads.
        with mock.patch.object(sys, "_MEIPASS", str(self.folder / "unpacked"), create=True):
            self.assertEqual((self.started(), self.started("--run"), self.started("--setup")), ("installs", "runs", "installs"))
        with mock.patch.object(sys, "_MEIPASS", str(self.program.parent / "_internal"), create=True):  # The build as a folder is ready to use where it lies.
            self.assertEqual((self.started(), self.started("--run"), self.started("--setup")), ("runs", "runs", "installs"))
        self.program = self.folder / "installed" / windows_launcher.EXE_NAME
        self.assertEqual(self.started(), "runs")

    def test_the_icons_of_the_other_installer_start_d_aquila(self):
        """It lets people choose the folder, and there the program does not know that it is installed."""
        lines = (ROOT / "installer" / "d-aquila-windows.iss").read_text(encoding="utf-8").splitlines()
        starts = [line for line in lines if 'Filename: "{app}\\{#MyAppExeName}"' in line]
        self.assertEqual((len(starts), [line for line in starts if 'Parameters: "--run"' not in line]), (3, []))

    def test_a_build_as_a_folder_is_copied_whole(self):
        (self.program.parent / "_internal" / "backend").mkdir(parents=True)
        (self.program.parent / "_internal" / "backend" / "d_aquila.py").write_text("new", encoding="utf-8")
        target = self.folder / "installed" / windows_launcher.EXE_NAME
        (self.folder / "installed" / "_internal").mkdir(parents=True)
        for path in (target, self.folder / "installed" / "_internal" / "of the one before"):
            path.write_text("old", encoding="utf-8")
        with mock.patch.object(sys, "_MEIPASS", str(self.program.parent / "_internal"), create=True):
            self.assertEqual(windows_launcher.install_app(self.folder / "installed", False, False), target)
        self.assertEqual([path.read_text(encoding="utf-8") for path in (target, self.folder / "installed" / "_internal" / "backend" / "d_aquila.py")], ["new", "new"])

    def test_the_folder_of_another_program_is_not_copied(self):
        (self.program.parent / "_internal").mkdir()
        windows_launcher.install_app(self.folder / "installed", False, False)
        self.assertFalse((self.folder / "installed" / "_internal").exists())

    def test_the_python_is_one_for_which_the_packages_are_ready(self):
        """pydantic-core 2.33.2 has no package for Windows and a Python after 3.13. Whoever raises the one raises the other."""
        self.assertIn("pydantic==2.11.7", (ROOT / "requirements-windows.txt").read_text(encoding="utf-8"))
        script = (ROOT / "scripts" / "install-windows.ps1").read_text(encoding="utf-8")
        self.assertIn("(3, 11) <= sys.version_info[:2] <= (3, 13)", script)
        self.assertEqual(re.findall(r'@\("py", "-([\d.]+)"\)', script), ["3.13", "3.12", "3.11"])

    @unittest.skipIf(os.name == "nt", "needs a program that does nothing for a while")
    def test_the_one_that_runs_is_found_and_ended(self):
        """Windows writes over no program that runs, and D-aquila has no window that somebody could close."""
        shutil.copy2(shutil.which("sleep"), self.program)
        self.assertEqual(windows_launcher.running_from(self.program), [])
        running = subprocess.Popen([str(self.program), "60"])
        self.addCleanup(running.kill)
        for _ in range(100):
            if found := windows_launcher.running_from(self.program):
                break
            time.sleep(0.05)
        self.assertEqual([process.pid for process in found], [running.pid])
        windows_launcher.end(found)
        self.assertIsNotNone(running.wait(5))


if __name__ == "__main__":
    unittest.main()
