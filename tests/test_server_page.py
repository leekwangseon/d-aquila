"""The page about one server, with made-up answers: what stands on it, whose problems, and what becomes of a note that two people write."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SERVER, DASHBOARDS, TROUBLES, INDEX, CHARTS = ((ROOT / name).read_text(encoding="utf-8") for name in ("server.js", "dashboards.js", "troubles.js", "index.html", "charts.js"))

# What the file needs of the rest of the page.
PAGE = """
  const LOCALE = "ko-KR";
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const escapeHtml = (text) => String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");
  const TONE = new Proxy({}, { get: (_, name) => name }), PRINT = { print: () => asked.push("print"), addEventListener: (name, then) => { heard[name] = then; } };
  const fromServer = (text) => text, shownName = (name) => ({ gpu07: "계산 7" })[name] || name, measured = (value) => (value ?? undefined) === undefined ? NaN : Number(value);
  const heard = {}, parts = {}, shown = {}, asked = [], opened = [], charts = [], tiles = [];
  const element = (id) => (parts[id] ||= { id, value: "", hidden: false, parentElement: {}, addEventListener: (name, then) => { heard[`${id} ${name}`] = then; }, focus: () => opened.push(`focus ${id}`) });
  globalThis.document = { hidden: false, title: "D-aquila", querySelectorAll: () => [] }; globalThis.window = PRINT;
  const put = (id, text) => { shown[id] = text; }, setText = (id, text) => { shown[id.slice(1)] = text; };
  const partVerdict = ({ level, title, detail, trouble }) => `[${level}|${title}|${detail}|${trouble}]`, modelText = (server) => server.model;
  const node = { name: "gpu07", state: "IDLE", on: true, cpu_usage_percent: 12, memory_usage_percent: null, gpu_total: 2, gpu_usage_percent: 0 };
  let servers = [node], look = "fresh", rights = true, troubleSaid = "", troubleRowsNow = new Map(), currentView = "server", nodeShown = "";
  const allServers = () => servers, serverCalled = (name) => servers.find((one) => one.name === String(name).split(".")[0]), troubleLook = () => look, lookRow = (what) => (what === "fresh" ? null : { title: what });
  const stateText = (one) => one.state, uptimeText = () => "켜진 지 3일", rolesOf = () => "", conditionOf = (one) => ({ IDLE: "idle", DOWN: "down" }[one.state] || "unknown"), isTroubled = (one) => conditionOf(one) === "down", slurmMeans = () => "멈춤";
  const isOpen = (row) => !row.paused, troubleLine = (row, place) => `<${place}${row.id}${row.way ? " way" : ""}>`, SERVER_WAY = "서버 보기", oldValue = () => null, limitAt = (place) => (place === "gpu07:/scratch" ? 0 : 90), fullTone = (percent, tone, limit) => `${tone} ${limit}`, limitLook = (place) => ({ press: place }), formatBytes = (value) => `${value} B`, formatWhen = (value) => `at ${value / 1000}`;
  const bars = [], Charts = { stats: (_, items) => { tiles.splice(0, Infinity, ...items); }, bars: (_, items) => { bars.splice(0, Infinity, ...items); } }, drawLines = (host, options, series, _, source) => charts.push([host, options, series.map(({ key }) => key), source]);
  const lackOf = ({ away }) => (away ? "빠진 기록" : ""), serverSeconds = () => 1000000, can = () => rights, canOpen = () => rights, insideRows = () => [["멈춘 서비스", "a.service"]];
  const shortName = (name) => name.split(".")[0], plainText = String, troubleDetail = (text) => text, reportLasted = (seconds) => `${seconds}초`, REPORT_CHANGED = { kernel: "커널" }, REPORT_PARTS = { power: "전원 장치", other: "그 밖의 부품" }, reportFile = (...words) => words.join(" "), latestSummary = { site: { name: "Demo" } };
  const clashRows = (id, clash) => `clash ${clash[0].now.text}/${clash[0].mine.text}`, pressTrouble = () => opened.push("pressed"), openPause = (name) => opened.push(`pause ${name}`), openIncident = (name) => opened.push(`report ${name}`), openPartServer = (name) => opened.push(`parts ${name}`), showInRacks = (name) => opened.push(`rack ${name}`), forgetLogChoice = ({ host }) => opened.push(`log ${host}`);
  const openView = (view) => { currentView = view; nodeShown = ""; opened.push(view); }, showNode = (name) => { currentView = "server"; nodeShown = name; openServerPage(name); };
  const DATA = { name: "gpu07", model: "R760", serial: "SN7", versions: { kernel: "5.14", os: "" }, cores: 64, memory_mb: null, gpu_total: 2, gpu_model: "H100", gpus: [{ temp: 61 }, { temp: null }, { temp: 70 }], watts: null, inside: {}, note: null, may: true, warranty: { tag: "SN7", until: "2027-01-01", days: 5 }, place: "" };
  const PAST = { events: [], more: 0, since: null };
  const LINES = { start: 900, step: 100, count: 3 };
  let answers = { "/api/servers/gpu07": DATA, "/api/servers/gpu07/past?most=200": PAST };
  const apiGet = async (path) => {
    asked.push(path);
    const metric = /metric=(\\w+)/.exec(path)?.[1], answer = metric ? { metric, ...LINES, nodes: metric === "cpu" ? { gpu07: [1, null, 3] } : {} } : answers[path];
    if (!answer) throw new Error("없음");
    return JSON.parse(JSON.stringify(answer));
  };
  let post = async () => ({});
  const apiPost = async (path, body) => { asked.push([path, body]); return post(body); };
  const settle = () => new Promise((done) => setTimeout(done, 20)), tell = (value) => console.log(JSON.stringify(value));
  const press = (dataset, more = {}) => heard["serverPage click"]({ target: { closest: () => ({ dataset, closest: () => null, matches: () => false, ...more }) } });
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class ThePage(unittest.TestCase):
    def run_page(self, commands: str):
        done = subprocess.run(["node", "-"], input="\n".join([PAGE, SERVER, f"(async () => {{ {commands} }})();"]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_what_nobody_measured_is_not_there(self):
        name, model, top, facts, tiles, charts, note, asked = self.run_page("""
          showNode("gpu07"); await settle();
          tell([shown.serverName, shown.serverModel, shown.serverTop, shown.serverAbout, tiles.map(({ label, value, text }) => [label, value, value === null ? text : ""]), charts.at(-1), shown.serverGraphNote, asked]);
        """)
        self.assertEqual((name, model), ("계산 7", "R760 · gpu07"))
        self.assertEqual(top, "[ok|확인할 것이 없습니다|IDLE · 켜진 지 3일|]")
        self.assertEqual(re.findall(r"<dt>(.*?)</dt><dd>(.*?)</dd>", facts), [("모델", "R760"), ("일련번호", "SN7"), ("보증 끝", "2027-01-01 (5일 남음)"), ("커널", "5.14"), ("CPU", "64 코어"), ("GPU", "H100 × 2"), ("멈춘 서비스", "a.service")])
        self.assertEqual(tiles, [["CPU 사용률", 12, ""], ["메모리 사용률", None, "모름"], ["GPU 사용률", 0, ""], ["GPU 온도", 70, ""]])
        self.assertEqual((charts[0], charts[2], charts[3]["series"]["cpu"]), ("#serverGraph-use", ["cpu"], [1, None, 3]))
        self.assertIn("/api/history/nodes?metric=gpu_temp&range=24h&server=gpu07", asked)
        self.assertEqual(note, "색칠한 자리는 문제가 있던 때입니다.")

    def test_every_disk_with_its_own_limit(self):
        none, tones, lines = self.run_page("""
          showNode("gpu07"); await settle(); const none = parts.serverSpaces.hidden, space = { percent: 95, free_bytes: 1, total_bytes: 5 };
          node.spaces = [{ ...space, folder: "/", place: "gpu07:/" }, { ...space, folder: "/scratch", place: "gpu07:/scratch" }, { ...space, folder: "/home", place: "share nfs1:/home", shared: true }];
          drawServerPage(); tell([none, tiles.filter(({ key }) => key.startsWith("space")).map(({ color }) => color), bars.map(({ name, note, press }) => [name, note, press])]);
        """)
        self.assertEqual((none, tones), (True, ["disk 90", "disk 0"]))
        self.assertEqual(lines, [["/", "4 B / 5 B", "gpu07:/"], ["/scratch", "4 B / 5 B", "gpu07:/scratch"], ["함께 쓰는 저장소 /home", "4 B / 5 B", "share nfs1:/home"]])

    def test_only_its_own_problems_and_no_way_to_where_one_is(self):
        lines, top, unknown, away = self.run_page("""
          const rows = [
            { id: "a", server: "gpu07.cluster", level: "bad", way: ["서버 보기"] }, { id: "b", server: "gpu08", level: "bad" }, { id: "c", server: "", servers: ["gpu01", "gpu07"], level: "warn", way: ["노드에서 보기"] },
            { id: "d", server: "gpu07", level: "bad", paused: true, way: ["랙에서 보기"] }, { id: "e", level: "warn" }];
          troubleRowsNow = new Map(rows.map((row) => [row.id, row]));
          showNode("gpu07"); const seen = [shown.serverTroubles, shown.serverTop];
          troubleRowsNow = new Map(); look = "old"; drawServerPage(); seen.push(shown.serverTop);
          answers = {}; await loadServerPage(); seen.push(shown.serverTop); tell(seen);
        """)
        self.assertEqual(lines, "<server a><server c way><server d way>")
        self.assertTrue(top.startswith("[bad|확인할 것이 2개 있습니다|"), top)
        self.assertEqual(unknown, "[unknown|지금 상태를 알 수 없습니다|old|]")
        self.assertTrue(away.endswith("|없음]"), away)

    def test_what_happened(self):
        events, more, bands, asked = self.run_page("""
          answers["/api/servers/gpu07/past?most=200"] = { since: 5, more: 7, events: [
            { what: "started", time: 9000, clean: "yes" }, { what: "part", time: 8000, kind: "power", name: "PSU 2", model: "P", serial: "S2", before: "S1", before_model: "P" }, { what: "part", time: 7500, kind: "memory", name: "A1", model: "", serial: "M2", before: "", before_model: "" },
            { what: "disk", time: 7000, way: "replaced", slot: 3, name: "box", model: "D", serial: "S9", before: "S8" }, { what: "changed", time: 6000, changes: [{ what: "kernel", before: "5.1", after: "5.2" }] },
            { what: "trouble", time: 950, ended: 1050, title: "계산 7 <꺼짐>", detail: "왜", urgent: true, report: "0123456789ab", cause: "a <fan>", done: "" }, { what: "trouble", time: 940, ended: null, title: "느림", detail: "", urgent: false, report: "", planned: true },
            { what: "work", time: 930, ended: 990, name: "펌웨어", why: "", by: "kim" }, { what: "work", time: 920, ended: null, name: "", why: "부품을 기다림", by: "" }] };
          showNode("gpu07"); await settle(); const seen = [shown.serverEvents, [element("serverMore").hidden, shown.serverMore], charts.at(-1)[1].bands];
          answers["/api/servers/gpu07/past?most=400"] = { ...PAST }; heard["serverMore click"](); await settle(); tell([...seen, [asked.at(-1), element("serverMore").hidden]]);
        """)
        self.assertEqual(re.findall(r"<strong>(.*?)</strong>(?:<small>(.*?)</small></div>)?", events), [
            ("서버가 켜졌습니다", "정상으로 껐다 켬"), ("전원 장치 교체: PSU 2", "P (S1) → P (S2)"), ("그 밖의 부품 교체: A1", "M2"), ("디스크 교체: 슬롯 3", "box · S8 → D (S9)"), ("바뀐 것: 커널", "5.1 → 5.2"),
            ("계산 7 &lt;꺼짐>", "100초 · 왜</small><small>원인: a &lt;fan>"), ("느림", "아직 이어지고 있습니다 · 계획된 작업 중에 생김"), ("계획된 작업: 펌웨어", "60초 · kim"), ("알림 멈춤", "아직 이어지고 있습니다 · 부품을 기다림"),
        ])
        self.assertEqual(more, [False, "7개 더 보기"])
        self.assertEqual([(band["from"], band["to"], band["urgent"]) for band in bands], [(950, 1050, True), (940, 1000000, False)])
        self.assertEqual(asked, ["/api/servers/gpu07/past?most=400", True])

    def test_two_people_write_a_note(self):
        first, clash, chosen, sent, done = self.run_page("""
          showNode("gpu07"); await settle(); press({}, { matches: () => true }); const seen = [[element("serverNoteForm").hidden, opened.at(-1)]];
          element("serverNoteText").value = "mine"; heard["serverNoteForm input"]();
          post = async () => { throw Object.assign(new Error("x"), { answer: { clash: [{ at: [], now: { text: "theirs" }, mine: { text: "mine" } }], now: { note: { text: "theirs" } }, detail: "둘이 바꿨습니다" } }); };
          await saveServerNote(); seen.push([shown.serverNoteClash, shown.serverNoteSays, element("serverNoteText").value]);
          heard["serverNoteForm change"]({ target: { dataset: { clash: "0" }, value: "now" } }); const theirs = element("serverNoteText").value; heard["serverNoteForm change"]({ target: { dataset: { clash: "0" }, value: "mine" } });
          seen.push([theirs, element("serverNoteText").value]);
          post = async (body) => ({ note: { text: body.text, by: "kim", time: 5 } }); await saveServerNote(); seen.push(asked.at(-1)[1]); tell([...seen, [shown.serverNoteShown, element("serverNoteForm").hidden]]);
        """)
        self.assertEqual(first, [False, "focus serverNoteText"])
        self.assertEqual(clash, ["clash theirs/mine", "둘이 바꿨습니다", "mine"])
        self.assertEqual((chosen, sent), (["theirs", "mine"], {"name": "gpu07", "text": "mine", "before": {"text": "theirs"}}))
        self.assertIn('<p class="server-note">mine</p><small>kim · at 5</small>', done[0])
        self.assertTrue(done[1])

    def test_a_note_waits_while_somebody_looks_at_another_server(self):
        kept, other, back, sent, late, closing = self.run_page("""
          const type = (text) => { element("serverNoteText").value = text; heard["serverNoteForm input"](); }, see = () => [element("serverNoteForm").hidden, element("serverNoteText").value];
          const leaves = () => { let free = true; heard.beforeunload({ preventDefault: () => { free = false; } }); return free; };
          servers.push({ ...node, name: "gpu08" }); answers["/api/servers/gpu08"] = { ...DATA, name: "gpu08" }; const closing = [leaves()];
          showNode("gpu07"); await settle(); press({}, { matches: () => true }); closing.push(leaves()); type("two\\nlines"); closing.push(leaves());
          showNode("gpu08"); await settle(); const seen = [see()]; press({}, { matches: () => true }); type("of eight"); seen.push(see());
          showNode("gpu07"); await settle(); seen.push(see());
          let answer; post = () => new Promise((_, no) => { answer = no; }); const saving = saveServerNote(); seen.push(asked.at(-1)[1]);
          showNode("gpu08"); await settle(); answer(Object.assign(new Error("x"), { answer: { clash: [{ at: [], now: { text: "theirs" }, mine: {} }], now: { note: { text: "theirs" } }, detail: "" } })); await saving;
          showNode("gpu07"); heard["serverNoteForm change"]({ target: { dataset: { clash: "0" }, value: "mine" } }); seen.push(see());
          heard["serverNoteCancel click"](); showNode("gpu08"); heard["serverNoteCancel click"](); closing.push(leaves()); tell([...seen, closing]);
        """)
        self.assertEqual((kept, other, back), ([True, ""], [False, "of eight"], [False, "two\nlines"]))
        self.assertEqual((sent, late), ({"name": "gpu07", "text": "two\nlines", "before": {"text": ""}}, [False, "two\nlines"]), "and never the text of another server")
        self.assertEqual(closing, [True, True, False, True])

    def test_an_answer_that_comes_after_somebody_went_on(self):
        self.assertEqual(self.run_page("""
          showNode("gpu07"); servers.push({ ...node, name: "gpu08" }); answers["/api/servers/gpu08"] = { ...DATA, name: "gpu08", model: "other" }; showNode("gpu08"); await settle(); const seen = [shown.serverModel];
          openView("nodes"); const before = asked.length; await loadServerPage(); seen.push(asked.length - before);
          resetServerPage(); currentView = "server"; drawServerPage(); await loadServerPage(); seen.push(asked.length - before); tell(seen);
        """), ["other", 0, 0])

    def test_the_ways_on(self):
        self.assertEqual(self.run_page("""
          showNode("gpu07"); for (const way of ["parts", "rack", "log"]) { showNode("gpu07"); press({ serverWay: way }); }
          showNode("gpu07"); press({ serverReport: "0123456789ab" }); press({ pause: "gpu07" }, { closest: () => ({}) }); tell(opened);
        """), ["hardware", "parts gpu07", "hardware", "rack gpu07", "log gpu07", "logs", "report 0123456789ab", "troubles", "pause gpu07"])

    def test_on_paper_it_has_a_name(self):
        self.assertEqual(self.run_page("""
          showNode("gpu07"); heard.beforeprint(); const name = document.title; heard.afterprint(); currentView = "nodes"; heard.beforeprint(); tell([name, document.title, shown.serverPrinted.startsWith("Demo · ")]);
        """), ["서버 이력서 계산 7 1970-01-12", "D-aquila", True])

    def test_lines_that_began_a_step_apart(self):
        self.assertEqual(self.run_page("""
          tell(linesTogether([["cpu", { start: 100, step: 10, count: 3 }, [1, 2, 3]], ["memory", { start: 110, step: 10, count: 3 }, [5, 6, 7]], ["gpu", { start: 100, step: 60, count: 3 }, [9, 9, 9]], ["power", { start: 100, step: 10, count: 3 }, undefined]]).series);
        """), {"cpu": [1, 2, 3], "memory": [None, 5, 6]})


class Ways(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_a_server_with_the_same_beginning_is_another_one(self):
        called = re.search(r"^function serverCalled\(.*?^\}", TROUBLES, re.M | re.S).group(0)
        done = subprocess.run(["node", "-"], input=called + """
          const shortName = (name) => String(name).split(".")[0], allServers = () => [{ name: "n1.a", addr: "10.0.0.1" }, { name: "n1.b" }, { name: "n2", hostname: "host2.lab" }];
          console.log(JSON.stringify(["n1.a", "n1.b", "host2", "N2.lab", "n3", ""].map((name) => serverCalled(name)?.name ?? null)));
        """, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.stderr, json.loads(done.stdout)), ("", ["n1.a", "n1.b", "n2", "n2", None, None]))

    def test_every_list_leads_to_the_page(self):
        self.assertRegex(DASHBOARDS, r'function showNode\(name\) \{\n  if \(isScreen\(\)\) return undefined;\n  if \(can\("ops\.view"\)\) \{\n    openView\("server"\);')
        self.assertIn("showNode(server.name)", re.search(r"^function toServer\(.*?^\}", TROUBLES, re.M | re.S).group(0))
        for name, sign in (("racks.js", "data-whole-server"), ("parts.js", "data-part-whole"), ("logs.js", "data-log-server"), ("find.js", "showNode(server.name)"), ("app.js", "showNode(card.dataset.node)")):
            self.assertIn(sign, (ROOT / name).read_text(encoding="utf-8"), name)

    def test_nobody_chooses_a_part_of_the_time_there(self):
        """That would change the time of the other screens."""
        self.assertEqual(CHARTS.count("this.options.still"), 2)
        self.assertIn("still: true", SERVER)

    def test_every_place_is_in_the_page(self):
        for name in set(re.findall(r'(?:element|put)\("(server\w+)"|setText\("#(server\w+)"', SERVER)):
            self.assertIn(f'id="{next(filter(None, name))}"', INDEX)


if __name__ == "__main__":
    unittest.main()
