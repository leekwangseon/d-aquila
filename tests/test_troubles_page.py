"""The page of the troubles and the signs of it on every screen: one list, one number, and nothing of it left when somebody signs out."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FILES = ("app.js", "find.js", "incident.js", "index.html", "pauses.js", "settings.js", "tab.js", "troubles.js", "troubles_page.js")
APP, FIND, INCIDENT, INDEX, PAUSES, SETTINGS, TAB, TROUBLES, PAGE_OF_TROUBLES = ((ROOT / name).read_text(encoding="utf-8") for name in FILES)


def part(text: str, name: str) -> str:
    """One function of a script, up to the brace that closes it."""
    return re.search(rf"^(?:async )?function {name}\(.*?^}}", text, re.M | re.S).group(0)


# What the files need of the rest of the page.
PAGE = """
  const LOCALE = "ko-KR", currentUser = { username: "kim" };
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const escapeHtml = (text) => String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");
  let translated = 0; const fromServer = (text) => { translated += 1; return text; };
  const shownName = (name) => ({ node01: "계산 1" })[name] || name, oneName = (name) => String(name).split(".")[0].toLowerCase();
  const heard = {}, parts = {}, shown = {}, asked = [], opened = [];
  const element = (id) => (parts[id] ||= { id, addEventListener: (name, then) => { heard[`${id} ${name}`] = then; }, append: () => {}, value: "" });
  const put = (id, text) => { shown[id] = text; };
  const careRow = ({ title, detail, tone, after = "" }) => `[${tone}|${title}|${detail}]${after}`, pausedRow = ({ id }) => `[pause ${id}]`, unwatchedRows = (rows) => rows.map(({ what }) => what).join(), ownLimitRows = () => "";
  const isOpen = (row) => !row.paused && ["bad", "warn"].includes(row.level);
  let troubleLine = (row, place) => `<${place}${row.id}>`; const pressTrouble = () => opened.push("pressed"), openPause = (name) => opened.push(name);
  const REPORT_TROUBLES = { "node.down": "서버 꺼짐", "disk.full": "저장 공간 부족" }, INCIDENT_ROWS = 40, REPORT_KINDS = new Map([["incident", { host: {} }]]);
  const incidentTitle = (row) => fromServer(row.title), incidentPlace = (row) => shownName(row.server || "");
  let incidentRow = ({ rows }) => `<past ${rows.map(({ id }) => id).join("+")}>`;
  let [incidentList, incidentTrouble, incidentWords, incidentAll, incidentKind, incidentServer, incidentUrgent, incidentOpen] = [null, "", "", false, "", "", false, ""];
  let [incidentAway, incidentClearing] = [false, ""]; const incidentWhen = (time) => `시각 ${time}`;
  let currentView = "troubles", arrived = 1, allowed = [], rows = [], troubleSaid = "", troubleAnswer = { may: true, problems: [], pauses: [] }, troubleSum = null;
  const troubleRows = () => rows, mayCare = () => troubleAnswer.may, can = (ability) => troubleAnswer.may || allowed.includes(ability), canOpen = () => true, buildIncidents = () => {}, loadIncidents = () => asked.push("past");
  const tell = (value) => console.log(JSON.stringify(value));
"""
LIST = "\n".join([
    *re.findall(r"^(?:const (?:incidentIsSearched|incidentEnd|incidentWordsOf)|let incidentDrawn) = .*$", INCIDENT, re.M),
    *(part(INCIDENT, name) for name in ("incidentGroups", "incidentPart", "isSought", "isSoughtIncident", "fillChoice", "drawIncidentChoices", "drawIncidentRows", "incidentClearedRow", "clearIncidents")), PAGE_OF_TROUBLES, (ROOT / "together.js").read_text(encoding="utf-8")
])
SOME = """
  rows = [
    { id: "look", level: "warn", title: "6분 전에 마지막으로 살펴봤습니다" }, { id: "a", kind: "node.down", server: "node01", level: "bad", title: "계산 1 꺼짐", detail: "" },
    { id: "b", kind: "disk.full", server: "", level: "warn", title: "/scratch 저장 공간 91%", detail: "" }, { id: "c", kind: "node.down", server: "node02", level: "bad", paused: true, title: "node02 꺼짐", detail: "" },
    { id: "own planned", level: "info", title: "계획된 점검 중인 노드 2대", detail: "" }, { id: "own pending", level: "info", title: "작업 3개가 기다리는 중", detail: "" }
  ];
  incidentList = { rows: [
    { id: "p1", kind: "node.down", server: "node01.lab", urgent: true, title: "node01 꺼짐", ended: 5 }, { id: "p2", kind: "disk.full", server: "", urgent: false, title: "/scratch 저장 공간 95%", ended: 6 },
    { id: "p3", kind: "node.down", server: "node01", urgent: true, title: "node01 꺼짐", ended: null }] };
"""


def run_page(test: unittest.TestCase, commands: str, files: str = LIST):
    done = subprocess.run(["node", "-"], input="\n".join([PAGE, files, commands]), capture_output=True, encoding="utf-8", timeout=30)
    test.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
    return json.loads(done.stdout)


@unittest.skipUnless(shutil.which("node"), "needs node")
class ThePage(unittest.TestCase):
    def test_now_stands_above_what_was_and_nothing_twice(self):
        now, past = run_page(self, SOME + "drawTroublesPage(); tell([shown.troublesNow, shown.incidentRows]);")
        self.assertEqual(re.findall(r"<(page .*?|past .*?)>", now + past), ["page look", "page a", "page b", "page c", "past p2", "past p1"])
        self.assertIn("<span>3</span>", now)  # As the sign counts them: not the one that is paused, and the list that may be old as well.

    def test_a_pause_holds_for_what_the_page_sees_by_itself(self):
        """The alarms were paused for all, and the menu still counted a storage that the page finds rather full."""
        first, then = run_page(self, f"""{{
          const troubleLook = () => "fresh", lookRow = () => null, isUnknown = () => false, toldTroubles = () => [{{ id: "told", level: "bad", paused: false, server: "node01" }}];
          const ownTroubles = () => [{{ id: "storage", level: "warn" }}, {{ id: "node", level: "bad", server: "node02.lab" }}, {{ id: "planned", level: "info" }}, {{ id: "slurm", level: "unknown" }}];
          {re.search(r"^const pausesOf = .*$", TROUBLES, re.M)[0]}
          {part(TROUBLES, "troubleRows")}
          const seen = () => troubleRows().filter(({{ paused }}) => paused).map(({{ id }}) => id);
          troubleAnswer.pauses = [{{ server: "node02", until: 9 }}]; const one = seen(); troubleAnswer.pauses.push({{ server: "", until: 9 }}); tell([one, seen()]);
        }}""", files="")
        self.assertEqual((first, sorted(then)), (["node"], ["node", "storage"]))

    def test_the_filters_are_for_both_lists(self):
        seen = run_page(self, SOME + """
          const look = (more) => {
            [incidentWords, incidentKind, incidentServer, incidentUrgent, incidentOpen] = ["", "", "", false, ""]; more(); drawIncidentRows();
            return (shown.troublesNow + shown.incidentRows).match(/<(?:page|past) .*?>/g).map((one) => one.slice(1, -1));
          };
          tell([look(() => { incidentWords = "scratch 저장"; }), look(() => { incidentKind = "node.down"; }), look(() => { incidentServer = "node01"; }), look(() => { incidentUrgent = true; }), look(() => { incidentOpen = "now"; }), look(() => { incidentOpen = "over"; })]);
        """)
        look = "page look"  # Whether the list can be trusted is never filtered away.
        self.assertEqual(seen, [[look, "page b", "past p2"], [look, "page a", "page c", "past p1"], [look, "page a", "past p1"], [look, "page a", "page c", "past p1"], [look, "page a", "page b", "page c"], ["past p2", "past p1"]])

    def test_in_the_reports_it_is_the_list_of_all_troubles_as_before(self):
        self.assertEqual(run_page(self, SOME + """
          currentView = "report"; const look = (open) => { incidentOpen = open; drawIncidentRows(); return [shown.troublesNow, shown.incidentRows.match(/<past .*?>/g)]; }; tell([look(""), look("now"), look("over")]);
        """), [["", ["<past p3>", "<past p2>", "<past p1>"]], ["", ["<past p3>"]], ["", ["<past p2>", "<past p1>"]]])

    def test_the_list_of_what_is_over_can_be_cleared(self):
        before, after, away, searched, viewer, later, all_gone, reports, just_ending = run_page(self, SOME + """
          allowed = ["admin.manage"]; troubleAnswer.may = false;
          const look = (more = () => {}) => { more(); drawIncidentRows(); return [(shown.troublesNow + shown.incidentRows).match(/<(?:page|past) .*?>/g), ["incidentClear", "incidentAway", "incidentUnclear"].filter((id) => shown.incidentRows.includes(`id="${id}"`)), /치워 둔 장애 \\d+건/.exec(shown.incidentRows)?.[0], shown.incidentRows.includes("찾는 장애가 없습니다") || shown.incidentRows.includes("이 기간에 끝난")]; };
          const cleared = (until) => { incidentList = { ...incidentList, cleared: { until, by: "kim", at: 9 } }; };
          tell([look(), look(() => cleared(5)), look(() => { incidentAway = true; }), look(() => { incidentAway = false; incidentServer = "node01"; }), look(() => { incidentServer = ""; allowed = []; }), look(() => { allowed = ["admin.manage"]; cleared(4); }),
            look(() => cleared(6)), look(() => { currentView = "report"; }),
            look(() => { currentView = "troubles"; cleared(6); incidentList.cleared.kept = ["p1"]; })]);
        """)
        now = ["<page look>", "<page a>", "<page b>", "<page c>"]
        self.assertEqual(before, [[*now, "<past p2>", "<past p1>"], ["incidentClear"], None, False])
        self.assertEqual(after, [[*now, "<past p2>"], ["incidentClear", "incidentAway", "incidentUnclear"], "치워 둔 장애 1건", False])
        self.assertEqual(away, [[*now, "<past p2>", "<past p1>"], ["incidentClear", "incidentAway", "incidentUnclear"], "치워 둔 장애 1건", False])
        self.assertEqual(searched, [["<page look>", "<page a>"], ["incidentAway", "incidentUnclear"], "치워 둔 장애 1건", False])  # Whoever looks for it learns that it is there.
        self.assertEqual(viewer, [[*now, "<past p2>"], ["incidentAway"], "치워 둔 장애 1건", False])
        self.assertEqual(later, [[*now, "<past p2>", "<past p1>"], ["incidentClear"], None, False])
        self.assertEqual(all_gone, [now, ["incidentAway", "incidentUnclear"], "치워 둔 장애 2건", False])
        self.assertEqual(reports, [["<past p3>", "<past p2>", "<past p1>"], [], None, False])  # There everything stands.
        self.assertEqual(just_ending, [[*now, "<past p1>"], ["incidentClear", "incidentAway", "incidentUnclear"], "치워 둔 장애 1건", False])  # It was on no list when somebody pressed the button.

    def test_clearing_asks_the_server_and_says_when_it_failed(self):
        self.assertEqual(run_page(self, SOME + """
          allowed = ["admin.manage"]; incidentList.now = 7; let fails = false; const sent = [];
          const apiPost = async (path, body) => { sent.push([path, body.until]); if (fails) throw new Error("가득 참"); return { cleared: body.until ? { until: body.until, by: "kim", at: 8 } : null }; };
          const has = () => ["<past p1>", "가득 참"].map((text) => shown.incidentRows.includes(text));
          (async () => { drawIncidentRows(); await clearIncidents(incidentList.now); const one = has(); await clearIncidents(0); const two = has(); fails = true; await clearIncidents(7); tell([sent, one, two, has()]); })();
        """), [[["/api/problems/clear", 7], ["/api/problems/clear", 0], ["/api/problems/clear", 7]], [False, False], [True, False], [True, True]])

    def test_what_is_over_of_an_event_that_goes_on_is_among_what_is_over(self):
        """Three of four servers that went off together are back. Nobody could find them before the last one was back, too."""
        event = """
          rows = [{ id: "d", kind: "node.down", server: "node04", level: "bad", title: "node04 꺼짐", detail: "" }];
          incidentList = { now: 9000, rows: [1, 2, 3, 4].map((n) => ({ id: `p${n}`, event: "p1", since: 100 + n, kind: "node.down", server: `node0${n}`, title: `node0${n} 꺼짐`, detail: "", ended: n < 4 ? 700 + n : null })) };
          const past = () => { drawIncidentRows(); return shown.incidentRows.match(/<past .*?>/g); };
        """
        self.assertEqual(run_page(self, event + """
          const seen = [past()]; incidentServer = "node02"; seen.push(past()); incidentServer = "node04"; seen.push(past()); incidentServer = "";
          currentView = "report"; for (incidentOpen of ["", "now", "over"]) seen.push(past()); tell(seen);
        """), [["<past p1+p2+p3>"], ["<past p1+p2+p3>"], None, ["<past p1+p2+p3+p4>"], ["<past p4>"], ["<past p1+p2+p3>"]])
        real = part(INCIDENT, "incidentRow").replace("function incidentRow(", "incidentRow = function (")
        text = run_page(self, event + f"""
          const incidentTogether = (rows) => rows.map(({{ server }}) => server).join(), incidentFull = String, incidentLasted = String, incidentFor = String, incidentUnseen = () => null;
          {real}; incidentList.rows.forEach((row) => {{ row.event = "e"; }}); drawIncidentRows(); tell(shown.incidentRows);
        """)
        self.assertIn("<strong>node01,node02,node03</strong><small>함께 시작된 장애 3건 · 함께 시작된 장애 1건은 아직 이어짐</small>", text)
        self.assertIn("602 동안", text)  # Until the third was back.
        self.assertIn('data-incident="e"', text)  # The report about all four.

    def test_a_long_history_costs_nothing_while_nobody_searches(self):
        """In English every text goes through hundreds of patterns, and this page is drawn every 15 seconds."""
        self.assertEqual(run_page(self, """
          incidentList = { rows: Array.from({ length: 3000 }, (_, n) => ({ id: `p${n}`, since: n, ended: n + 1, kind: "node.down", server: `node${n % 90}`, title: `node${n % 90} 꺼짐`, detail: "" })) };
          const seen = [], look = () => { const before = [translated, shown.incidentRows]; shown.incidentRows = "as it was"; drawIncidentRows(); seen.push([translated - before[0], shown.incidentRows !== "as it was"]); };
          look(); look(); incidentWords = "node7"; look(); incidentWords = "node77"; look(); rows = [{ id: "a", level: "bad", title: "꺼짐" }]; look(); incidentList = { rows: [] }; look(); tell(seen);
        """), [[0, True], [0, False], [6000, True], [0, True], [0, False], [0, True]])

    def test_the_choices_are_what_there_is_and_go_when_it_goes(self):
        kinds, servers, kind = run_page(self, SOME + """
          incidentKind = "disk.full"; drawIncidentRows(); const before = [shown.incidentKind, shown.incidentServer]; rows = []; incidentList = { rows: [] }; drawIncidentRows(); tell([...before, incidentKind]);
        """)
        self.assertEqual(re.findall(r'value="(.*?)">(.*?)<', kinds), [("", "모든 종류"), ("node.down", "서버 꺼짐"), ("disk.full", "저장 공간 부족")])
        self.assertEqual((sorted(re.findall(r'value="(.*?)">', servers)), kind), (["", "node01", "node02"], ""))

    def test_pauses_and_plans_stand_on_top(self):
        self.assertEqual(run_page(self, SOME + """
          troubleAnswer.pauses = [{ id: "p1", server: "" }]; drawTroublesPage(); const all = [shown.pauseRows, parts.pauseAll.hidden]; troubleAnswer.may = false; troubleAnswer.pauses = []; drawTroublesPage(); tell([all, parts.pauseAll.hidden, parts.pauseForm.hidden]);
        """), [["[pause p1][off|계획된 점검 중인 노드 2대|]", True], True, True])

    def test_what_has_just_ended_is_asked_for_at_once_and_the_rest_seldom(self):
        self.assertEqual(run_page(self, """
          let clock = 1e12; Date.now = () => clock; const seen = [], look = () => { drawTroublesPage(); seen.push(asked.length); };
          troubleAnswer.problems = [{ key: "node.down:node01" }]; look(); look(); troubleAnswer.problems = []; look(); clock += 50000; look(); clock += 20000; look(); currentView = "overview"; clock += 90000; look(); tell(seen);
        """), [1, 1, 2, 2, 3, 3])

    def test_the_settings_keep_one_line_that_leads_there(self):
        self.assertEqual(run_page(self, """
          currentView = "settings"; troubleSum = { level: "bad", count: 2, title: "지금 확인해야 할 것이 있습니다", detail: "a, b" }; drawTroublesPage(); const wrong = shown.alarmTroubles;
          troubleSum = { level: "ok", count: 0, title: "모두 정상입니다", detail: "" }; drawTroublesPage(); tell([wrong, shown.alarmTroubles, shown.troublesNow === undefined]);
        """), ["[bad|지금 있는 장애 2건|a, b]", "[ok|모두 정상입니다|]", True])

    def test_what_nobody_watches_stands_in_the_settings_with_the_way_back(self):
        """Also while another page is open, and what goes wrong is said beside the button."""
        parts = [re.search(r"^const thingCalled = .*$", TROUBLES, re.M).group(0), part(PAUSES, "unwatchedRows").replace("function unwatchedRows", "function realRows"), part(PAUSES, "careFor")]
        listener = re.search(r'^element\("unwatchedRows"\).*?^}\);', PAUSES, re.M | re.S).group(0)
        seen = run_page(self, """
          let troubleTurn = 0; const keepTroubles = (answer) => { troubleAnswer = answer; }, drawTroubles = () => drawTroublesPage(), setText = (id, text) => { shown[id] = text; };
          let refused = false; const apiPost = async (address, payload) => { asked.push([address, payload]); if (refused) throw new Error("지금은 안 됩니다"); return { ...troubleAnswer, unwatched: [] }; };
          const press = async (index) => { await heard["unwatchedRows click"]({ target: { closest: () => ({ dataset: { watch: String(index) } }) } }); await new Promise((then) => setTimeout(then, 5)); };
          (async () => {
            [currentView, troubleSum] = ["settings", null];
            troubleAnswer.unwatched = [{ server: "node01", what: "lldpd.service" }, { server: "", what: "/data" }];
            const drawn = [realRows(troubleAnswer.unwatched), realRows([])];
            drawTroublesPage(); drawn.push(shown.unwatchedRows);
            troubleAnswer.may = false; drawn.push(realRows(troubleAnswer.unwatched)); troubleAnswer.may = true;
            refused = true; await press(1); drawn.push(shown["#unwatchedSays"], shown["#troubleSays"] ?? null);
            refused = false; await press(1); drawn.push(shown["#unwatchedSays"], shown.unwatchedRows);
            tell([...drawn, asked.filter(Array.isArray)]);
          })();
        """, "\n".join([LIST, *parts, listener]))
        rows, none, called, looking, said, elsewhere, after, left, asked = seen
        self.assertIn("[off|lldpd|계산 1에서만 지켜보지 않습니다]", rows)
        self.assertIn("[off|/data|모든 서버에서 지켜보지 않습니다]", rows)
        self.assertEqual((rows.count("data-watch="), looking.count("data-watch="), none, called), (2, 0, "", "lldpd.service,/data"))
        self.assertEqual((said, elsewhere, after, left), ("지금은 안 됩니다", None, "", ""))
        self.assertEqual(asked, [["/api/problems/watch", {"server": "", "what": "/data"}]] * 2)
        self.assertIn('id="unwatchedRows"', INDEX.partition('data-care-page="alarms"')[2].partition("data-care-page=")[0])

    def test_hundreds_of_them_wait_behind_a_button(self):
        self.assertEqual(run_page(self, """
          rows = Array.from({ length: 300 }, (_, n) => ({ id: `n${n}`, level: "bad", title: "꺼짐" })); drawIncidentRows(); const few = shown.troublesNow.match(/<page /g).length;
          heard["troublesHost click"]({ target: { closest: () => ({ id: "troublesAll", dataset: {} }) } }); tell([few, shown.troublesNow.match(/<page /g).length, shown.troublesNow.includes("<span>300</span>")]);
        """), [40, 300, True])


@unittest.skipUnless(shutil.which("node"), "needs node")
class OnTheOverview(unittest.TestCase):
    def test_its_rows_have_no_button_of_the_page_and_keep_their_names(self):
        """The place of a row in the list is not the place on the screen. With it in the names the keyboard lost its button when a row moved."""
        real = part(TROUBLES, "troubleLine").replace("function troubleLine(", "troubleLine = function (")
        text = run_page(self, f"""
          const TROUBLES_SHOWN = 5, pausedUntil = () => "", whenTrouble = () => "", sumTroubles = () => ({{ detail: "" }}), drawTroubleSign = () => {{}}, drawIncidentCare = () => {{}}, drawPlans = () => {{}}, drawWall = () => {{}}, drawServerPage = () => {{}}; let troublesOpen = false, troubleRowsNow, troubleBusy = "";
          {real}; {part(TROUBLES, "drawTroubles")}
          currentView = "overview"; rows = [1, 2, 3].map((n) => ({{ id: `node.down:node0${{n}}`, server: `node0${{n}}`, level: "bad", title: "꺼짐", detail: "", keys: ["k"], way: ["보기", () => {{}}] }}));
          drawTroubles(); const there = shown.alerts; currentView = "troubles"; drawTroubles(); tell([there, shown.troublesNow]);
        """)
        self.assertEqual([len(re.findall("data-pause=", one)) for one in text], [0, 3])
        self.assertEqual(re.findall(r' id="(.*?)"', text[0]), [f"{what} node.down:node0{n}" for n in (1, 2, 3) for what in ("trouble", "take")])

    def test_who_may_not_write_a_report_can_read_it(self):
        real = part(TROUBLES, "troubleLine").replace("function troubleLine(", "troubleLine = function (")
        text = run_page(self, f"""
          const pausedUntil = () => "", whenTrouble = () => ""; let troubleBusy = "", troubleIgnores = ""; {real};
          const role = {{ id: "a", server: "n1", level: "bad", title: "꺼짐", detail: "", keys: [], report: "n1-5" }};
          const mine = troubleLine(role); troubleAnswer = {{ ...troubleAnswer, may: false }}; allowed = ["ops.view"]; tell([mine, troubleLine(role)]);
        """)
        self.assertEqual([re.findall("보고서 (쓰기|보기)", one) for one in text], [["쓰기"], ["보기"]])


SIGNS = """
  let inside = true, away = false, reportTitle = "", latestSummary = { site: { name: "시험 클러스터" } }, latestSystem = { hostname: "head01" }, troubleRowsNow = new Map();
  const signedIn = () => inside, troubleLook = () => (away ? "away" : "fresh"), drawn = [];
  const links = ["a.png", "a.svg"].map((href) => ({ href, type: href.slice(2), getAttribute: () => href }));
  globalThis.document = { title: "D-aquila", documentElement: {}, querySelectorAll: () => links, createElement: () => ({
    getContext: () => ({ drawImage: () => {}, arc: () => {}, fill() { drawn.push(this.fillStyle); }, stroke: () => {} }), toDataURL: () => `data:${drawn.length}` }) };
  globalThis.getComputedStyle = () => ({ getPropertyValue: (name) => name }); globalThis.Image = class { set src(from) { setTimeout(() => this.onload()); } };
  const wrong = (count, level = "bad") => { troubleSum = { count, level }; troubleRowsNow = new Map([["p", { level: "bad", paused: true, title: "멈춤" }], ["a", { level, short: "node01 꺼짐", title: "node01 꺼짐 외 2건" }]]); drawTab(); };
  const settle = () => new Promise((done) => setTimeout(done, 20));
  const sees = () => [document.title, parts.troubleNumber.hidden, links.map(({ href }) => href)];
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class TheTab(unittest.TestCase):
    def see(self, commands: str):
        return run_page(self, f"(async () => {{ {commands} }})();", SIGNS + TAB)

    def test_the_title_says_how_many_and_the_worst(self):
        self.assertEqual(self.see("""
          const seen = []; drawTab(); seen.push(document.title); wrong(3); seen.push(document.title); latestSummary = null; drawTab(); seen.push(document.title);
          latestSystem = null; troubleSum = { count: 0, level: "ok" }; drawTab(); seen.push(document.title); away = true; drawTab(); seen.push(document.title); tell(seen);
        """), ["시험 클러스터 · D-aquila", "(3) node01 꺼짐 · 시험 클러스터", "(3) node01 꺼짐 · head01", "D-aquila", "연결 안 됨 · D-aquila"])

    def test_nothing_stays_after_signing_out(self):
        self.assertEqual(self.see("""
          wrong(3); await settle(); const before = sees(); inside = false; drawTab(); await settle(); tell([before, sees()]);
        """), [["(3) node01 꺼짐 · 시험 클러스터", False, ["data:1", "data:1"]], ["D-aquila", True, ["a.png", "a.svg"]]])

    def test_the_picture_is_drawn_only_when_its_colour_changes(self):
        self.assertEqual(self.see("""
          wrong(3); await settle(); wrong(4); await settle(); wrong(1, "warn"); await settle(); wrong(2); inside = false; drawTab(); await settle(); tell([drawn, sees()[2]]);
        """), [["--bad-fill", "--warn-fill"], ["a.png", "a.svg"]])

    def test_the_name_of_a_printed_file_is_left_alone(self):
        self.assertEqual(self.see('reportTitle = "x"; document.title = "D-aquila 장애 보고서"; wrong(3); tell([document.title, reportTitle]);'), ["D-aquila 장애 보고서", "(3) node01 꺼짐 · 시험 클러스터"])


class InThePage(unittest.TestCase):
    def test_there_is_one_list_of_each(self):
        """A second one would sooner or later say something else."""
        self.assertIn("troubleLines(shown, ", PAGE_OF_TROUBLES)
        self.assertIn("buildIncidents(host);", part(PAGE_OF_TROUBLES, "openTroublesPage"))
        self.assertNotIn("careData.problems", PAUSES + SETTINGS)
        self.assertNotIn('"/api/problems"', SETTINGS)

    def test_the_list_comes_back_to_the_reports_and_goes_with_the_person(self):
        self.assertIn('host.prepend(element("incidentList"))', part(INCIDENT, "showIncidents"))
        self.assertIn('element("troublesHost").replaceChildren();', INCIDENT.partition("  reset: () => {")[2].partition("\n  },")[0])

    def test_the_same_row_on_two_screens_has_two_names(self):
        line = part(TROUBLES, "troubleLine")
        self.assertEqual((line.count('id="${place}'), re.findall(r'[^-]id="(?!\$\{place\})', line)), (2, []))

    def test_the_signs_are_drawn_with_the_list_and_go_with_the_session(self):
        self.assertIn("drawTab();", part(TROUBLES, "drawTroubleSign"))
        self.assertRegex(part(APP, "showLogin"), r'(?s)classList\.add\("locked"\);\s+drawTroubleSign\(\);')
        self.assertEqual(re.findall(r"currentView [^;]*", part(TROUBLES, "drawTroubleSign")), ['currentView === "troubles"'])  # On every other screen.

    def test_the_menu_shows_it_to_those_who_look_after_the_servers(self):
        self.assertIn('data-view="troubles" data-permission="ops.view"', INDEX)
        self.assertIn('querySelector("span").textContent', part(FIND, "findScreens"))  # Not "장애3".


if __name__ == "__main__":
    unittest.main()
