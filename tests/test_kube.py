"""Kubernetes clusters that somebody added: what is read, what is a trouble, and what the page gets."""

from __future__ import annotations

import base64
import http.client
import http.server
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from backend import alerts, kube


ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000.0


def at(seconds_ago, now=NOW):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - seconds_ago))


def node(name, ready="True", gpus=0, pressure=(), closed=False, **more):
    conditions = [{"type": "Ready", "status": ready, "lastTransitionTime": at(600), "message": "kubelet is posting ready status"}, *({"type": kind, "status": "True", "lastTransitionTime": at(300)} for kind in pressure)]
    room = {"cpu": "63500m", "memory": "263000000Ki", **({"nvidia.com/gpu": str(gpus)} if gpus else {})}
    return {"metadata": {"name": name, "labels": {"node-role.kubernetes.io/worker": ""}}, "spec": {"unschedulable": closed}, "status": {"conditions": conditions, "allocatable": room, "capacity": room, "nodeInfo": {"kubeletVersion": "v1.31.2"}, **more}}


def pod(name, owner=("ReplicaSet", "web-5d4f8"), on="n1", phase="Running", waiting="", restarts=0, ended=None, reason="Error", gpus=None, space="default", created=3600, scheduled="True", message=""):
    box = {"name": "app", "ready": phase == "Running" and not waiting, "restartCount": restarts, "state": {"waiting": {"reason": waiting, "message": message}} if waiting else {"running": {}}}
    if ended is not None:
        box["lastState"] = {"terminated": {"finishedAt": at(ended), "reason": reason, "exitCode": 137}}
    spec = {"nodeName": on, "containers": [{"name": "app", "env": [{"name": "PASSWORD", "value": "very-secret"}], "resources": {"limits": gpus or {}, "requests": gpus or {}}}]}
    return {
        "metadata": {"name": name, "namespace": space, "creationTimestamp": at(created), "labels": {"pod-template-hash": "5d4f8"}, "ownerReferences": [{"kind": owner[0], "name": owner[1], "controller": True}] if owner else []},
        "spec": spec, "status": {"phase": phase, "startTime": at(created), "containerStatuses": [box] if phase != "Pending" or waiting else [], "conditions": [{"type": "PodScheduled", "status": scheduled, "message": message}]},
    }


def read(nodes=(), pods=(), **more):
    """A row as Clusters.rows() gives it."""
    return {"id": "c1", "name": "lab", "address": "https://192.0.2.1:6443", "state": "ok", "said": "", "since": None, "read": NOW, "more": False, "nodes": list(map(kube.node_of, nodes)), "pods": [row for row in map(kube.pod_of, pods) if row], **more}


class Api:
    """A server that answers like the API of a cluster, two rows at a time."""

    def __init__(self, test, nodes=(), pods=()):
        self.lists, self.asked, self.status, self.expire = {"/api/v1/nodes": list(nodes), "/api/v1/pods": list(pods)}, [], 200, 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                place = urlsplit(self.path)
                asked = parse_qs(place.query)
                outer.asked.append((self.command, self.path, self.headers["Authorization"]))
                begin, status = int(asked.get("continue", ["0"])[0]), outer.status
                if begin and outer.expire:
                    outer.expire, status = outer.expire - 1, 410
                rows = outer.lists[place.path]
                more = str(begin + 2) if len(rows) > begin + 2 else ""
                body = json.dumps({"metadata": {"continue": more}, "items": rows[begin:begin + 2]} if status == 200 else {"kind": "Status"}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        test.addCleanup(server.server_close)
        test.addCleanup(server.shutdown)
        self.row = {"id": "c1", "name": "lab", "address": f"https://127.0.0.1:{server.server_port}", "ca": "", "token": "key-1"}

    def line(self, row, limit):
        place = urlsplit(row["address"])
        return http.client.HTTPConnection(place.hostname, place.port, timeout=limit)

    def look(self):
        return kube.look(self.row, self.line, 10)


class Reading(unittest.TestCase):
    def test_page_by_page_and_only_what_is_needed(self):
        api = Api(self, [node(f"n{number}") for number in range(5)], [pod(f"web-{number}") for number in range(3)])
        seen = api.look()
        self.assertEqual((seen["why"], len(seen["nodes"]), len(seen["pods"]), seen["more"]), ("", 5, 3, False))
        self.assertEqual({(method, key) for method, _path, key in api.asked}, {("GET", "Bearer key-1")})
        self.assertNotIn("very-secret", json.dumps(seen))

    def test_a_list_that_changed_between_two_pages_is_asked_once_more(self):
        api = Api(self, [node(f"n{number}") for number in range(3)])
        api.expire = 1
        self.assertEqual((api.look()["why"], len(api.look()["nodes"])), ("", 3))
        api.expire = 9
        self.assertEqual(api.look(), {"why": "silent"})

    def test_why_it_does_not_work(self):
        api = Api(self)
        for status, why in ((401, "account"), (403, "rights"), (500, "silent"), (404, "strange")):
            api.status = status
            self.assertEqual(api.look(), {"why": why})
            self.assertTrue(kube.explain(why))
        self.assertEqual(kube.look({**api.row, "address": "https://127.0.0.1:1"}, api.line, 5), {"why": "silent"})

    def test_the_last_answer_stays_with_its_time(self):
        rows, answers = [{"id": "c1", "name": "lab", "address": "a", "token": "k", "ca": "secret-ca"}], [{"why": "", "nodes": [1], "pods": [], "more": False}, {"why": "silent"}, {"why": "silent"}]
        found = kube.Clusters(lambda: rows, lambda _: answers.pop(0))
        self.assertEqual(found.rows()[0]["state"], "new")
        found.round()
        self.assertEqual((found.rows()[0]["state"], found.rows()[0]["nodes"]), ("ok", [1]))
        found.round()
        [row] = found.rows()
        self.assertEqual((row["state"], row["nodes"], bool(row["read"]), bool(row["said"])), ("bad", [1], True, True))
        found.round()
        self.assertEqual(found.rows()[0]["since"], row["since"])
        self.assertFalse({"token", "ca"} & found.rows()[0].keys())
        rows[0] = {**rows[0], "address": "b"}  # Another cluster behind the same row.
        self.assertEqual((found.rows()[0]["state"], found.rows()[0]["nodes"]), ("new", []))


class Words(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual([kube.quantity(text) for text in ("1500m", "2", "16Gi", "1e3", "", None, "?", "5Xi")], [1.5, 2, 17179869184, 1000, 0, 0, 0, 0])

    def test_what_is_a_gpu(self):
        for name in ("nvidia.com/gpu", "nvidia.com/gpu.shared", "nvidia.com/mig-1g.10gb", "amd.com/gpu", "gpu.intel.com/i915", "habana.ai/gaudi"):
            self.assertTrue(kube.is_gpu(name), name)
        for name in ("cpu", "memory", "nvidia.com/gpumem", "nvidia.com/gpucores", "gpu.intel.com/memory.max", "gpu.intel.com/i915_monitoring", "rdma/hca", "hugepages-1Gi", "example.com/fpga"):
            self.assertFalse(kube.is_gpu(name), name)

    def test_whose_pod_it_is(self):
        self.assertEqual([kube.pod_of(pod("x", owner))["kind"] + ":" + kube.pod_of(pod("x", owner))["owner"] for owner in (("ReplicaSet", "web-5d4f8"), ("ReplicaSet", "odd"), ("Job", "train"), ("Node", "n1"), None)], ["Deployment:web", "ReplicaSet:odd", "Job:train", "Node:x", ":"])

    def test_what_runs_before_gives_its_gpus_back(self):
        spec = {"containers": [{"resources": {"limits": {"nvidia.com/gpu": "1"}}}, {"resources": {"limits": {"nvidia.com/gpu": "2", "cpu": "4"}}}], "initContainers": [{"resources": {"limits": {"nvidia.com/gpu": "2"}}}, {"resources": {"limits": {"amd.com/gpu": 1}}}]}
        self.assertEqual(kube.wanted_gpus(spec), {"nvidia.com/gpu": 3, "amd.com/gpu": 1})

    def test_answers_with_holes_are_no_trouble(self):
        self.assertIsNone(kube.node_of({}))
        self.assertIsNone(kube.pod_of({"metadata": None}))
        self.assertEqual(kube.pod_of({"metadata": {"name": "x"}, "status": {"containerStatuses": None}})["state"], "ok")
        self.assertFalse(kube.node_of({"metadata": {"name": "x"}})["ready"])


class Troubles(unittest.TestCase):
    def judge(self, *rows, known=(), off=()):
        return kube.judge(list(rows), known, NOW, lambda name: f"srv-{name}", off)

    def titles(self, *pods, nodes=()):
        return [problem.title for problem in self.judge(read(nodes or [node("n1")], pods)).bad]

    def test_a_cluster_that_works(self):
        found = self.judge(read([node("n1")], [pod("web-1")]))
        self.assertEqual(found.bad, [])
        self.assertLessEqual({"kube.down:c1", "kube.node:c1/n1", "kube.node:c1/n1:disk weak", "kube.pod:c1/default/Deployment/web"}, found.good)

    def test_a_node_that_is_away_and_one_without_room(self):
        found = self.judge(read([node("n1", "Unknown"), node("n2", "False"), node("n3", pressure=["DiskPressure"])], [pod("web-1", on="n1", waiting="CrashLoopBackOff")]))
        self.assertEqual([(problem.place, problem.server, alerts.is_urgent(problem.key)) for problem in found.bad], [("c1/n1", "srv-n1", True), ("c1/n2", "srv-n2", True), ("c1/n3:disk weak", "srv-n3", False)])
        self.assertNotIn("kube.pod:c1/default/Deployment/web", found.good)  # Nobody knows how a pod on n1 is.
        found = self.judge(read([node("n1", "Unknown")]), off={"srv-n1"})
        self.assertEqual((found.bad, "kube.node:c1/n1" in found.good), ([], False))  # People hear of the server.

    def test_pods_that_do_not_run(self):
        self.assertEqual(self.titles(pod("a", waiting="CrashLoopBackOff", restarts=9)), ["default/web 파드가 계속 다시 시작함"])
        self.assertEqual(self.titles(pod("a", waiting="ErrImagePull", phase="Pending")), ["default/web 파드가 이미지를 받지 못함"])
        self.assertEqual(self.titles(pod("a", waiting="CreateContainerConfigError", phase="Pending")), ["default/web 파드가 시작하지 못함"])
        self.assertEqual(self.titles(pod("a", on="", phase="Pending", scheduled="False")), ["default/web 파드가 들어갈 노드가 없음"])
        self.assertEqual(self.titles(pod("a", on="", phase="Pending", scheduled="False", created=60)), [])

    def test_between_two_crashes_a_pod_looks_fine(self):
        self.assertEqual(self.titles(pod("a", restarts=9, ended=200)), ["default/web 파드가 계속 다시 시작함"])
        self.assertEqual(self.titles(pod("a", restarts=9, ended=700), pod("b", restarts=1, ended=10)), [])
        self.assertLess(kube.LATELY, alerts.START_AFTER_KIND["kube.pod"])  # So a single restart is never told.

    def test_memory_is_named(self):
        [problem] = self.judge(read([node("n1")], [pod("a", waiting="CrashLoopBackOff", restarts=4, ended=100, reason="OOMKilled")])).bad
        self.assertIn("메모리 한도", problem.detail)

    def test_many_pods_of_one_kind_are_one_trouble_and_jobs_are_none(self):
        self.assertEqual(len(self.titles(*(pod(f"a{number}", waiting="ImagePullBackOff") for number in range(20)))), 1)
        self.assertEqual(self.titles(pod("a", ("Job", "train"), waiting="CrashLoopBackOff"), pod("b", None, waiting="ErrImagePull")), [])

    def test_what_nobody_sees_stays_and_what_was_taken_out_ends(self):
        known = {"kube.node:c1/n1", "kube.pod:c1/default/Deployment/web", "kube.down:c2", "kube.node:c2/n1"}
        found = self.judge(read(state="bad", said="silent", since=NOW - 60), known=known)
        self.assertEqual(([problem.key for problem in found.bad], found.good, found.gone), (["kube.down:c1"], set(), {"kube.down:c2", "kube.node:c2/n1"}))
        self.assertEqual(self.judge(read([node("n2")]), known=known).gone, known)
        self.assertEqual(self.judge(read([node("n2")], more=True), known=known).gone, {"kube.down:c2", "kube.node:c2/n1"})
        self.assertEqual(self.judge(read(state="new"), known=known).gone, {"kube.down:c2", "kube.node:c2/n1"})


class ThePage(unittest.TestCase):
    ROW = read(
        [node("n1", gpus=8), node("n2", gpus=8), node("n3", "False")],
        [pod("web-1"), pod("bad-1", waiting="ErrImagePull", phase="Pending"), pod("train-1", ("Job", "train"), "n2", gpus={"nvidia.com/gpu": "4"}), pod("train-2", ("Job", "train"), "", "Pending", gpus={"nvidia.com/gpu": "8"}, scheduled="False", created=60)],
    )

    def page(self, **how):
        return kube.for_the_page(self.ROW, NOW, lambda name: "srv-1" if name == "n1" else "", **how)

    def test_who_has_the_gpus(self):
        page = self.page()
        self.assertEqual([(row["name"], row["server"], row["gpus"], row["used"], row["pods"]) for row in page["nodes"]], [("n3", "", 0, 0, 0), ("n1", "srv-1", 8, 0, 2), ("n2", "", 8, 4, 1)])
        self.assertEqual(page["counts"], {"nodes": 3, "ready": 2, "pods": 4, "running": 2, "wrong": 1, "waits": 1, "gpus": 16, "used": 4, "wanted": 8})

    def test_which_pods(self):
        names = lambda **how: [row["name"] for row in self.page(**how)["pods"]]  # noqa: E731
        self.assertEqual(names(), ["bad-1", "train-2", "train-1", "web-1"])
        self.assertEqual((names(which="wrong"), names(which="gpu"), names(find="TRAIN n2"), names(find="nobody")), (["bad-1"], ["train-2", "train-1"], ["train-1"], []))


@unittest.skipIf(os.name == "nt" or not shutil.which("openssl"), "needs bash and openssl")
class TheCode(unittest.TestCase):
    """The script against a kubectl that is made up, and its code back into the program."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.path = Path(cls.folder.name)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=kubernetes", "-keyout", cls.path / "key", "-out", cls.path / "ca"], check=True, capture_output=True)
        cls.ca = (cls.path / "ca").read_text()
        kubectl = cls.path / "kubectl"
        kubectl.write_text(f"""#!/bin/bash
echo "$*" >> {cls.path}/calls
case "$*" in
  "apply -f -") cat > {cls.path}/yaml ;;
  *data.token*) printf %s key-1 | base64 -w0 ;;
  *data.ca*) base64 -w0 {cls.path}/ca ;;
  *cluster.server*) printf %s "$SERVER" ;;
  *clusters*name*) printf %s 'la"b' ;;
esac
""")
        kubectl.chmod(0o755)

    def run_script(self, *more, server="https://192.0.2.7:6443"):
        (self.path / "calls").write_text("")
        done = subprocess.run(["bash", str(ROOT / "scripts" / "kubernetes-reader.sh"), *more], capture_output=True, text=True, timeout=60, env={**os.environ, "PATH": f"{self.path}:{os.environ['PATH']}", "SERVER": server})
        return done.returncode, done.stdout, done.stderr

    def test_the_code_of_the_script_is_read_again(self):
        status, said, _ = self.run_script()
        self.assertEqual(status, 0)
        self.assertEqual(kube.read_code(said), {"name": "lab", "address": "https://192.0.2.7:6443", "ca": self.ca, "token": "key-1"})
        wrapped = "\n".join(re.findall(".{1,76}", said.split("KUBE1.")[1].strip()))
        self.assertEqual(kube.read_code(f"KUBE1.{wrapped}")["token"], "key-1")
        self.assertEqual(kube.read_code(self.run_script("--name", "Lab 2", "--address", "https://kube.example.com/k8s/")[1])["address"], "https://kube.example.com/k8s")

    def test_an_address_that_leads_to_the_server_itself_is_replaced(self):
        address = kube.read_code(self.run_script(server="https://127.0.0.1:6444")[1])["address"]
        self.assertRegex(address, r"^https://.+:6444$")
        self.assertNotIn("127.0.0.1", address)

    def test_the_account_may_only_read_nodes_and_pods(self):
        self.run_script()
        rules = (self.path / "yaml").read_text()
        self.assertEqual((re.findall("resources: .*", rules), re.findall("verbs: .*", rules)), (["resources: [nodes, pods]"], ["verbs: [get, list]"]))
        self.assertEqual(self.run_script("--remove")[0], 0)
        self.assertNotIn("delete namespace", (self.path / "calls").read_text())

    def test_what_is_no_code(self):
        whole = self.run_script()[1].split("KUBE1.")[1].strip()
        broken = base64.b64encode(json.dumps({"name": "x", "address": "http://192.0.2.1", "ca": base64.b64encode(self.ca.encode()).decode(), "token": "t"}).encode()).decode()
        for text in ("", "hello", f"KUBE1.{whole[:200]}", f"KUBE1.{broken}"):
            with self.assertRaises(ValueError):
                kube.read_code(text)

    def test_from_the_settings_to_the_page(self):
        from backend import d_aquila

        api, settings = Api(self, [node("n1")], [pod("web-1")]), {"kubernetes": []}
        code, rights = self.run_script("--address", api.row["address"])[1], []
        clusters = kube.Clusters(d_aquila.typed_kubernetes, lambda row: kube.look(row, api.line, 10))
        with mock.patch.multiple(d_aquila, RUNTIME_CONFIG=settings, KUBE=clusters, save_runtime_config=mock.Mock(), audit=mock.Mock(), session_user=lambda _: "kim", require_permission=lambda _, right: rights.append(right), server_called=lambda: lambda _: "", servers_off=set, WATCHER=SimpleNamespace(problems=SimpleNamespace(items={}))):
            first = d_aquila.add_kubernetes(d_aquila.KubernetesRequest(code=code), username="")
            again = d_aquila.add_kubernetes(d_aquila.KubernetesRequest(code=code, name="Lab"), username="")
            self.assertEqual(([row["name"] for row in first["clusters"]], [(row["name"], row["state"], row["nodes"], row["pods"]) for row in again["clusters"]], first["added"] == again["added"]), (["lab"], [("Lab", "ok", 1, 1)], True))
            page = d_aquila.get_kubernetes(id="", which="auto", find="", username="")
            self.assertEqual((page["which"], len(page["shown"]["pods"])), ("", 1))
            self.assertEqual(d_aquila.look_at_kubernetes().bad, [])
            self.assertLessEqual(set(kube.KINDS), set(d_aquila.alert_events()))
            self.assertNotIn("key-1", json.dumps([first, again, page, d_aquila.get_kubernetes_settings(username="")]))
            self.assertEqual(d_aquila.remove_kubernetes(d_aquila.ListedRequest(id=first["added"]), username=""), {"clusters": []})
            self.assertEqual(d_aquila.get_kubernetes(id="", which="auto", find="", username="")["shown"], None)
            self.assertFalse(set(kube.KINDS) & set(d_aquila.alert_events()))  # Nobody is asked about what is not there.
        self.assertEqual(rights, ["admin.manage", "admin.manage", "ops.view", "admin.manage", "admin.manage", "ops.view"])


if __name__ == "__main__":
    unittest.main()
