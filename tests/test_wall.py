"""The live picture as large as the screen. Nobody stands at a television with a mouse, so it has to say by itself what is wrong and when nothing comes any more."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WALL, TOGETHER, APP, DASHBOARDS, TROUBLES, INDEX, STYLES = ((ROOT / name).read_text(encoding="utf-8") for name in ("wall.js", "together.js", "app.js", "dashboards.js", "troubles.js", "index.html", "styles.css"))

# What the file needs of the rest of the page, and a clock that the test moves.
PAGE = """
  let clock = Date.parse("2026-12-27T13:02:00Z"); Date.now = () => clock;
  const LOCALE = "ko-KR"; let currentView = "overview", arrived = 0, serverAnswers = true, serverAhead = 0, drawn = 0, whole = 0;
  let troubleSum = { level: "ok", title: "모두 정상입니다", detail: "문제가 없습니다." }, troubleRowsNow = new Map();
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const heard = {}, later = [], shown = {};
  const listen = (name, then) => { (heard[name] ||= []).push(then); };
  const classes = new Set();
  const classList = { add: (...names) => names.forEach((name) => classes.add(name)), remove: (...names) => names.forEach((name) => classes.delete(name)), toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) };
  const parts = {};
  const element = (id) => (parts[id] ||= { id, dataset: {}, addEventListener: (name, then) => listen(`${id} ${name}`, then) });
  globalThis.window = { location: { hash: "", pathname: "/", search: "" }, history: { replaceState: (_, __, address) => { window.location.hash = address.startsWith("#") ? address : ""; } } };
  globalThis.document = { body: { classList }, hidden: false, fullscreenElement: null, addEventListener: listen, querySelector: () => null, exitFullscreen: async () => { document.fullscreenElement = null; },
    documentElement: { requestFullscreen: async () => { whole += 1; document.fullscreenElement = document.documentElement; } } };
  Object.defineProperty(globalThis, "navigator", { value: {}, configurable: true });
  globalThis.setInterval = () => 1; globalThis.clearInterval = () => {}; globalThis.setTimeout = (then) => later.push(then); globalThis.clearTimeout = () => {};
  const setText = (id, text) => { shown[id.slice(1)] = text; }, put = (id, html) => { shown[id] = html; };
  let past = false; const backToNow = () => { past = false; };
  let onTelevision = false, parted = 0; const isScreen = () => onTelevision, disconnectScreen = () => { parted += 1; };
  const setNaming = () => {}, drawInPieces = () => { drawn += 1; }, openView = (view) => { currentView = view; if (view !== "overview") closeWall(); };
  const serverSeconds = () => clock / 1000, formatClock = (value) => new Date(value).toISOString().slice(11, 16);
  const escapeHtml = (text) => String(text).replaceAll("<", "&lt;"), isOpen = (row) => !row.paused && ["bad", "warn"].includes(row.level), whenTrouble = (row) => row.since || "";
  const tellAddress = (instead) => { window.location.hash = wall.open ? "#wall" : `#${currentView}`; };
  const press = (name, about = {}) => (heard[name] || []).forEach((then) => then(about));
  const tell = (value) => console.log(JSON.stringify(value));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class OnTheWall(unittest.TestCase):
    def run_page(self, commands: str):
        done = subprocess.run(["node", "-"], input="\n".join([PAGE, TOGETHER, WALL, commands]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_a_press_opens_it_and_escape_or_another_press_ends_it(self):
        self.assertEqual(self.run_page("""
          const seen = [], look = () => seen.push([[...classes].join(" "), window.location.hash, parts.wallButton.textContent, !!document.fullscreenElement]);
          press("wallButton click"); look(); later.pop()(); look(); press("pointermove"); look();
          press("wallButton click"); look();
          press("wallButton click"); document.fullscreenElement = null; press("fullscreenchange"); look();
          openWall(false); look(); press("keydown", { key: "Escape" }); look(); tell(seen);
        """), [
            ["wall", "#wall", "원래 크기로", True], ["wall wall-still", "#wall", "원래 크기로", True], ["wall", "#wall", "원래 크기로", True],
            ["", "#overview", "크게 보기", False], ["", "#overview", "크게 보기", False], ["wall", "#wall", "원래 크기로", False], ["", "#overview", "크게 보기", False]])

    def test_its_address_opens_it_and_another_screen_ends_it(self):
        """The page loads itself again after an update, and nobody is there to press the button again. The browser would refuse the whole screen without a press."""
        self.assertEqual(self.run_page("""
          currentView = "nodes"; openWall(false);
          const after = [wall.open, currentView, whole]; openView("logs"); tell([after, wall.open, window.location.hash]);
        """), [[True, "overview", 0], False, "#logs"])

    def test_a_television_stays_there(self):
        """Nobody could bring it back: its key opens nothing else."""
        self.assertEqual(self.run_page("""
          onTelevision = true; openWall(false); later.pop()(); const still = classes.has("wall-still");
          press("keydown", { key: "Escape" }); press("fullscreenchange"); closeWall(); const shows = !classes.has("wall-still");
          press("wallButton click"); tell([wall.open, still, shows, parts.wallButton.textContent, parted]);
        """), [True, True, True, "TV 연결 끊기", 1])

    def test_it_never_shows_the_past(self):
        self.assertEqual(self.run_page("past = true; openWall(true); tell([wall.open, past]);"), [True, False])

    def test_what_is_wrong_stands_there_and_never_too_much_of_it(self):
        shown = self.run_page("""
          openWall(false); const fine = { ...shown };
          troubleSum = { level: "bad", title: "지금 확인해야 할 것이 있습니다", detail: "a, b" };
          troubleRowsNow = new Map([["p", { level: "bad", title: "paused", paused: true }], ...Array.from({ length: 7 }, (_, n) => [n, { level: n ? "warn" : "bad", title: `<b>n${n}`, since: "3분 전부터", takenBy: n ? "" : "kim", detail: "꺼짐" }])]);
          drawWall(); tell([fine, shown, parts.wallBoard.dataset.level]);
        """)
        fine, wrong, level = shown
        self.assertEqual((fine["wallState"], fine["wallText"], fine["wallRows"], level), ("모두 정상입니다", "문제가 없습니다.", "", "bad"))
        self.assertEqual((wrong["wallState"], wrong["wallText"], wrong["wallRows"].count("<li"), wrong["wallRows"].count("paused")), ("지금 확인해야 할 것이 있습니다", "", 6, 0))
        self.assertIn('<li class="bad"><span></span><strong>&lt;b>n0</strong><small>3분 전부터 · kim 님이 보는 중 · 꺼짐</small></li>', wrong["wallRows"])
        self.assertTrue(wrong["wallRows"].endswith('<li class="more">외 2건</li>'))

    def test_a_picture_that_gets_no_values_says_since_when(self):
        self.assertEqual(self.run_page("""
          const seen = [], look = () => { drawWallClock(); seen.push([classes.has("wall-old"), shown.wallLate]); };
          openWall(false); clock += 50000; drawWall(); look(); serverAnswers = false; clock += 55000; drawWall(); look(); clock += 10000; drawWall(); look();
          serverAnswers = true; drawWall(); look(); tell(seen);
        """), [[False, ""], [False, ""], [True, "13:02부터 새 값이 오지 않습니다"], [False, ""]])


class InThePage(unittest.TestCase):
    def test_it_is_called_where_things_change(self):
        self.assertIn('if (view !== "overview") closeWall();', APP)
        self.assertRegex(re.search(r"^function drawTroubles\(\).*?^}", TROUBLES, re.M | re.S).group(0), r"drawWall\(\);\n}$")
        self.assertIn('wall.open ? "#wallNumbers" : "#overviewStats"', DASHBOARDS)
        self.assertLess(INDEX.index("./troubles.js"), INDEX.index("./wall.js"))
        self.assertLess(INDEX.index("./wall.js"), INDEX.index("./app.js"))

    def test_who_has_to_sign_in_again_can_see_where(self):
        self.assertIn("body.wall #appShell:not(.locked) .hero {", STYLES)


if __name__ == "__main__":
    unittest.main()
