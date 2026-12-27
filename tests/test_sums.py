"""One number for one thing. A made-up cluster is shown to D-aquila, and every place that shows or sends a number has to say the same one."""

from __future__ import annotations

import re
import socket
import tempfile
import time
import unittest
from dataclasses import dataclass, replace
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from backend import d_aquila, gpu_makers, ledger, live, metrics_history, naming, report, slurm_jobs, sums


GB = 1024**3
OWN = "head01"
SEOUL = timezone(timedelta(hours=9))


@dataclass
class Machine:
    """One server as it really is."""

    name: str  # What it calls itself.
    cores: int
    busy: float | None  # None: it was switched on a moment ago, and nobody can say it yet.
    gb: int
    used: float
    cards: tuple[tuple[float, float, float], ...] = ()  # Usage, heat and watts of each.
    watts: float | None = None
    on: bool = True
    node: str = ""  # What Slurm calls it.
    state: str = "IDLE"
    address: str = ""  # What its exporters are asked with.
    jobs: tuple[str, ...] = ("node",)
    seconds: int = 86400  # since it was switched on
    gres: str = ""  # What Slurm says of its cards, where that is not simply their number.

    @property
    def short(self) -> str:
        return self.name.split(".")[0]

    @property
    def shown(self) -> str:
        return self.node or self.short

    def places(self) -> list[tuple[str, str]]:
        """Job and address of every exporter that measures this server. Two jobs of somebody else can use two addresses for one server."""
        host = self.address or self.short
        return [(job, f"{host if number == 0 else f'10.0.0.{len(self.short) + self.cores}'}:9100") for number, job in enumerate(self.jobs)]


def windows_away(question: str) -> str:
    return re.sub(r"\[[^\]]*\]", "[]", question)


class Prometheus:
    """Answers the questions about how busy and how large the servers are. A question that nobody here knows is a mistake: that place would count in its own way."""

    def __init__(self, machines: list[Machine]) -> None:
        self.machines = machines
        self.unknown: list[str] = []
        self.known = {windows_away(question): key for key, question in sums.questions().items()}
        self.known[windows_away(d_aquila.NODE_QUERIES["memory"][1])] = "memory"
        self.known[windows_away(d_aquila.PAST_QUERIES["memory"])] = self.known[windows_away(d_aquila.PAST_QUERIES["memory_max"])] = "memory"
        self.known[windows_away(d_aquila.NETWORK_NOW)] = "network"

    def of_node(self, key: str) -> list[tuple[dict[str, str], float]]:
        rows = []
        for machine in self.machines:
            if not machine.on:
                continue
            for job, instance in machine.places():
                value = {
                    "cpu": machine.busy, "cores": machine.cores, "memory_total": machine.gb * GB, "memory_free": machine.gb * GB * (1 - machine.used / 100), "memory": machine.used,
                    "uptime": machine.seconds, "started": time.time() - machine.seconds, "rx": 1000.0 * machine.cores, "tx": 24.0 * machine.cores, "network": 1024.0 * machine.cores, "link": 1e9,
                }[key]
                if value is not None:
                    rows.append(({"instance": instance, "job": job}, value))
        return rows

    def of_cards(self, question: str) -> list[tuple[dict[str, str], float]]:
        """Every question about cards is "how by (labels) (metric)", perhaps twice."""
        place = next((place for place, name in enumerate(("GPU_UTIL", "GPU_TEMP", "POWER_USAGE")) if name in question), None)
        if place is None:
            return []
        rows = [
            ({"instance": instance.replace(":9100", ":9400"), "job": f"gpu-{job}", "Hostname": machine.name, "gpu": str(number), "modelName": "A100"}, card[place])
            for machine in self.machines if machine.on for job, instance in machine.places() for number, card in enumerate(machine.cards)
        ]
        for how, labels in reversed(re.findall(r"\b(sum|max|avg|count)(?: by \(([^)]*)\))? \(", question)):
            groups: dict[tuple[tuple[str, str], ...], list[float]] = {}
            for metric, value in rows:
                groups.setdefault(tuple((label, metric[label]) for label in labels.split(", ") if label in metric), []).append(value)
            rows = [(dict(group), {"sum": sum, "max": max, "count": len, "avg": lambda values: sum(values) / len(values)}[how](values)) for group, values in groups.items()]
        return rows

    def rows(self, question: str) -> list[tuple[dict[str, str], float]]:
        inside = re.fullmatch(r"(?:avg|max)_over_time\(\((.*)\)\[[^\]]*\]\)", question)
        plain = windows_away(inside[1] if inside else question)
        if plain in self.known:
            return self.of_node(self.known[plain])
        if "node_uname_info" in question:
            return [({"instance": instance, "job": job, "nodename": machine.name}, 1.0) for machine in self.machines if machine.on or "[" in question for job, instance in machine.places()]
        if "node_boot_time_seconds" in question:
            return self.of_node("uptime" if "node_time" in question else "started")
        if re.search(r"\bup\b", question):
            return [({"instance": instance}, float(machine.on)) for machine in self.machines for _, instance in machine.places()]
        if "ipmi_dcmi_power_consumption_watts" in question:
            # The board management answers under a name of its own, and only once.
            return [({"instance": f"{machine.short}-bmc:9290"}, machine.watts) for machine in self.machines if machine.watts and machine.on]
        if question == gpu_makers.FIND:
            return [({"__name__": "DCGM_FI_DEV_GPU_UTIL"}, 1.0)] if any(machine.cards for machine in self.machines) else []
        if "DCGM" in question:
            return self.of_cards(question)
        if re.search("node_cpu|node_memory|receive_bytes", question):
            self.unknown.append(question)
        return []

    def __call__(self, path: str, params: dict[str, str] | None = None):
        if path == "/api/v1/targets":
            return {"activeTargets": [
                {"labels": {"job": job, "instance": instance}, "health": "up" if machine.on else "down", "scrapeUrl": f"http://{instance}/metrics", "lastScrape": "2026-12-24T10:00:00Z"}
                for machine in self.machines for job, instance in machine.places()
            ]}
        rows = self.rows(params["query"])
        if path.endswith("query_range"):
            moments = range(int(float(params["start"])), int(float(params["end"])) + 1, int(float(params["step"])))
            return {"result": [{"metric": metric, "values": [[moment, str(value)] for moment in moments]} for metric, value in rows]}
        return {"result": [{"metric": metric, "value": [time.time(), str(value)]} for metric, value in rows]}


def counters(machine: Machine, seconds: float) -> str:
    """What the node_exporter of a server says after so many seconds, for the live view. The half of its rest waits for a disk."""
    busy = machine.busy or 0.0
    lines = [
        f'node_cpu_seconds_total{{cpu="{core}",mode="{mode}"}} {share / 100 * (seconds + 1000)}'
        for core in range(machine.cores) for mode, share in (("idle", (100 - busy) / 2), ("iowait", (100 - busy) / 2), ("user", busy))
    ]
    return "\n".join([*lines, f"node_memory_MemTotal_bytes {machine.gb * GB}", f"node_memory_MemAvailable_bytes {machine.gb * GB * (1 - machine.used / 100)}", ""])


class Cluster(unittest.TestCase):
    """setUp makes D-aquila believe that it runs on a server called head01, and that nothing was ever written down."""

    waiting = 0

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.book = ledger.Ledger(self.folder / "ledger.sqlite3", SEOUL)
        self.addCleanup(self.book.close)
        history = metrics_history.History(self.folder / "metrics.sqlite3")
        self.addCleanup(history.close)
        self.machines: list[Machine] = []
        self.slurm = False
        looked = {"at": time.monotonic(), "nodes": [], "heat": {}, "reached": {}, "servers": {}, "quiet": set(), "own_places": {}}
        problems = d_aquila.alerts.ProblemBook(self.folder / "alerts.json")
        for target, name, value in (
            (d_aquila, "LEDGER", self.book), (d_aquila, "HISTORY", history), (d_aquila, "LOOKED", looked), (d_aquila, "CARDS", gpu_makers.Cards()), (d_aquila, "CARDS_SEEN", {}),
            (d_aquila, "NAMING", naming.Naming(lambda: {f"{OWN}.alpha.example.org"})), (d_aquila.WATCHER, "problems", problems), (d_aquila, "STARTED", -1000.0),
            (d_aquila, "HARDWARE_FACTS", {"at": 0.0, "servers": {}, "names": set(), "switches": {}}), (d_aquila, "run_command", self.command), (d_aquila, "SERVER_ZONE", SEOUL),
            (d_aquila, "storage_view", lambda: {"servers": [], "filesystems": []}), (d_aquila, "disks_view", lambda: []), (d_aquila, "read_own_gpus", lambda: {"gpus": [], "summary": {"count": 0}}),
            (d_aquila, "hosts_of_today", lambda: {}), (d_aquila.READINGS, "watts", lambda: {}), (d_aquila, "BOARDS", mock.Mock(take=lambda _wait: d_aquila.NO_BOARDS)),
            (socket, "gethostname", lambda: OWN), (d_aquila.reach, "ask", lambda places: {host: False for host in places}), (d_aquila.psutil, "boot_time", lambda: time.time() - 86400),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def command(self, args, *_more, **_words):
        if not self.slurm:
            raise HTTPException(status_code=503, detail="no Slurm")
        if args[:3] == ["scontrol", "show", "node"]:
            return "\n".join(
                f"NodeName={machine.node} CPUAlloc=0 CPUTot={machine.cores} CPULoad=0.10 Gres={machine.gres or (f'gpu:a100:{len(machine.cards)}' if machine.cards else '(null)')} NodeAddr={machine.address or machine.short} NodeHostName={machine.short} Version=23.11.4 "
                f"RealMemory={machine.gb * 1024} AllocMem=0 State={machine.state} Partitions=all BootTime=2026-12-20T09:00:00 CfgTRES=cpu={machine.cores} AllocTRES="
                for machine in self.machines if machine.node
            )
        if args[0] == "squeue":
            return "RUNNING\n" * 2 + "PENDING\n" * self.waiting
        raise HTTPException(status_code=503, detail="not here")

    def show(self, *machines: Machine, looks: int = 2) -> None:
        self.machines, self.slurm = list(machines), any(machine.node for machine in machines)
        self.prometheus = Prometheus(self.machines)
        patch = mock.patch.object(d_aquila, "prometheus", self.prometheus)
        patch.start()
        self.addCleanup(patch.stop)
        for _ in range(looks):  # What was between two looks is written into the ledger.
            self.look()

    def look(self) -> None:
        """What happens every minute and every 15 seconds by itself."""
        self.now = getattr(self, "now", time.time() - 600) + 60
        d_aquila.CARDS.look(d_aquila.prom_vector(gpu_makers.FIND))
        d_aquila.WATCHER.problems.update(d_aquila.look_at_cluster(), self.now)
        self.book.add(d_aquila.ledger_servers(), self.now)
        d_aquila.HISTORY.add({key: value for key, value in d_aquila.collect_metrics().items() if value == value}, now=time.time())

    # --- the places ---

    def live_servers(self) -> dict[str, dict[str, float]]:
        """The exporters that the live view asks, each asked twice."""
        by_url, found = {f"http://{instance}/metrics": machine for machine in self.machines for _, instance in machine.places()}, {}
        for name, url in d_aquila.node_exporters().items():
            exporter, machine = live.Exporter(url), by_url[url]
            if machine.busy is None:
                continue
            for seconds in (0, 5):
                with mock.patch.object(exporter, "_read", lambda _ports, seconds=seconds: live.understand(counters(machine, seconds))), mock.patch.object(live.time, "monotonic", return_value=1000.0 + seconds):
                    exporter.look()
            found[name] = exporter.now
        return found

    def excel(self, made, title: str, column: str) -> list[object]:
        """One column of a sheet, as Excel gets it."""
        sheet = next(sheet for sheet in report.sheets_of(made, "ko") if sheet.title == title)
        place = [name for name, _ in sheet.columns].index(column)
        return [row[place] for row in sheet.rows if row[place] is not None]

    def places(self) -> dict[str, dict[str, object]]:
        summary, graph = d_aquila.summary(), d_aquila.collect_metrics()
        screens, racks, book = d_aquila.every_server(), d_aquila.hardware_servers(), {row["name"]: row for row in d_aquila.ledger_servers()}
        lists = {row["name"]: row for row in [*screens["nodes"], *screens["others"]]}
        exporters, center = self.live_servers(), d_aquila.measured_summary()
        together, facts = live.of_the_cluster(exporters, d_aquila.that_count()), d_aquila.inspection_facts()
        today = ledger.day_of(self.now, SEOUL)
        self.book.flush()
        made = report.make(self.book, lambda _first, _last: [], lambda: d_aquila.report_facts(0, self.now), today, today, now=self.now + 60)
        lines = {metric: {name: next((cell for cell in reversed(cells) if cell is not None), None) for name, cells in d_aquila.node_history(metric, "15m")["nodes"].items()} for metric in ("cpu", "memory")}
        equipment, cards = made["equipment"], [card for row in racks for card in row["gpus"]]
        near = lambda value: None if value is None else round(value, 1)
        if any(machine.busy is None for machine in self.machines):
            together = {"cpu": summary["cluster_cpu_usage_percent"], "memory": summary["cluster_memory_usage_percent"]}  # The live view knows new servers a little later.
        self.of_servers = {
            place: {name: (near(cpu), near(memory)) for name, cpu, memory in rows} for place, rows in {
                "list": [(name, row.get("cpu_usage_percent"), row.get("memory_usage_percent")) for name, row in lists.items()],
                "racks": [(row["name"], row["cpu_usage_percent"], row["memory_usage_percent"]) for row in racks],
                "ledger": [(name, row["cpu"], row["memory"]) for name, row in book.items()],
                "graph": [(name, lines["cpu"].get(name), lines["memory"].get(name)) for name in lists],
                "live": [(name, value["cpu"], live.of_one(value).memory) for name, value in exporters.items()],
                "report": [(row["server"], row["cpu"], row["memory"]) for row in made["use"]["servers"]],
                "past": [(name, cells.get("cpu", [None] * 24)[12], cells["memory"][12]) for name, cells in d_aquila.past_of_prometheus(today - timedelta(days=1)).items() if "memory" in cells],
            }.items()
        }
        return {
            "cpu": {"overview": near(summary["cluster_cpu_usage_percent"]), "graph": near(graph.get("cpu")), "live": near(together.get("cpu")), "report": near(made["use"]["cpu"]), "Excel": next(iter(self.excel(made, "날짜별 사용률", "CPU (%)")), None), "center": near(center["cpu"]["percent"])},
            "memory": {"overview": near(summary["cluster_memory_usage_percent"]), "graph": near(graph.get("memory")), "live": near(together.get("memory")), "report": near(made["use"]["memory"]), "center": near(center["memory"]["percent"])},
            "gpu use": {"overview": near(summary["gpu_usage_percent"]), "graph": near(graph.get("gpu")), "report": near(made["use"]["gpu"]), "center": near(center["gpu"]["percent"])},
            "cores": {"overview": summary["cluster_core_total"], "list": sum(row["cpu_total"] for row in lists.values()), "racks": sum(row["cpu_total"] for row in racks), "ledger": sum(row["about"]["cores"] or 0 for row in book.values()), "report": equipment["sums"]["cores"], "Excel": sum(self.excel(made, "장비", "CPU 코어"))},
            "memory size": {"list": sum(row["mem_total_mb"] for row in lists.values()) // 1024, "racks": sum(row["mem_total_mb"] for row in racks) // 1024, "report": equipment["sums"]["memory_gb"], "Excel": sum(self.excel(made, "장비", "메모리 (GB)"))},
            "memory of the mean": {"overview": summary["cluster_memory_total_bytes"] // GB, "center": center["memory"]["total_bytes"] // GB},
            "gpus": {"overview": summary["cluster_gpu_total"], "list": sum(row["gpu_total"] for row in lists.values()), "racks": sum(row["gpu_total"] for row in racks), "ledger": sum(row["about"]["gpus"] for row in book.values()),
                     "report": equipment["sums"]["gpus"], "Excel": sum(self.excel(made, "장비", "GPU 수")), "inspection": sum(row["gpu_total"] for row in facts.servers), "center": center["gpu"]["all"] or 0},
            "gpus measured": {"overview": summary["gpu_total"], "racks": len(cards), "inspection": sum(row["gpus"] for row in facts.servers)},
            "watts of the cards": {"overview": summary["gpu_power_watts"], "graph": graph.get("gpu_power"), "racks": sum(card["watts"] for card in cards) or None},
            "watts": {"graph": graph.get("power"), "racks": sum(row["watts"] for row in racks if row["watts_from"] == "server") or None, "ledger": sum(row["watts"] or 0 for row in book.values()) or None, "center": center["watts"], "inspection": facts.watts},
            "network": {"overview": near((summary["network"]["rx_bytes_per_sec"] + summary["network"]["tx_bytes_per_sec"]) / 1024), "ledger": near(sum(row.get("network") or 0 for row in book.values()))},
            "servers": {"list": len(lists), "racks": len(racks), "ledger": len(book), "report": equipment["sums"]["servers"], "center": center["servers"]["all"], "inspection": len(facts.servers)},
            "servers on": {"list": sum(row["on"] is True for row in lists.values()), "racks": sum(row["on"] is True for row in racks), "ledger": sum(row["on"] is True for row in book.values()), "center": center["servers"]["up"], "inspection": sum(row["on"] is True for row in facts.servers)},
        } | ({
            "jobs that wait": {"graph": graph["jobs_pending"], "center": center["jobs"]["waiting"]}, "nodes": {"graph": sum(graph[f"nodes_{state}"] for state in ("idle", "busy", "warn", "down")), "center": center["nodes"]["all"], "list": len(screens["nodes"])},
        } if self.slurm else {})

    def right(self) -> dict[str, object]:
        """The numbers as they are, counted from the servers themselves."""
        nodes = [machine for machine in self.machines if machine.node] or self.machines
        on = [machine for machine in self.machines if machine.on]
        mean = lambda rows: round(sum(value * weight for value, weight in rows) / sum(weight for _, weight in rows), 1) if rows else None
        cards = [card for machine in on for card in machine.cards]
        return {
            "cpu": mean([(machine.busy, machine.cores) for machine in nodes if machine.on and machine.busy is not None]), "memory": mean([(machine.used, machine.gb) for machine in nodes if machine.on]),
            "gpu use": mean([(card[0], 1) for machine in nodes if machine.on for card in machine.cards]), "cores": sum(machine.cores for machine in self.machines), "memory size": sum(machine.gb for machine in self.machines),
            "memory of the mean": sum(machine.gb for machine in nodes), "gpus": sum(len(machine.cards) for machine in self.machines), "gpus measured": len(cards), "watts of the cards": sum(card[2] for card in cards) or None,
            "network": sum(machine.cores for machine in on), "watts": sum(machine.watts or 0 for machine in on) or None, "servers": len(self.machines), "servers on": len(on), "jobs that wait": self.waiting, "nodes": sum(bool(machine.node) for machine in self.machines),
        }

    def assertOneNumber(self) -> None:
        places, right = self.places(), self.right()
        wrong = {thing: (f"should be {right[thing]}", said) for thing, said in places.items() if set(said.values()) != {right[thing]}}
        self.assertEqual(wrong, {})
        of_servers = {machine.shown: (machine.busy if machine.on else None, float(machine.used) if machine.on else None) for machine in self.machines}
        for place, rows in self.of_servers.items():
            # The live view and the report leave out a server until it is known how busy it is.
            expected = {name: pair for name, pair in of_servers.items() if not (place in {"live", "report"} and pair[0] is None or place == "past" and pair == (None, None))}
            self.assertEqual(rows, expected, place)
        self.assertEqual(self.prometheus.unknown, [], "These places ask in their own way. See sums.py.")


HEAD = Machine(OWN, 8, 4.0, 32, 10.0, watts=200.0)
CARDS = ((90.0, 70.0, 300.0), (30.0, 60.0, 200.0))


class EveryPlaceTests(Cluster):
    waiting = 41

    def nodes(self, **more) -> list[Machine]:
        return [Machine("node01", 32, 71.0, 256, 50.0, watts=400.0, node="node01", **more), Machine("gpu01", 64, 20.0, 512, 30.0, CARDS, 900.0, node="gpu01", **more)]

    def test_with_slurm(self):
        self.show(HEAD, *self.nodes(), Machine("nfs01", 16, 2.0, 64, 80.0, watts=300.0))
        self.assertOneNumber()

    def test_without_slurm(self):
        self.show(HEAD, *(replace(machine, node="") for machine in self.nodes()), Machine("gpu02", 16, 50.0, 128, 20.0, CARDS[:1], 500.0))
        self.assertOneNumber()

    def test_names_with_a_domain(self):
        for slurm in (True, False):
            with self.subTest(slurm=slurm):
                self.setUp()
                self.show(replace(HEAD, name="head01.alpha.example.org"), *(replace(machine, name=f"{machine.name}.alpha.example.org", address=f"{machine.name}.alpha.example.org", node=machine.node if slurm else "") for machine in self.nodes()))
                self.assertOneNumber()

    def test_two_jobs_ask_the_same_server(self):
        for slurm in (True, False):
            with self.subTest(slurm=slurm):
                self.setUp()
                self.show(HEAD, *(replace(machine, jobs=("node", "of-somebody"), node=machine.node if slurm else "") for machine in self.nodes()))
                self.assertOneNumber()

    def test_slurm_has_other_names(self):
        self.show(HEAD, *(replace(machine, node=f"n{number}") for number, machine in enumerate(self.nodes(), 1)), Machine("nfs01", 16, 2.0, 64, 80.0))
        self.assertOneNumber()

    def test_a_server_that_was_switched_on_a_moment_ago(self):
        for slurm in (True, False):
            with self.subTest(slurm=slurm):
                self.setUp()
                self.show(HEAD, *(replace(machine, node=machine.node if slurm else "") for machine in [*self.nodes(), Machine("node02", 32, None, 256, 4.0, watts=250.0, node="node02", seconds=40)]))
                self.assertOneNumber()

    def test_one_that_is_off(self):
        for slurm in (True, False):
            with self.subTest(slurm=slurm):
                self.setUp()
                machines = [HEAD, *(replace(machine, node=machine.node if slurm else "") for machine in self.nodes())]
                self.show(*machines, looks=1)
                self.show(*machines[:2], replace(machines[2], on=False, state="DOWN*"))
                self.assertOneNumber()


class PlaceTests(Cluster):
    """What single places did wrong."""

    def test_nothing_is_measured(self):
        """Not known is something else than 0."""
        self.show(replace(HEAD, on=False), Machine("node01", 32, 71.0, 256, 50.0, CARDS, on=False))
        summary, graph = d_aquila.summary(), d_aquila.collect_metrics()
        self.assertEqual([summary[key] for key in ("cluster_cpu_usage_percent", "cluster_memory_usage_percent", "cluster_gpu_usage_percent", "gpu_power_watts", "max_gpu_temp_celsius", "network")], [None] * 6)
        self.assertEqual({"cpu", "memory", "gpu", "gpu_temp", "gpu_power"} & {key for key, value in graph.items() if value == value}, set())
        self.assertIsNone(d_aquila.measured_summary()["cpu"]["percent"])

    def test_prometheus_is_away(self):
        self.show(HEAD, Machine("node01", 32, 71.0, 256, 50.0, CARDS))
        with mock.patch.object(d_aquila, "prometheus", side_effect=HTTPException(status_code=503, detail="gone")):
            self.assertIsNone(d_aquila.summary()["cluster_cpu_usage_percent"])
            self.assertIsNone(d_aquila.summary()["cluster_memory_usage_percent"])
            self.assertEqual(d_aquila.node_exporter_usage_by_name(), {})

    def test_an_older_version_counted_the_slices_of_a_card(self):
        """2 cards in 14 slices (MIG) were 14 cards for it. Nobody took 12 out."""
        old = {"name": "gpu01", "kind": "slurm", "on": True, "slurm": "usable", "about": {"cores": 64, "gpus": 14}}
        for ago in (120, 60):
            self.book.add([old], time.time() - 600 - ago)
        self.show(HEAD, Machine("gpu01", 64, 50.0, 256, 40.0, node="gpu01", gres="gpu:h100_1g.10gb:14(S:0-1)"))
        self.assertEqual(self.book.servers()["gpu01"]["about"]["gpus"], 2)
        self.assertEqual([change for change in self.book.changes(0, self.now + 60) if change["what"] == "gpus"], [])

    def test_slurm_is_silent_and_a_node_is_off(self):
        off = Machine("gpu01", 64, 20.0, 512, 30.0, CARDS, node="gpu01", state="DOWN*", on=False)
        self.show(HEAD, Machine("node01", 32, 71.0, 256, 50.0, node="node01"), off)
        self.slurm = False
        d_aquila.LOOKED.update(nodes=[], at=time.monotonic())
        summary, center = d_aquila.summary(), d_aquila.measured_summary()
        self.assertEqual((summary["cluster_core_total"], summary["cluster_gpu_total"], center["gpu"]["all"], summary["cluster_cpu_usage_percent"]), (104, 2, 2, 71.0))

    def test_right_after_a_start(self):
        """Somebody opens the page before D-aquila looked for the first time. What is off counts already."""
        machines = [HEAD, Machine("node01", 32, 71.0, 256, 50.0, node="node01"), Machine("node02", 64, 71.0, 256, 50.0, CARDS, node="node02", state="DOWN*", on=False)]
        self.show(*machines, looks=0)
        d_aquila.LOOKED["at"] = -float("inf")
        d_aquila.nodes()
        summary = d_aquila.summary()
        self.assertEqual((summary["cluster_core_total"], summary["cluster_gpu_total"], summary["cluster_cpu_usage_percent"]), (104, 2, 71.0))

    def test_a_prometheus_that_asks_only_every_other_minute(self):
        self.show(HEAD, Machine("node01", 32, 71.0, 256, 50.0))
        seldom, asked = self.prometheus.rows, []

        def rows(question):
            asked.append(question)
            return [row for row in seldom(question) if question != sums.busy(sums.NOW) or row[0]["instance"] != "node01:9100"]

        self.prometheus.rows = rows
        self.assertEqual({name: row["cpu_usage_percent"] for name, row in d_aquila.node_exporter_usage_by_name().items()}, {OWN: 4.0, "node01": 71.0})
        self.prometheus.rows = lambda question: asked.append(question) or seldom(question)
        asked.clear()
        d_aquila.node_exporter_usage_by_name()
        self.assertNotIn(sums.busy(sums.WIDER), asked)

    def test_the_login_server_in_the_list_of_slurm(self):
        """Its exporter tells that it is there. slurmd does not run on it, and nobody waits for that."""
        self.show(HEAD, Machine("node01", 32, 71.0, 256, 50.0, node="node01"), Machine("login01", 8, 3.0, 32, 20.0, node="login01", state="DOWN*"))
        graph = d_aquila.collect_metrics()
        self.assertEqual({state: graph[f"nodes_{state}"] for state in ("idle", "busy", "warn", "down")}, {"idle": 2, "busy": 0, "warn": 0, "down": 0})
        self.assertEqual((graph["cpu"], d_aquila.summary()["cluster_cpu_usage_percent"]), (71.0, 71.0))

    def test_slurm_is_silent_and_its_nodes_keep_their_names(self):
        self.show(HEAD, Machine("compute01", 32, 71.0, 256, 50.0, node="n01"), Machine("compute02", 32, 31.0, 256, 50.0, node="n02"))
        self.slurm = False
        d_aquila.LOOKED.update(nodes=[], at=time.monotonic())
        self.assertEqual({row["name"]: row["cpu_usage_percent"] for row in d_aquila.every_server()["others"]}, {OWN: 4.0, "n01": 71.0, "n02": 31.0})
        self.assertEqual(d_aquila.summary()["cluster_cpu_usage_percent"], 51.0)  # Still the nodes, not all servers.
        # D-aquila starts again while Slurm is still away.
        again = naming.Naming(lambda: {OWN})
        again.recall(d_aquila.WATCHER.problems.seen)
        self.assertEqual([again.in_lists(name) for name in ("compute01", "compute02", OWN)], ["n01", "n02", OWN])

    def test_there_is_never_less_memory_than_was_measured(self):
        """RealMemory in slurm.conf is often a little less than the server has."""
        self.show(HEAD, Machine("n01", 32, 71.0, 256, 50.0, node="n01"))
        for told, whole in ((250, 256), (512, 512)):
            with mock.patch.object(d_aquila, "whole_cluster", lambda told=told: {"cores": 32, "gpus": 0, "memory": told * GB}):
                answer = d_aquila.summary()
            self.assertEqual((answer["cluster_memory_measured_bytes"] // GB, answer["cluster_memory_total_bytes"] // GB), (256, whole))

    def test_a_node_of_slurm_that_only_d_aquila_measures(self):
        """A server alone, with Slurm and without a program for Prometheus."""
        for known, right in ((None, (7.5, 40.0)), (12.0, (12.0, None))):
            rows = [{"name": "box", "hostname": OWN, "cpu_usage_percent": known, "memory_usage_percent": None}, {"name": "n02", "cpu_usage_percent": None, "memory_usage_percent": None}]
            with mock.patch.object(d_aquila, "own_server_row", lambda: {"cpu_usage_percent": 7.5, "memory_usage_percent": 40.0, "state": "MONITORED"}):
                d_aquila.add_own_use(rows)
            self.assertEqual([(row["cpu_usage_percent"], row["memory_usage_percent"]) for row in rows], [right, (None, None)])
            self.assertNotIn("state", rows[0])

    def test_one_prometheus_for_two_clusters(self):
        own, other = (Machine(f"node01.{cluster}.example.org", 32, busy, 256, used, address=f"node01.{cluster}.example.org", node=node) for cluster, busy, used, node in (("alpha", 10.0, 20.0, "node01"), ("beta", 90.0, 80.0, "")))
        for machines in ((own, other), (other, own)):
            self.setUp()
            self.show(HEAD, *machines)
            rows = d_aquila.every_server()
            self.assertEqual([(row["name"], row["cpu_usage_percent"]) for row in rows["nodes"]], [("node01", 10.0)])
            self.assertEqual({row["name"]: row["cpu_usage_percent"] for row in rows["others"]}, {OWN: 4.0, "node01@beta": 90.0})
            self.assertEqual({name: cells[-1] for name, cells in d_aquila.node_history("cpu", "15m")["nodes"].items()}, {OWN: 4.0, "node01": 10.0, "node01@beta": 90.0})
            self.assertEqual(set(d_aquila.node_exporters()), {OWN, "node01", "node01@beta"})


class NamingTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        patch = mock.patch.object(naming.time, "time", lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)
        self.naming = naming.Naming(lambda: {"head01"})

    def names(self, names, started):
        first = self.naming.decide(names, lambda: started)
        self.now += naming.SURE + 1
        return first, self.naming.decide(names, lambda: started)

    def test_one_server_under_two_addresses(self):
        names = {"gpu01:9100": "gpu01", "10.0.0.5:9100": "gpu01.example.org"}
        for started in ({"gpu01:9100": 1000.0, "10.0.0.5:9100": 1002.0}, {}):
            self.assertEqual(self.names(names, started)[1], {"gpu01:9100": "gpu01", "10.0.0.5:9100": "gpu01"})

    def test_new_servers_that_are_all_called_localhost(self):
        names = {"10.0.0.5:9100": "localhost", "10.0.0.6:9100": "localhost"}
        first, later = self.names(names, {"10.0.0.5:9100": 1000.0, "10.0.0.6:9100": 5000.0})
        self.assertEqual(set(first.values()), {"localhost"})  # One look is not enough: a clock that is put right looks the same.
        self.assertEqual(later, {"10.0.0.5:9100": "localhost@10-0-0-5", "10.0.0.6:9100": "localhost@10-0-0-6"})

    def test_a_clock_that_is_put_right_makes_no_second_server(self):
        names = {"gpu01:9100": "gpu01", "10.0.0.5:9100": "gpu01"}
        self.naming.decide(names, lambda: {"gpu01:9100": 1000.0, "10.0.0.5:9100": 1090.0})
        self.now += 60
        self.naming.decide(names, lambda: {"gpu01:9100": 1090.0, "10.0.0.5:9100": 1090.0})
        self.now += naming.SURE
        self.assertEqual(set(self.naming.decide(names, lambda: {"gpu01:9100": 1090.0, "10.0.0.5:9100": 1180.0}).values()), {"gpu01"})

    def test_a_server_that_does_not_answer_keeps_its_name(self):
        names = {"node01.beta.example.org:9100": "node01", "10.0.0.7:9100": "node01"}
        started = {"node01.beta.example.org:9100": 1000.0, "10.0.0.7:9100": 9000.0}
        self.naming.learn([{"name": "node01", "hostname": "node01", "addr": "10.0.0.7"}])
        right = {"node01.beta.example.org:9100": "node01@beta", "10.0.0.7:9100": "node01"}
        self.assertEqual(self.names(names, started)[1], right)
        self.assertEqual(self.naming.decide(names, lambda: {}), right)

    def test_the_names_of_slurm(self):
        self.naming.learn([{"name": "n01", "hostname": "compute01"}, {"name": "node02", "hostname": "node02"}])
        self.assertEqual([self.naming.in_lists(name) for name in ("compute01", "node02", "other")], ["n01", "node02", "other"])
        self.naming.learn([{"name": f"try{number}", "hostname": "head01"} for number in range(3)])  # Several nodes on one server.
        self.assertEqual((self.naming.in_lists("head01"), self.naming.words()), ("head01", set()))
        self.naming.recall({"slurm", naming.NOTE, "node-name:strange"})
        self.assertEqual(self.naming.hosts(), [])


class CountTests(unittest.TestCase):
    def test_one_exporter_of_a_server_counts(self):
        names = {("a:9100", "node"): "gpu01", ("a:9100", "other"): "gpu01", ("b:9100", "node"): "n1"}
        answers = {"cores": {("a:9100", "node"): 64, ("a:9100", "other"): 64, ("b:9100", "node"): 8, ("c:9100", "node"): 4}, "cpu": {("a:9100", "other"): 50}}
        self.assertEqual(sums.of_servers(answers, names), {"gpu01": {"cores": 64, "cpu": 50}, "n1": {"cores": 8}})

    def test_what_nobody_knows_is_none(self):
        self.assertEqual(set(sums.together({}).values()), {None})
        self.assertEqual(sums.together({"n1": {"cores": 0, "cpu": 5, "memory_total": 0, "memory_free": 0}})["cpu"], None)
        self.assertEqual(sums.of_cards({}), {"count": 0, "used": 0, "usage": None, "heat": None, "watts": None})
        self.assertEqual(sums.of_cards({"gpu01": {"0": {"temp": 50.0}}}), {"count": 1, "used": 0, "usage": None, "heat": 50.0, "watts": None})

    def test_the_tasks_of_an_array_that_wait(self):
        for job_id, number in (("7", 1), ("7_3", 1), ("7+1", 1), ("7_[0-9]", 10), ("7_[0-1000%5]", 1001), ("7_[1,5,9-11]", 5), ("7_[0-20:4%2]", 6), ("7_[3]", 1), ("7_[9-1]", 1), ("7_[]", 1), ("7_[1-3,...]", 1), ("", 1)):
            with self.subTest(job_id=job_id):
                self.assertEqual(slurm_jobs.tasks_in(job_id), number)

    def test_a_node_whose_job_just_ends_is_busy(self):
        self.assertEqual([d_aquila.alerts.node_condition(state) for state in ("IDLE+COMPLETING", "MIXED", "ALLOCATED", "IDLE", "DOWN+COMPLETING")], ["busy", "busy", "busy", "idle", "down"])


if __name__ == "__main__":
    unittest.main()
