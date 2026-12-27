"""What the page makes of the limit that one storage has of its own: colours, words, the small window and the list of the settings."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
script = lambda name: (ROOT / name).read_text(encoding="utf-8")  # noqa: E731
taken = lambda name, start: re.search(rf"^{re.escape(start)}.*$", script(name), re.M).group(0)  # noqa: E731
TAKEN = "\n".join([taken("troubles.js", f"const {name} =") for name in ("storageLimit", "ownLimit", "limitAt")] + [taken("dashboards.js", f"const {name} =") for name in ("fullLevels", "fullTone")] + [taken("clusters.js", f"const {name} =") for name in ("fullestFirst", "storageText")])

# What the files need of the rest of the page.
PAGE = """
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const TONE = { idle: "idle", warn: "warn", down: "down", other: "other" }, escapeHtml = String, shownName = (name) => ({ n1: "계산 1" })[name] || name, whenFull = (days) => (days === null ? "" : `${days}일 뒤`);
  const boxes = {}, heard = {}, shown = {}, asked = [], done = [];
  const element = (id) => (boxes[id] ||= { id, value: "", hidden: false, disabled: false, addEventListener: (name, then) => { heard[`${id} ${name}`] = then; }, querySelector: (text) => {
    if (text.endsWith(":checked")) return { value: boxes.chosen };
    return { set checked(_) { boxes.chosen = /value="(.*?)"/.exec(text)[1]; } };
  }, showModal: () => done.push("open"), close: () => done.push("closed") });
  globalThis.document = { addEventListener: (name, then) => { heard[name] = then; } };
  const setText = (id, text) => { shown[id.slice(1)] = text; }, careRow = ({ tone, title, detail }) => `[${tone}|${title}|${detail}]`, can = () => rights, formatBytes = String, Charts = { share: (value) => `${value}%` };
  let rights = true, troubleTurn = 0, answer = async () => ({ problems: [] });
  let troubleAnswer = { limits: { storage: 90, places: { "/scratch": 95, "n1:/var": 0 } }, own_limits: [{ place: "/scratch", limit: 95, gone: false }, { place: "n1:/var", limit: 0, gone: true }] };
  const apiPost = async (path, body) => { asked.push([path, body]); return answer(); }, careFor = async (path, body) => { asked.push([path, body]); return true; };
  const keepTroubles = (now) => done.push("kept"), drawDashboard = () => done.push("drawn"), drawTroubles = () => done.push("listed"), tell = (value) => console.log(JSON.stringify(value));
  const press = (place) => heard.click({ target: { closest: () => ({ dataset: { limit: place } }) } }), save = () => heard["limitForm submit"]({ preventDefault: () => {} });
"""


class OneFunctionTests(unittest.TestCase):
    def test_nobody_asks_for_the_limit_of_all_beside_it(self):
        """Whoever compares with the one for all would say something else than the alarm of that place."""
        for file in sorted(ROOT.glob("*.js")):
            asks = [line for line in file.read_text(encoding="utf-8").splitlines() if re.search(r"\bstorageLimit\b|\blimits\??\.storage\b", line) and not line.startswith(("const storageLimit =", "const limitAt =", "const fullTone ="))]
            self.assertEqual(len(asks), 2 if file.name == "limits.js" else 0, (file.name, asks))


@unittest.skipUnless(shutil.which("node"), "needs node")
class ThePage(unittest.TestCase):
    def run_page(self, commands: str):
        done = subprocess.run(["node", "-"], input="\n".join([PAGE, TAKEN, script("limits.js"), f"(async () => {{ {commands} }})();"]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_colour_words_and_button_of_a_place(self):
        found, other, unknown = self.run_page("""
          const seen = [["/home", 92], ["/scratch", 92], ["/scratch", 84], ["/scratch", 96], ["n1:/var", 99]].map(([place, percent]) => limitLook(place, place, percent, 7)).map(({ color, more, press }) => [color, more, press.data.limit]);
          rights = false; const none = limitLook("/home", "/home", 3, null); troubleAnswer = null; tell([seen, none, fullTone(91)]);
        """)
        self.assertEqual(found, [
            ["down", "7일 뒤", "/home"], ["warn", "95%부터 장애로 봅니다 · 7일 뒤", "/scratch"], ["idle", "95%부터 장애로 봅니다 · 7일 뒤", "/scratch"], ["down", "95%부터 장애로 봅니다 · 7일 뒤", "/scratch"],
            ["other", "가득 차도 알리지 않습니다", "n1:/var"],
        ])
        self.assertEqual((other, unknown), ({"color": "idle", "more": "", "press": None}, "down"))

    def test_the_names_of_places(self):
        self.assertEqual(self.run_page(r"""tell(["/home", "n1:/var", "share nfs1:/data", "C:\\", "win1:D:\\"].map(placeCalled));"""), ["/home", "계산 1 /var", "nfs1:/data", "C:\\", "win1 D:\\"])

    def test_the_window(self):
        first, chosen, posted, said, done = self.run_page("""
          press("/scratch"); const first = [boxes.chosen, boxes.limitPercent.value, boxes.limitOwn.hidden, shown.limitForAll];
          press("n1:/var"); const chosen = [boxes.chosen]; press("/home"); chosen.push(boxes.chosen, boxes.limitPercent.value, boxes.limitOwn.hidden);
          boxes.chosen = "own"; boxes.limitPercent.value = ""; await save(); const said = [shown.limitSays, asked.length];
          boxes.limitPercent.value = "97"; answer = async () => { throw Object.assign(new Error("다름"), { answer: { clash: [{}], now: { limit: 0 } } }); }; await save(); said.push(shown.limitSays);
          boxes.chosen = "never"; answer = async () => ({}); done.length = 0; await save(); tell([first, chosen, asked, said, done]);
        """)
        self.assertEqual((first, chosen), (["own", 95, False, "다른 곳과 같게 (90%)"], ["never", "all", 90, True]))
        self.assertEqual(said, ["몇 %부터 알릴지 숫자로 적으세요.", 0, "그사이에 다른 사람이 바꿨습니다: 가득 차도 알리지 않습니다. 저장을 다시 누르면 고른 대로 바꿉니다."])
        self.assertEqual(posted, [["/api/storage/limit", {"place": "/home", "limit": 97, "before": {"limit": None}}], ["/api/storage/limit", {"place": "/home", "limit": 0, "before": {"limit": 0}}]])
        self.assertEqual(done, ["kept", "closed", "drawn", "listed"])

    def test_the_list_of_the_settings(self):
        rows, posted, none = self.run_page("""
          const rows = ownLimitRows(); await heard["ownLimits click"]({ target: { closest: () => ({ dataset: { limitBack: "n1:/var" } }) } });
          troubleAnswer.own_limits = [{ place: "share nas01:/home", limit: 0, gone: false, now: "nas01:/home" }]; const moved = ownLimitRows();
          troubleAnswer.own_limits = []; tell([rows + moved, asked, ownLimitRows()]);
        """)
        self.assertIn("[off|nas01:/home|지금은 nas01 /home의 기준을 따르므로 이 기준은 쓰이지 않습니다]", rows)
        self.assertIn("[ok|/scratch|95%부터 장애로 봅니다][off|계산 1 /var|가득 차도 알리지 않습니다 · 지금은 보이지 않는 저장 공간입니다]", rows)
        self.assertEqual((posted, none), ([["/api/storage/limit", {"place": "n1:/var", "limit": None, "before": {"limit": 0}}]], ""))

    def test_the_report(self):
        """Of a storage that nobody wants to hear about it says how full it is, and no warning."""
        report = re.search(r"^function reportStorage\(.*?^}", script("report.js"), re.M | re.S).group(0)
        usual, quiet, own = self.run_page(report + """
          const isKnown = (value) => value !== null && value !== undefined, reportPercent = (value) => `${value}%`, at = String, reportSay = (...texts) => texts.filter(Boolean).join(" "), reportDate = String, reportSays = String;
          const reportPart = (title, body, note) => `${body}|${note}`, reportTable = (columns, rows) => rows.map((row) => /report-level (\\w*)/.exec(columns[4][1](row))[1]).join(), reportBytes = String, reportLines = () => "", reportFacts = () => "", reportWorn = () => "", reportPools = () => "", reportNumber = String;
          const row = (place, percent, limit, full_in) => ({ place, percent, limit, full_in, full_day: "D", per_day: 1, days: [], gone: false });
          const tellOf = (...places) => reportStorage({ storage: { limit: 90, places, disks: {}, events: [] } }).trim().split("\\n")[0].trim() + "/" + /([a-z,]*)\\|(.*)/.exec(reportStorage({ storage: { limit: 90, places, disks: {}, events: [] } })).slice(1).join("/");
          tell([tellOf(row("/a", 80, 90, null), row("/b", 10, 90, null)), tellOf(row("/a", 97, 0, 5), row("/b", 86, 90, null)), tellOf(row("/a", 92, 95, 9), row("/b", 91, 90, null))]);
        """)
        self.assertEqual(usual, "가장 많이 찬 곳은 /a (80%)입니다. 지금 속도로는 3년 안에 가득 차는 곳이 없습니다./,/장애 알림에 정한 한계는 90%입니다.")
        self.assertEqual(quiet, "가장 많이 찬 곳은 /a (97%)입니다./,warn/장애 알림에 정한 한계는 90%입니다. 따로 정한 곳: /a (알리지 않음)")
        self.assertEqual(own, "가장 많이 찬 곳은 /a (92%)입니다. 이 속도로 늘면 /a 공간이 가장 먼저, D쯤 가득 찹니다./warn,bad/장애 알림에 정한 한계는 90%입니다. 따로 정한 곳: /a (95%)")

    def test_the_storage_of_another_cluster(self):
        order, text = self.run_page("""
          const storage = [{ name: "a", percent: 99, limit: 0 }, { name: "b", percent: 50 }, { name: "c", percent: 70, limit: 95 }];
          tell([fullestFirst(storage).map(({ name }) => name), storageText(storage[0])]);
        """)
        self.assertEqual((order, text), (["c", "b", "a"], "a · 99% · 가득 차도 알리지 않습니다"))


if __name__ == "__main__":
    unittest.main()
