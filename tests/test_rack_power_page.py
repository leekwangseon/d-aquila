"""What each rack was given and what it takes now: the share, what is left, and that a sum without some of the servers is only the least."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RACKS = (ROOT / "racks.js").read_text(encoding="utf-8")
PARTS = "\n".join(re.search(rf"^function {name}\(.*?^}}", RACKS, re.M | re.S).group(0) for name in ("rackPower", "drawRackPower"))
PAGE = """
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const escapeHtml = String, Charts = { format: (value, unit) => `${value} ${unit}` }, rackTitle = ({ id }) => id, isGear = ({ gear }) => !!gear;
  const boxes = {}, shown = {}, element = (id) => (boxes[id] ||= { id }), put = (id, html) => { shown[id] = html; }, tell = (value) => console.log(JSON.stringify(value));
  let editor = true, rackDraft = null, rackChosen = null; const can = () => editor;
  const rack = (id, watts, given, whole = true) => ({ id, watts, watts_max: given, whole });
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class RackPower(unittest.TestCase):
    def run_page(self, commands: str):
        done = subprocess.run(["node", "-"], input="\n".join([PAGE, PARTS, commands]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_in_words(self):
        said = self.run_page("""
          tell([rack("a", 5200, 8000), rack("a", 6400, 8000), rack("a", 7990, 8000), rack("a", 8000, 8000), rack("a", 9000, 8000), rack("a", 5200, 8000, false), rack("a", 9000, 8000, false), rack("a", 0, 8000, false), rack("a", 5200, 0)]
            .map((one) => { const { level, percent, used, given, left } = rackPower(one); return [level, percent, used, given, left]; }));
        """)
        self.assertEqual(said, [
            ["ok", "65%", "5200 W", "8000 W", "2800 W 남음"], ["warn", "80%", "6400 W", "8000 W", "1600 W 남음"],
            ["warn", "99%", "7990 W", "8000 W", "10 W 남음"],  # Not 100% as long as something is left.
            ["bad", "100%", "8000 W", "8000 W", "0 W 남음"], ["bad", "112%", "9000 W", "8000 W", "1000 W 넘음"],
            ["ok", "65% 이상", "5200 W 이상", "8000 W", "많아야 2800 W 남음"], ["bad", "112% 이상", "9000 W 이상", "8000 W", "1000 W 이상 넘음"],
            ["", "", "사용량 모름", "8000 W", ""], ["", "", "5200 W", "", ""],  # What nobody measured is not 0.
        ])

    def test_the_fullest_rack_is_on_top_and_what_is_missing_is_said(self):
        full, none, viewer, nothing, editing = self.run_page("""
          const see = (racks, servers = []) => { drawRackPower(racks, servers); return [boxes.rackPower.hidden, ((!boxes.rackPower.hidden && shown.rackPowerList) || "").match(/data-power="\\w+"/g), shown.rackPowerNote, boxes.rackPowerEdit?.hidden]; };
          const out = [see([rack("a", 10, 100), rack("b", 50, 0), rack("c", 90, 100, false), rack("d", 0, 0)], [{ gear: {} }]), see([rack("a", 10, 0)])];
          editor = false; out.push(see([rack("a", 10, 0)])); editor = true; out.push(see([rack("a", 0, 0)])); rackDraft = {}; out.push(see([rack("a", 10, 100)])); tell(out);
        """)
        self.assertEqual(full[:2], [False, ['data-power="c"', 'data-power="a"', 'data-power="b"']])
        self.assertIn("실제로는 더 많이 씁니다.", full[2])
        self.assertIn("스위치와 전원 장치", full[2])
        self.assertEqual(none, [False, None, "랙마다 배정한 전력을 적으면 지금 쓰는 전력과 비교해 보여 줍니다.", False])
        self.assertTrue(viewer[0])  # Who cannot enter it need not read about it.
        self.assertTrue(nothing[0])
        self.assertEqual((editing[2], editing[3]), ("", True))


if __name__ == "__main__":
    unittest.main()
