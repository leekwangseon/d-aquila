"""What the screens say when an answer is late, lost or empty: the last good number with its age, then that nobody knows. Never a 0."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ANSWERS, APP, CHARTS, DASHBOARDS, REPORT, TROUBLES, STYLES = ((ROOT / name).read_text(encoding="utf-8") for name in ("answers.js", "app.js", "charts.js", "dashboards.js", "report.js", "troubles.js", "styles.css"))


def part(text: str, name: str) -> str:
    """One function of a script, up to the brace that closes it."""
    return re.search(rf"^( *)(?:async )?function\*? {name}\(.*?^\1}}", text, re.M | re.S).group(0)


def rule(selector: str) -> str:
    return re.search(rf"\n\n{re.escape(selector)} {{(.*?)^}}", STYLES, re.M | re.S).group(1)


# What the file needs of the rest of the page, and a clock that the test moves.
PAGE = """
  let clock = 1e12; Date.now = () => clock;
  const later = (seconds) => { clock += seconds * 1000; };
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const fromServer = (text) => text || ""; const onWindows = () => false; const shortName = (name) => String(name).split(".")[0];
  let troubleAnswer = null;
  const lost = { unavailable: true, error: "늦음", nodes: [] };
  const tell = (value) => console.log(JSON.stringify(value));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class LastGoodAnswer(unittest.TestCase):
    def run_page(self, commands: str):
        source = "\n".join([PAGE, (ROOT / "answers.js").read_text(encoding="utf-8"), commands])
        done = subprocess.run(["node", "-"], input=source, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_it_stays_five_minutes_with_its_age_and_then_nobody_knows(self):
        self.assertEqual(self.run_page("""
          const said = [];
          const ask = (answer) => { const kept = keepAnswer("jobs", answer); said.push([kept.jobs || null, oldValue("jobs")?.text || "", isUnknown("jobs")]); };
          ask({ jobs: 41 }); later(12); ask(lost); later(170); ask(lost); later(130); ask(lost); ask({ jobs: 40 }); tell(said);
        """), [[41, "", False], [41, "10초 전 값", False], [41, "3분 전 값", False], [None, "", True], [40, "", False]])

    def test_what_a_person_may_no_longer_see_is_gone_at_once(self):
        self.assertEqual(self.run_page("""keepAnswer("jobs", { jobs: 41 }); tell(keepAnswer("jobs", { ...lost, refused: true }).jobs ?? null);"""), None)

    def test_a_summary_of_zeros_is_no_answer_where_there_was_one(self):
        self.assertEqual(self.run_page("""
          const never = keepSummary({ cluster_memory_measured_bytes: 0 }).cluster_memory_measured_bytes; const neverLate = isLate("summary");
          keepSummary({ cluster_memory_measured_bytes: 3104 }); later(5);
          tell([never, neverLate, keepSummary({ cluster_memory_measured_bytes: 0 }).cluster_memory_measured_bytes, isLate("summary")]);
        """), [0, False, 3104, True])

    def test_the_card_of_a_server_that_cannot_tell_what_goes_on_there(self):
        racks = (ROOT / "racks.js").read_text(encoding="utf-8")
        one = {"unit": "lldpd", "before": True, "ignored": False}
        inside = [{"stopped": None, "missing": [{"folder": "/data", "before": True, "ignored": False}, {"folder": "/old", "before": True, "ignored": True}], "start": None}, {"stopped": [one, {**one, "unit": "sssd", "before": False}], "missing": [], "start": None}]
        self.assertEqual(self.run_page(f"""
          const someOf = (rows) => rows.join(", "); {part(racks, "insideRows")}
          tell({json.dumps(inside)}.map((inside) => insideRows({{ inside }}).map(([, value]) => value || "")));
        """), [["모름", "/data: 처음 볼 때부터 빠져 있음, /old: 지켜보지 않음", ""], ["lldpd: 설치 전부터 멈춰 있음, sssd", "", ""]])

    def test_servers_stay_and_then_only_their_names_are_known(self):
        self.assertEqual(self.run_page("""
          const say = (kept) => kept.nodes.map(({ name, state, cpu_alloc, unsure }) => [name, state, cpu_alloc ?? null, !!unsure]);
          const said = [say(keepServers({ nodes: [{ name: "node01", state: "ALLOCATED", cpu_alloc: 96 }], others: [] }))];
          later(20); said.push(say(keepServers(lost)), say(keepServers({}))); later(400); said.push(say(keepServers(lost)), say(keepServers({ ...lost, refused: true }))); tell([said, isLate("slurm")]);
        """), [[[["node01", "ALLOCATED", 96, False]]] * 3 + [[["node01", "UNKNOWN", None, True]], []], False])

    def test_slurm_is_silent_and_the_rest_goes_on(self):
        self.assertEqual(self.run_page("""
          const say = (kept) => [kept.nodes.map(({ name, state, on }) => [name, state, on]), kept.others.map(({ name, unsure }) => [name, !!unsure])];
          keepServers({ nodes: [{ name: "node01", state: "IDLE", on: true }, { name: "node02", state: "IDLE", on: true }], others: [{ name: "oss01" }] });
          const silent = { error: "Slurm", nodes: [], others: [{ name: "node01", on: false }, { name: "oss01" }] };
          later(20); const soon = say(keepServers(silent)); later(400); tell([soon, say(keepServers(silent)), expectsSlurm()]);
        """), [[[["node01", "IDLE", False], ["node02", "IDLE", None]], [["oss01", False]]], [[], [["node01", False], ["oss01", False], ["node02", True]]], True])


class Screens(unittest.TestCase):
    """The page cannot be run here, so these look at what its scripts do with the answers."""

    def test_every_answer_goes_through_the_keeper(self):
        refresh = part(APP, "refreshData")
        for name in ("system", "policy", "jobs", "ipmi", "parts", "targets"):
            self.assertRegex(refresh, rf'keepAnswer\("{name}"')
        self.assertIn("keepSummary(", refresh)
        self.assertIn("keepServers(", refresh)

    def test_an_unknown_number_is_no_zero(self):
        for screen, tiles in (("drawOverview", ("running", "pending", "nodes")), ("drawJobQueue", ("running", "pending", "cpu", "gpu"))):
            text = part(DASHBOARDS, screen)
            for key in tiles:
                self.assertRegex(text, rf'key: "{key}", label: [^\n]*?value: (?:now\.\w+Known \? [^\n]*? : null|known\()', f"{screen} {key}")
        self.assertRegex(part(DASHBOARDS, "drawResources"), r"const network = system\?\.network \? .* : null;")

    def test_all_fine_is_only_said_of_nodes_that_are_known(self):
        text = part(DASHBOARDS, "nodeAnswers")
        self.assertLess(text.index("if (!now.nodesKnown)"), text.index('t("모두 정상")'))
        self.assertIn('oldValue("nodes", "slurm")', text)
        self.assertRegex(DASHBOARDS, r"const conditionOf = \(server\) => \(isUnsure\(server\) \? \"unknown\"")

    def test_one_server_does_not_stand_for_the_cluster(self):
        numbers = part(DASHBOARDS, "currentNumbers")
        self.assertRegex(numbers, r"const alone = allServers\(\)\.length < 2;")
        self.assertNotRegex(numbers, r"\n    (cpu|memory): [^\n]*measured\(system")

    def test_usage_and_allocation_are_two_numbers(self):
        self.assertNotIn("nodeUsagePercent(node.cpu_alloc", part(DASHBOARDS, "nodeCell"))

    def test_the_mean_power_counts_the_cards_that_are_measured(self):
        self.assertIn("now.gpuPower / now.gpuMeasured", part(DASHBOARDS, "drawPower"))
        self.assertIn('t`${now.gpuTotal}장`', part(DASHBOARDS, "drawOverview"))  # Without Slurm nothing is allocated.

    def test_the_sentence_over_the_picture_counts_the_nodes_with_jobs(self):
        self.assertRegex(part(DASHBOARDS, "drawScene"), r"노드 \$\{nodesWithJobs\(\)")

    def test_silent_slurm_is_a_trouble_before_the_alarms_know_it(self):
        self.assertIn('add("slurm silent"', part(TROUBLES, "troubleLate"))
        self.assertIn("expectsSlurm()", part(TROUBLES, "troubleLate"))

    def test_a_choice_stays_while_the_graphs_are_fetched(self):
        self.assertRegex(DASHBOARDS, r'power: !!graphData && !hasTrack\("power"\)')

    def test_an_empty_map_draws_nothing_when_its_width_changes(self):
        empty = part(DASHBOARDS, "drawNodeMap").split("if (!nodes.length) {")[1].split("return;")[0]
        self.assertIn("Charts.honeycomb(host, []);", empty)
        self.assertRegex(part(CHARTS, "honeycomb"), r"if \(!\w+\.length\) \{[^}]*host\.redraw")

    def test_lost_graphs_say_why(self):
        self.assertIn("graphTrouble", part(DASHBOARDS, "drawLines"))
        self.assertIn("sayGraphTrouble(error.message)", DASHBOARDS)

    def test_an_answer_without_its_list_is_no_empty_cluster(self):
        self.assertIn('keepAnswer("jobs", jobData, Array.isArray(jobData.jobs))', APP)
        self.assertIn("Array.isArray(answer.nodes)", part(ANSWERS, "keepServers"))
        self.assertIn("jobsNow.jobs && !jobsNow.unavailable", part(APP, "refreshData"))

    def test_heat_does_not_say_none_when_nobody_knows(self):
        power = part(DASHBOARDS, "drawPower")
        self.assertIn('latestSystem ? t("센서 없음") : t("확인 안 됨")', power)
        self.assertIn('latestSystem ? t("없음") : t("확인 안 됨")', power)
        self.assertIn('isUnknown("ipmi") ? t("확인 안 됨") : t("없음")', power)
        self.assertIn('latestSystem ? t("이 서버에서 온도 센서를 읽을 수 없습니다.") : whyLate("system")', power)

    def test_the_memory_in_use_belongs_to_its_percentage(self):
        self.assertEqual(DASHBOARDS.count("memoryInUse(system"), 2)
        self.assertNotIn("memory.used_bytes", DASHBOARDS)
        self.assertNotIn("memory?.used_bytes", DASHBOARDS)

    def test_a_strange_count_does_not_spoil_the_sum(self):
        self.assertIn("(Number(row[name]) || 0)", DASHBOARDS)

    def test_the_first_date_of_a_report_keeps_clear_of_the_scale(self):
        self.assertIn("Math.max(place(index), frame.left", REPORT)

    def test_one_of_a_kind(self):
        for word in ('t("노드", "one")', 't("작업", "single")'):
            self.assertIn(word, DASHBOARDS)

    def test_long_names_have_room(self):
        self.assertIn("minmax(0, 1fr)", rule(".led-list"))
        self.assertIn("overflow-wrap: anywhere", rule(".led-head span"))  # Two servers may differ only at the end.
        self.assertIn("flex: none", rule(".node-card header b"))
        self.assertIn("min-width: 180px", rule(".cell-note"))
        self.assertRegex(CHARTS, r"shorten\(context, name, width \* 0\.4")
        self.assertIn("lineRoom(", part(CHARTS, "stats"))


if __name__ == "__main__":
    unittest.main()
