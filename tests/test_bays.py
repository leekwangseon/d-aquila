"""The bays for the disks of a box. Whoever is misled by the picture pulls the wrong disk out of a server that runs."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import unittest
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
BAYS, SCENE, CHARTS = ((ROOT / name).read_text(encoding="utf-8") for name in ("bays.js", "hardware3d.js", "charts.js"))
LOOKS = json.loads(re.search(r"^const BAY_LOOKS = (.+);$", SCENE, re.M).group(1))

# Bays of all kinds, wide and high in pixels of the page, as they are when the page opens: one rack on a large screen and on a phone.
NEAR = ((27.2, 3.2), (27.6, 5.4), (8.7, 6.5), (4.3, 10.3), (7.3, 6.9), (7.3, 4.0), (19.5, 2.3), (6.2, 4.6), (3.1, 7.4), (5.2, 4.9), (5.2, 2.9))
THIN = ((27.6, 2.0), (19.7, 1.4))
# The same ones in a hall of 24 racks.
FAR = ((9.9, 1.1), (10.0, 0.6), (1.5, 3.4), (2.7, 2.3), (2.7, 1.3))
# Dots of the picture in a pixel of the page: on two kinds of slow computers, on most screens, and on a phone.
SHARP = (0.6, 0.8, 1, 2)

Pair = namedtuple("Pair", "x y")


def smoothstep(low: float, high: float, value: float) -> float:
    share = min(max((value - low) / (high - low), 0.0), 1.0)
    return share * share * (3 - 2 * share)


WORDS = {
    "max": lambda one, other: Pair(*map(max, one, other)) if isinstance(one, Pair) else max(one, other),
    "mix": lambda low, high, share: low + (high - low) * share,
    "vec2": lambda both: Pair(both, both),
    "smoothstep": smoothstep,
    "sqrt": math.sqrt,
}


def in_python(text: str) -> str:
    """A line of arithmetic from the shader, written the way Python wants it."""
    question, _, answers = text.partition(" ? ")
    if not answers:
        return text.replace("||", "or")
    yes, _, no = answers.partition(" : ")
    return f"({in_python(yes)} if {in_python(question)} else {in_python(no)})"


class Sight(unittest.TestCase):
    """How large and how bright a disk is drawn. The graphics card does it, but its lines are worked out here."""

    def draw(self, wide: float, high: float, state: str = "failed", sharp: float = 1) -> SimpleNamespace:
        lines = re.search(r"/ pixels;\n(.*?)\n    vec2 at = ", SCENE, re.S).group(1)
        known = {**WORDS, "place": SimpleNamespace(z=wide, w=high, zw=Pair(wide, high)), "look": SimpleNamespace(x=LOOKS.index(state)), "dot_": 1 / sharp, "sharp": sharp}
        for name, value in re.findall(r"^ *(?:\w+ )?(\w+) = (.+);$", lines, re.M):
            known[name] = eval(in_python(value), {}, known)
        return SimpleNamespace(**known)

    def test_a_broken_disk_does_not_cover_the_healthy_ones_beside_it(self):
        for sharp in SHARP:
            for bay in NEAR:
                with self.subTest(bay=bay, sharp=sharp):
                    self.assertEqual(self.draw(*bay, sharp=sharp).size, bay)
            for wide, high in THIN:  # A line of less than a dot would come and go, so these get a little higher.
                with self.subTest(bay=(wide, high), sharp=sharp):
                    drawn = self.draw(wide, high, sharp=sharp).size
                    self.assertEqual(drawn.x, wide)
                    self.assertTrue(1 <= drawn.y * sharp and drawn.y < 2 * high, drawn)

    def test_a_long_bay_has_no_larger_halo_than_a_short_one(self):
        def halo(wide, high, sharp):  # All the light that is added to the colour of the bay itself.
            drawn = self.draw(wide, high, sharp=sharp)
            return (drawn.vGlow - 1) * drawn.size.x * drawn.size.y

        for sharp in SHARP:
            with self.subTest(sharp=sharp):
                self.assertAlmostEqual(halo(27.2, 3.2, sharp), halo(6.8, 3.2, sharp))
                self.assertAlmostEqual(halo(27.2, 3.2, sharp), halo(3.2, 27.2, sharp))

    def test_a_broken_disk_is_found_from_afar(self):
        for sharp in SHARP:
            for bay in FAR:
                with self.subTest(bay=bay, sharp=sharp):
                    broken, rebuilt, warned = (self.draw(*bay, state=state, sharp=sharp) for state in ("failed", "rebuild", "warn"))
                    self.assertGreater(min(broken.size), 2.5)
                    self.assertGreater(broken.vGlow, 3)
                    self.assertEqual(rebuilt.size, warned.size)
                    self.assertTrue(min(bay) <= min(rebuilt.size) < min(broken.size), rebuilt.size)

    def test_all_others_are_drawn_as_large_as_they_are(self):
        for state in set(LOOKS) - {"failed", "rebuild", "warn"}:
            for bay in NEAR + THIN + FAR:
                self.assertEqual(self.draw(*bay, state=state).size, bay, state)


# A page with nothing on it but the tooltip, as far as the bays need one.
PAGE = """
class Element {
  className = ""; textContent = ""; children = []; dataset = {}; known = {}; heard = {}; style = { setProperty() {} };
  classList = Object.assign(new Set(), { remove(name) { this.delete(name); }, toggle(name, on) { if (on) this.add(name); else this.delete(name); } });
  append(...more) { this.children.push(...more); }
  replaceChildren(...more) { this.children = more; }
  contains(other) { return this === other || this.children.some((child) => child.contains(other)); }
  closest() { return this; }
  getAttribute(name) { return this.known[name] ?? null; }
  setAttribute(name, value) { this.known[name] = value; }
  addEventListener(name, act) { this.heard[name] = act; }
  getBoundingClientRect() { return { right: 0, top: 0, width: 0, height: 0 }; }
}
const window = { innerWidth: 1000, innerHeight: 1000 };
const document = {
  elementFromPoint: () => null,
  body: new Element(), createElement: () => new Element(), addEventListener() {},
  querySelector(what) { const [tip] = this.body.children; return tip && (tip.classList.has("shown") || !what.includes("shown")) ? tip.children[0] : null; }
};
const [TONE, LOCALE] = [{}, "ko-KR"];
const t = (text, ...values) => (typeof text === "string" ? text : String.raw({ raw: text }, ...values));
let tip = null;
"""
HELPERS = """
const textOf = (item) => [item.textContent, ...item.children.map(textOf)].filter(Boolean).join(" ");
const tooltip = () => { const [open] = document.body.children; return open?.classList.has("shown") ? textOf(open) : ""; };
const box = (groups, count, changes = {}, sure = true) => ({ name: "shelf01", shape: { groups, sure }, slots: Array.from({ length: count }, (_, slot) => ({ slot, state: "ok", ...changes[slot] })) });
const tell = (value) => console.log(JSON.stringify(value));
"""


def part(text: str, name: str) -> str:
    """One function out of a file that needs a whole browser."""
    return re.search(rf"^( *)function {name}\(.*?^\1}}", text, re.M | re.S).group(0)


@unittest.skipUnless(shutil.which("node"), "needs node")
class Page(unittest.TestCase):
    """What the page makes of the bays it is told."""

    def run_page(self, commands: str):
        tooltips = [*(part(CHARTS, name) for name in ("element", "showTip", "hideTip")), "const Charts = { showTip, hideTip, format: String };"]
        scene = [*re.findall(r"^const (?:FACE|UNIT|WIDE) = .*?;", SCENE, re.M), part(SCENE, "fieldOf"), part(SCENE, "drivesOf")]
        done = subprocess.run(["node", "-"], input="\n".join([PAGE, *tooltips, BAYS, *scene, HELPERS, commands]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_numbers_in_places_that_were_made_up_are_called_a_guess(self):
        noted = self.run_page("""
          const drawers = [[14, 14, 14], [14, 14, 14]];
          const noted = (...about) => { const host = new Element(); drawBays(host, box(...about)); return host.children.some(({ className }) => className === "bay-note"); };
          tell([noted(drawers, 84), noted(drawers, 85), noted([[24]], 8), noted([[24]], 25), noted([[24]], 24, {}, false)]);
        """)
        self.assertEqual(noted, [False, True, False, True, True])

    def test_an_open_tooltip_gets_the_new_values(self):
        said = self.run_page("""
          const host = new Element();
          const draw = (state) => { drawBays(host, box([[4]], 4, { 2: { state } })); return tooltip(); };
          const point = () => { host.bays.field.heard.pointermove({ target: host.bays.buttons[2], clientX: 5, clientY: 5 }); return tooltip(); };
          const said = [draw("ok"), point(), draw("failed")];
          host.bays.field.heard.pointerleave();
          said.push(draw("ok"), point());
          Charts.showTip(5, 5, "a chart", []);
          tell([...said, draw("failed")]);
        """)
        self.assertEqual(said, ["", "슬롯 2 상태 정상", "슬롯 2 상태 고장", "", "슬롯 2 상태 정상", "a chart"])  # One that was closed, or that a chart uses by now, is left alone.

    def test_carriers_do_not_shrink_where_places_are_left_over(self):
        all_24, only_8, all_12, only_9, all_rows, one_row = self.run_page("""
          const size = (units, count, groups, more = {}) => {
            const places = bayPlaces({ groups, ...more }, count);
            const [left, ground, right, top, end] = fieldOf({ units, gpus: [], bays: { places, ...more } });
            return [(right - left) * places[0][2], (top - ground) * places[0][3], end - left].map((length) => Number(length.toFixed(3)));
          };
          const [upright, column] = [{ upright: true }, { order: "column" }];
          tell([size(2, 24, [[24]], upright), size(2, 8, [[24]], upright), size(2, 12, [[4, 4, 4]], column), size(2, 9, [[4, 4, 4]], column), size(4, 12, [[4, 4, 4]]), size(4, 4, [[4, 4, 4]])]);
        """)
        for whole, some in ((all_24, only_8), (all_12, only_9), (all_rows, one_row)):
            self.assertEqual(some[:2], whole[:2])
        self.assertAlmostEqual(only_8[2] / all_24[2], 8 / 24, 2)  # Behind the last one is room for blank covers.
        self.assertAlmostEqual(only_9[2] / all_12[2], 3 / 4, 2)

    def test_a_box_whose_bays_nobody_knows_looks_as_before(self):
        drives = self.run_page("""
          const [none, one] = [[], [[0, 0, 1, 1]]];
          const drives = (bays) => [drivesOf({ disks: 12, bays }), drivesOf({ disks: null, bays })];
          tell([undefined, null, { places: none, whole: false }, { places: none, whole: true }, { places: one, whole: false }, { places: one, whole: true }].map(drives));
        """)
        self.assertEqual(drives, [[12, -1]] * 4 + [[1, 1], [-2, -2]])


if __name__ == "__main__":
    unittest.main()
