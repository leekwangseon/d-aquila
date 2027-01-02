"""Kubernetes clusters, only to look at: how the nodes are, which pods do not run, and who uses the GPUs.

scripts/kubernetes-reader.sh makes an account in the cluster that can list nodes and pods and nothing else, and prints a connection code.
Somebody puts that into the settings. From then on D-aquila asks the API of the cluster once a minute. It never changes anything there.

A pod can hold secrets in its settings. Of every answer only what stands in node_of() and pod_of() is kept, and never on the disk.
"""

from __future__ import annotations

import base64
import binascii
import http.client
import json
import logging
import re
import socket
import ssl
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

from backend.alerts import Findings, Problem
from backend.hardware import natural


log = logging.getLogger("uvicorn.error")
Row = dict[str, Any]

EVERY, LIMIT = 60, 45.0  # Seconds, and how long all the answers of one cluster may take.
FRESH = 180  # After that the last answer says nothing about now.
PAGE, MOST_PODS, MOST_BYTES = 500, 50_000, 64 * 1024 * 1024
MOST = 20  # Clusters.
SHOWN = 300  # Pods in one answer for the page.
DOWN, NODE, POD = "kube.down", "kube.node", "kube.pod"
KINDS = {DOWN, NODE, POD}


# ---------------------------------------------------------------------------
# The connection code
# ---------------------------------------------------------------------------

MARK = "KUBE1."


def read_code(text: str) -> Row:
    """{"name", "address", "ca", "token"}. Line breaks that a terminal or a messenger put into it do no harm."""
    found = re.search(re.escape(MARK) + r"([A-Za-z0-9+/=_-]+)", re.sub(r"\s", "", text))
    try:
        code = found.group(1).rstrip("=").replace("-", "+").replace("_", "/") if found else ""
        said = json.loads(base64.b64decode(code + "=" * (-len(code) % 4), validate=True))
        row = {"name": " ".join(str(said["name"]).split())[:40], "address": str(said["address"]).strip().rstrip("/"), "ca": base64.b64decode(said["ca"], validate=True).decode("ascii"), "token": str(said["token"]).strip()}
        place = urlsplit(row["address"])
        if place.scheme != "https" or not place.hostname or place.username or place.query or not (place.port or 443) or not re.fullmatch(r"[\x21-\x7e]+", row["token"]):
            raise ValueError
        context(row["ca"])
    except (ValueError, KeyError, TypeError, binascii.Error, ssl.SSLError):
        raise ValueError("연결 코드를 알아볼 수 없습니다. 명령이 마지막에 보여 준 코드를 처음부터 끝까지 복사하세요.") from None
    return row


def context(ca: str) -> ssl.SSLContext:
    """Trusts this cluster and nobody else."""
    made = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    made.load_verify_locations(cadata=ca)
    return made


# ---------------------------------------------------------------------------
# One question
# ---------------------------------------------------------------------------


class Away(Exception):
    """why: what explain() knows."""


def explain(why: str) -> str:
    return {
        "silent": "쿠버네티스 API 서버가 응답하지 않습니다. 그 서버가 켜져 있는지, D-aquila 서버에서 그 주소로 갈 수 있는지 확인하세요.",
        "name": "쿠버네티스 API 서버의 이름을 찾지 못합니다. D-aquila 서버의 DNS 설정을 확인하세요.",
        "certificate": "쿠버네티스 API 서버의 인증서가 연결 코드와 맞지 않습니다. 인증서를 바꿨거나 인증서에 없는 주소로 연결했습니다. 명령을 다시 실행해 새 연결 코드를 붙여 넣으세요.",
        "account": "쿠버네티스가 D-aquila의 읽기 계정을 거절합니다. 명령을 다시 실행해 새 연결 코드를 붙여 넣으세요.",
        "rights": "D-aquila의 읽기 계정이 노드와 파드를 볼 수 없습니다. 명령을 다시 실행하면 권한도 다시 만듭니다.",
        "strange": "쿠버네티스 API 서버가 알아볼 수 없는 답을 보냈습니다. 그 서버의 상태를 확인하세요.",
    }.get(why, "")


def connect(row: Row, limit: float) -> http.client.HTTPConnection:
    place = urlsplit(row["address"])
    return http.client.HTTPSConnection(place.hostname or "", place.port or 443, timeout=limit, context=context(row["ca"]))


class Ask:
    """All the questions of one look share a connection and the time."""

    def __init__(self, row: Row, line: Callable[[Row, float], http.client.HTTPConnection] = connect, limit: float = LIMIT) -> None:
        self.row, self.end, self.line = row, time.monotonic() + limit, line(row, min(10.0, limit))
        self.bell = threading.Timer(limit, self.hang_up)  # Also ends an answer that comes one letter at a time.
        self.bell.daemon = True
        self.bell.start()

    def hang_up(self) -> None:
        plug = self.line.sock
        if plug:
            try:
                plug.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self) -> None:
        self.bell.cancel()
        self.line.close()

    def one(self, path: str) -> Row:
        if time.monotonic() > self.end:
            raise Away("silent")
        try:
            self.line.request("GET", urlsplit(self.row["address"]).path + path, headers={"Authorization": f"Bearer {self.row['token']}", "Accept": "application/json", "User-Agent": "d-aquila"})
            answer = self.line.getresponse()
            body = answer.read(MOST_BYTES + 1)
        except ssl.SSLCertVerificationError as exc:
            raise Away("certificate") from exc
        except socket.gaierror as exc:
            raise Away("name") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise Away("silent") from exc
        if answer.status != 200:
            raise Away({401: "account", 403: "rights", 410: "again"}.get(answer.status, "silent" if answer.status >= 500 else "strange"))
        try:
            said = json.loads(body) if len(body) <= MOST_BYTES else None
        except ValueError:
            said = None
        if not isinstance(said, dict) or not isinstance(said.get("items"), list):
            raise Away("strange")
        return said

    def all_of(self, path: str, most: int, keep: Callable[[Row], Row | None]) -> tuple[list[Row], bool]:
        """Page by page, so that a large cluster does not have to send everything at once. Whether there were more than that comes with it."""
        for last_try in (False, True):
            found, more = [], ""
            try:
                while True:
                    said = self.one(f"{path}{'&' if '?' in path else '?'}limit={PAGE}{f'&continue={quote(more)}' if more else ''}")
                    found += [row for item in said["items"] if isinstance(item, dict) and (row := keep(item))]
                    more = str((said.get("metadata") or {}).get("continue") or "")
                    if not more or len(found) >= most:
                        return found[:most], bool(more)
            except Away as exc:
                if str(exc) != "again" or last_try:  # The list changed too much between two pages. Once more from the start.
                    raise Away("silent" if str(exc) == "again" else str(exc)) from exc
        raise AssertionError


def look(row: Row, line: Callable[[Row, float], http.client.HTTPConnection] = connect, limit: float = LIMIT) -> Row:
    """{"why": "", "nodes", "pods", "more"} or {"why"}."""
    ask = None
    try:
        ask = Ask(row, line, limit)
        nodes, _ = ask.all_of("/api/v1/nodes", MOST_PODS, node_of)
        pods, more = ask.all_of("/api/v1/pods?fieldSelector=" + quote("status.phase!=Succeeded"), MOST_PODS, pod_of)
        return {"why": "", "nodes": nodes, "pods": pods, "more": more}
    except Away as exc:
        return {"why": str(exc)}
    finally:
        if ask:
            ask.close()


# ---------------------------------------------------------------------------
# What is kept of an answer
# ---------------------------------------------------------------------------

PARTS = {"n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18, "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "Pi": 2**50, "Ei": 2**60}


def quantity(text: Any) -> float:
    """"1500m" -> 1.5, "16Gi" -> 17179869184"""
    found = re.fullmatch(r"([0-9.]+(?:[eE][+-]?[0-9]+)?)([a-zA-Z]{0,2})", str(text or "").strip())
    try:
        return float(found.group(1)) * (PARTS[found.group(2)] if found.group(2) else 1) if found else 0.0
    except (ValueError, KeyError):
        return 0.0


def is_gpu(name: str) -> bool:
    """Whether one of these is a device that computes. Each maker has names of its own, and next to them some for the memory or a share of one."""
    domain, _, thing = name.lower().partition("/")
    if re.search(r"mem|core|monitor|tile", thing):
        return False
    return thing in {"gpu", "gpu.shared", "gaudi", "tpu", "npu", "neuron"} or thing.startswith("mig-") or domain.startswith("gpu.")


def gpus_in(amounts: Any) -> dict[str, int]:
    return {name: int(quantity(value)) for name, value in (amounts or {}).items() if is_gpu(name) and quantity(value) >= 1} if isinstance(amounts, dict) else {}


def moment(text: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp() if text else None
    except ValueError:
        return None


PRESSURES = {"MemoryPressure": "memory", "DiskPressure": "disk", "PIDPressure": "processes"}


def node_of(item: Row) -> Row | None:
    about, status, spec = (item.get(key) or {} for key in ("metadata", "status", "spec"))
    if not about.get("name"):
        return None
    conditions = {one.get("type"): one for one in status.get("conditions") or []}
    ready, room, labels = conditions.get("Ready") or {}, status.get("allocatable") or {}, about.get("labels") or {}
    return {
        "name": about["name"], "ready": ready.get("status") == "True", "silent": ready.get("status") not in {"True", "False"}, "since": moment(ready.get("lastTransitionTime")), "said": one_line(ready.get("message")),
        "short": {name: moment(conditions[kind].get("lastTransitionTime")) for kind, name in PRESSURES.items() if (conditions.get(kind) or {}).get("status") == "True"},
        "closed": bool(spec.get("unschedulable")), "roles": sorted(key.partition("/")[2] for key in labels if key.startswith("node-role.kubernetes.io/") and key.partition("/")[2]),
        "version": str((status.get("nodeInfo") or {}).get("kubeletVersion") or ""), "cpu": quantity(room.get("cpu")), "memory": quantity(room.get("memory")), "gpus": gpus_in(room),
        "cards": sum(gpus_in(status.get("capacity")).values()),
    }


def one_line(text: Any, most: int = 300) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= most else f"{line[:most - 1]}…"


CRASHES = {"CrashLoopBackOff"}
IMAGES = {"ImagePullBackOff", "ErrImagePull", "InvalidImageName", "ErrImageNeverPull", "RegistryUnavailable", "ImageInspectError"}
STARTS = {"CreateContainerConfigError", "CreateContainerError", "RunContainerError", "StartError", "PreCreateHookError", "PostStartHookError"}


def owner_of(about: Row) -> tuple[str, str]:
    """A pod of a deployment belongs to a set of pods with a longer name, and that one to the deployment."""
    owner = next((one for one in about.get("ownerReferences") or [] if one.get("controller")), None) or {}
    kind, name = str(owner.get("kind") or ""), str(owner.get("name") or "")
    mark = str((about.get("labels") or {}).get("pod-template-hash") or "")
    if kind == "ReplicaSet" and mark and name.endswith(f"-{mark}"):
        return "Deployment", name[: -len(mark) - 1]
    if kind == "Node":
        return kind, str(about.get("name") or "")  # One that the node starts by itself, such as the parts of Kubernetes.
    return kind, name


def wanted_gpus(spec: Row) -> dict[str, int]:
    """Those of all its containers together. What runs before them gives its own back."""
    together: Counter[str] = Counter()
    for one in spec.get("containers") or []:
        wants = one.get("resources") or {}
        together.update(gpus_in({**(wants.get("limits") or {}), **(wants.get("requests") or {})}))
    for one in spec.get("initContainers") or []:
        for name, count in gpus_in((one.get("resources") or {}).get("limits")).items():
            together[name] = max(together[name], count)
    return dict(together)


def pod_of(item: Row) -> Row | None:
    """state: "ok", "ending", "waits" (for a place), "starts", "crash", "image", "start" (cannot be started) or "failed"."""
    about, status, spec = (item.get(key) or {} for key in ("metadata", "status", "spec"))
    if not about.get("name") or status.get("phase") == "Succeeded":
        return None
    boxes = [*(status.get("initContainerStatuses") or []), *(status.get("containerStatuses") or [])]
    kind, owner = owner_of(about)
    last = max((one.get("lastState", {}).get("terminated") or {} for one in boxes), key=lambda end: moment(end.get("finishedAt")) or 0, default={})
    stops = [one["state"]["waiting"] for one in boxes if (one.get("state") or {}).get("waiting")]
    place = next((one for one in status.get("conditions") or [] if one.get("type") == "PodScheduled"), {})
    state, said, since = "ok", "", moment(status.get("startTime") or about.get("creationTimestamp"))
    wrong = next(((name, one) for name, reasons in (("crash", CRASHES), ("image", IMAGES), ("start", STARTS)) for one in stops if one.get("reason") in reasons), None)
    if about.get("deletionTimestamp"):
        state = "ending"
    elif status.get("phase") == "Failed":
        state, said = "failed", one_line(status.get("message")) or one_line(status.get("reason"))
    elif wrong:
        state, said = wrong[0], one_line(wrong[1].get("message"))
    elif status.get("phase") == "Pending":
        waits = place.get("status") == "False"
        state, said, since = "waits" if waits else "starts", one_line(place.get("message")) if waits else "", moment(about.get("creationTimestamp"))
    return {
        "space": about.get("namespace") or "", "name": about["name"], "kind": kind, "owner": owner, "node": spec.get("nodeName") or "", "state": state, "said": said, "since": since,
        "ready": sum(bool(one.get("ready")) for one in status.get("containerStatuses") or []), "boxes": len(spec.get("containers") or []),
        "restarts": sum(int(one.get("restartCount") or 0) for one in boxes), "ended": moment(last.get("finishedAt")), "memory": last.get("reason") == "OOMKilled", "code": last.get("exitCode"), "gpus": wanted_gpus(spec),
    }


# ---------------------------------------------------------------------------
# All of them, once a minute
# ---------------------------------------------------------------------------


class Clusters:
    """What is known of every cluster on the list: {"id", "name", "address", "ca", "token", "added"}."""

    def __init__(self, asked: Callable[[], list[Row]], look: Callable[[Row], Row] = look) -> None:
        self.asked, self.look = asked, look
        self.known: dict[str, Row] = {}

    def ask(self, row: Row) -> None:
        about = (row["address"], row["token"])
        try:
            answer = self.look(row)
        except Exception:  # noqa: BLE001 - one strange cluster must not end the look at all the others.
            log.exception("Could not look at a Kubernetes cluster")
            answer = {"why": "strange"}
        before = self.known.get(row["id"]) or {}
        before = before if before.get("about") == about else {}
        now = {"about": about, "why": answer["why"], "tick": time.monotonic()}
        if answer["why"]:
            # What it said last is still shown, with its time.
            self.known[row["id"]] = {**before, **now, "since": before["since"] if before.get("why") else time.time()}
        else:
            self.known[row["id"]] = {**answer, **now, "read": time.time(), "since": None}

    def round(self) -> None:
        rows = self.asked()
        self.known = {row["id"]: self.known[row["id"]] for row in rows if row["id"] in self.known}
        if rows:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="kubernetes") as pool:
                list(pool.map(self.ask, rows))

    def work(self) -> None:
        while True:
            begin = time.monotonic()
            try:
                self.round()
            except Exception:  # noqa: BLE001 - the next look may work.
                log.exception("Could not look at Kubernetes")
            time.sleep(max(5.0, EVERY - (time.monotonic() - begin)))

    def start(self) -> None:
        threading.Thread(target=self.work, name="kubernetes", daemon=True).start()

    def rows(self) -> list[Row]:
        """state: "ok", "bad", or "new" when nobody has looked, or not for long. No secrets in it."""
        found = []
        for row in self.asked():
            known = self.known.get(row["id"]) or {}
            if known.get("about") != (row["address"], row["token"]):
                known = {}
            fresh = bool(known) and time.monotonic() - known["tick"] < FRESH
            why = known["why"] if fresh else ""
            found.append({
                "id": row["id"], "name": row["name"], "address": row["address"], "state": "new" if not fresh else "bad" if why else "ok", "said": explain(why), "since": known.get("since") if why else None,
                "read": known.get("read"), "nodes": known.get("nodes") or [], "pods": known.get("pods") or [], "more": bool(known.get("more")),
            })
        return found


# ---------------------------------------------------------------------------
# What is a trouble
# ---------------------------------------------------------------------------

SHORT = {
    "memory": "쿠버네티스가 이 노드의 파드를 내보낼 수 있습니다. 메모리를 많이 쓰는 파드를 확인하세요.",
    "disk": "쿠버네티스가 이 노드의 파드를 내보내고 새 파드를 받지 않습니다. 쓰지 않는 이미지와 로그를 지우세요.",
    "processes": "새 파드를 시작하지 못할 수 있습니다. 프로세스를 많이 만드는 파드를 확인하세요.",
}
AGAIN_AND_AGAIN, LATELY = 3, 600  # So many restarts, and the last of them so many seconds ago. Kubernetes waits for at most five minutes before the next.
NO_PLACE = 1800  # Seconds without a server that has room.


def is_wrong(pod: Row, now: float) -> str:
    """"" or what is wrong with this pod, one of crash, image, start, place."""
    if pod["state"] in {"crash", "image", "start"}:
        return pod["state"]
    if pod["state"] == "waits":
        return "place" if now - (pod["since"] or now) >= NO_PLACE else ""
    return "crash" if pod["state"] == "ok" and pod["restarts"] >= AGAIN_AND_AGAIN and pod["ended"] and now - pod["ended"] < LATELY else ""


def is_looked_after(pod: Row) -> bool:
    """A job that fails or waits for a free GPU is the matter of the one who sent it. What should always run is the matter of whoever looks after the cluster."""
    return pod["kind"] not in {"", "Job"}


def called(pod: Row) -> str:
    return f"{pod['space']}/{pod['owner'] or pod['name']}"


def why_wrong(wrong: str, pods: list[Row]) -> str:
    said = next((pod["said"] for pod in pods if pod["said"]), "")
    if wrong == "crash":
        most = max(pod["restarts"] for pod in pods)
        if any(pod["memory"] for pod in pods):
            return f"메모리 한도를 넘어 멈춥니다. 지금까지 {most}번 다시 시작했습니다. 한도를 늘리거나 프로그램이 쓰는 메모리를 확인하세요."
        return f"지금까지 {most}번 다시 시작했습니다. 파드의 로그에서 이유를 확인하세요."
    hint = {
        "image": "이미지의 이름과 저장소의 로그인을 확인하세요.", "start": "파드의 설정에서 없는 비밀값이나 폴더를 가리키는지 확인하세요.",
        "place": "들어갈 노드가 없습니다. 노드의 남은 자원과 파드가 요구하는 조건을 확인하세요.",
    }[wrong]
    return f"{hint} ({said})" if said else hint


def judge(rows: list[Row], known: Iterable[str], now: float, server_of: Callable[[str], str], off: Collection[str]) -> Findings:
    """known: the keys of the problems that are written down. off: servers of which people hear anyway that they are off."""
    found, there, unseen = Findings(), set(), set()
    for row in rows:
        mine = f"{DOWN}:{row['id']}"
        there.add(mine)
        if row["state"] != "ok":
            unseen.add(row["id"])  # Of its nodes and pods nobody knows anything now.
            if row["state"] == "bad":
                found.bad.append(Problem(DOWN, row["id"], f"{row['name']} 쿠버네티스를 볼 수 없음", row["said"], row["since"]))
            continue
        found.good.add(mine)
        away = judge_nodes(row, found, there, server_of, off)
        judge_pods(row, found, there, now, away)
        if row["more"]:
            unseen.add(row["id"])
    for key in known:
        if key not in there and key.partition(":")[2].partition("/")[0] not in unseen:
            found.gone.add(key)
    return found


def judge_nodes(row: Row, found: Findings, there: set[str], server_of: Callable[[str], str], off: Collection[str]) -> set[str]:
    away = set()
    for node in row["nodes"]:
        place, server = f"{row['id']}/{node['name']}", server_of(node["name"])
        there.add(f"{NODE}:{place}")
        if node["ready"]:
            found.good.add(f"{NODE}:{place}")
        else:
            away.add(node["name"])
            if not server or server not in off:
                hint = "노드에서 소식이 없습니다. 서버의 전원과 네트워크, kubelet 서비스를 확인하세요." if node["silent"] else "그 서버에서 kubelet과 컨테이너 서비스를 확인하세요."
                found.bad.append(Problem(NODE, place, f"{node['name']} 쿠버네티스 노드가 준비되지 않음", f"{hint} ({node['said']})" if node["said"] else hint, node["since"], server=server))
        for name, detail in SHORT.items():
            key = f"{place}:{name} weak"
            there.add(f"{NODE}:{key}")
            if name in node["short"] and node["ready"]:
                title = f"{node['name']} 쿠버네티스 노드에 메모리가 모자람" if name == "memory" else f"{node['name']} 쿠버네티스 노드에 디스크 공간이 모자람" if name == "disk" else f"{node['name']} 쿠버네티스 노드에 프로세스가 너무 많음"
                found.bad.append(Problem(NODE, key, title, detail, node["short"][name], server=server))
            elif node["ready"]:
                found.good.add(f"{NODE}:{key}")
    return away


def judge_pods(row: Row, found: Findings, there: set[str], now: float, away: Collection[str]) -> None:
    """One trouble for all the pods of a deployment, and not one for each."""
    together: dict[tuple[str, str, str], list[Row]] = {}
    for pod in row["pods"]:
        if is_looked_after(pod):
            together.setdefault((pod["space"], pod["kind"], pod["owner"]), []).append(pod)
    for (space, kind, owner), pods in together.items():
        place = f"{row['id']}/{space}/{kind}/{owner}"
        there.add(f"{POD}:{place}")
        seen = [pod for pod in pods if pod["node"] not in away]
        wrong: dict[str, list[Row]] = {}
        for pod in seen:
            if why := is_wrong(pod, now):
                wrong.setdefault(why, []).append(pod)
        if wrong:
            why = max(wrong, key=lambda one: len(wrong[one]))
            name = called(pods[0])
            title = f"{name} 파드가 계속 다시 시작함" if why == "crash" else f"{name} 파드가 이미지를 받지 못함" if why == "image" else f"{name} 파드가 시작하지 못함" if why == "start" else f"{name} 파드가 들어갈 노드가 없음"
            found.bad.append(Problem(POD, place, title, why_wrong(why, wrong[why])))
        elif len(seen) == len(pods):
            found.good.add(f"{POD}:{place}")


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------


def count_gpus(pods: Iterable[Row]) -> int:
    return sum(sum(pod["gpus"].values()) for pod in pods)


def holds_gpus(pod: Row) -> bool:
    """One that waits for a place has none yet, and one that failed gave them back."""
    return bool(pod["gpus"]) and bool(pod["node"]) and pod["state"] != "failed"


def for_the_page(row: Row, now: float, server_of: Callable[[str], str], which: str = "", find: str = "") -> Row:
    """which: "wrong", "gpu", or "" for all the pods. find: a part of the name, the namespace or the node."""
    on: dict[str, list[Row]] = {}
    for pod in row["pods"]:
        on.setdefault(pod["node"], []).append(pod)
    nodes = [{
        **{key: node[key] for key in ("name", "ready", "since", "said", "closed", "roles", "version", "cpu", "memory")}, "short": list(node["short"]), "server": server_of(node["name"]),
        "gpus": sum(node["gpus"].values()), "used": count_gpus(filter(holds_gpus, on.get(node["name"], ()))), "pods": len(on.get(node["name"], ())),
    } for node in sorted(row["nodes"], key=lambda node: (node["ready"] and not node["short"], natural(node["name"])))]
    marked = [(pod, is_wrong(pod, now) or ("failed" if pod["state"] == "failed" else "")) for pod in row["pods"]]
    words = find.lower().split()
    picked = [
        (pod, wrong) for pod, wrong in marked
        if (not which or (wrong if which == "wrong" else pod["gpus"])) and all(word in f"{pod['space']}/{pod['name']} {pod['owner']} {pod['node']}".lower() for word in words)
    ]
    picked.sort(key=lambda one: (not one[1], -sum(one[0]["gpus"].values()), one[0]["space"], natural(one[0]["name"])))
    return {
        **{key: row[key] for key in ("id", "name", "state", "said", "since", "read", "more")}, "nodes": nodes,
        "pods": [{**{key: value for key, value in pod.items() if key != "ended"}, "wrong": wrong} for pod, wrong in picked[:SHOWN]], "picked": len(picked),
        "counts": {
            "nodes": len(nodes), "ready": sum(node["ready"] for node in nodes), "pods": len(row["pods"]), "running": sum(pod["state"] == "ok" for pod in row["pods"]),
            "wrong": sum(bool(wrong) for _pod, wrong in marked), "waits": sum(pod["state"] == "waits" for pod in row["pods"]),
            "gpus": sum(node["gpus"] for node in nodes), "used": count_gpus(filter(holds_gpus, row["pods"])), "wanted": count_gpus(pod for pod in row["pods"] if pod["state"] == "waits"),
        },
    }
