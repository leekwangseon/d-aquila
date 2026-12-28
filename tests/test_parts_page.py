"""What the pages about the parts of the servers and about the switches say on top, with made-up answers. Nobody may read there that all is fine when a cord was never plugged in."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PARTS, GEAR = ((ROOT / name).read_text(encoding="utf-8") for name in ("parts.js", "gear.js"))

# What the two files need of the rest of the page.
PAGE = """
  const LANGUAGE = "ko", TONE = new Proxy({}, { get: (_, name) => name }), KOREAN = /[가-힣]/, LOCALE = "ko-KR";
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const escapeHtml = (text) => String(text ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;"), fromServer = (text) => text;
  const boxes = {}, shown = {}, element = (id) => (boxes[id] ||= { id, value: "", addEventListener() {}, classList: { toggle() {} } });
  globalThis.document = { addEventListener() {}, querySelector: () => element("panel"), querySelectorAll: () => [] };
  const put = (id, html) => { shown[id] = html; }, setText = (id, text) => { shown[id.slice(1)] = text; };
  const Charts = { format: String, byName: { compare: (a, b) => (a < b ? -1 : 1) } }, can = () => true, inRacks = () => true, careRow = ({ title }) => title, manyNames = (names) => names.join(", "), someOf = manyNames, hiddenDisks = String;
  const serverSeconds = () => 1000, roughSpan = String, formatWhen = String, shownName = String, modelText = () => "", tell = (value) => console.log(JSON.stringify(value));
  const plain = (html) => [/<h2>(.*?)<\\/h2>/.exec(html)[1], (/<p>(.*?)<\\/p>/.exec(html) || ["", ""])[1]];
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class OnTop(unittest.TestCase):
    def run_page(self, commands: str):
        done = subprocess.run(["node", "-"], input="\n".join([PAGE, PARTS, GEAR, commands]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_the_parts_that_were_never_fine_have_a_sentence(self):
        names = [[f"n{number}", "PSU 2"] for number in range(1, 6)]
        fine, plugged, old, dark, broken = self.run_page(f"""
          drawPartRows = () => {{}}; // Only the top of the page.
          const server = (more) => ({{ name: "n1", label: "n1", source: "bmc", old: false, reach: "ok", level: "ok", bad: 0, warn: 0, troubles: [], kinds: {{ power: {{ level: "ok", count: 2, bad: 0, warn: 0, names: [] }} }}, ...more }});
          const says = (noted, ...servers) => {{ partData = {{ ready: true, boards: {{}}, kinds: ["power"], hidden: [], servers, noted }}; drawPartTable(); return plain(shown.partTop); }};
          const some = {{ count: 7, first: {json.dumps(names)} }};
          tell([says({{ count: 0, first: [] }}, server()), says(some, server()), says(undefined, server()), says(some, server(), server({{ name: "n2", source: "" }})), says(some, server({{ level: "bad", bad: 1 }}))]);
        """)
        self.assertEqual(fine, ["모든 부품이 정상입니다", "서버 1대에서 부품 2개를 살펴보고 있습니다."])
        self.assertEqual(old, fine)  # From a server that has not started again since the update.
        said = "고장은 아니지만 알아 둘 부품이 7개 있습니다: n1 PSU 2, n2 PSU 2, n3 PSU 2, n4 PSU 2, n5 PSU 2 외 2개"
        self.assertEqual(plugged, ["고장 난 부품이 없습니다", f"서버 1대에서 부품 2개를 살펴보고 있습니다. {said}"])
        self.assertEqual((dark[0], broken[0]), ("상태를 아는 부품 가운데 고장은 없습니다", "고장 난 부품 1개"))
        self.assertTrue(broken[1].endswith(said))

    def test_a_switch_with_a_power_supply_that_never_worked(self):
        words, fine, plugged, dark, one, whole = self.run_page("""
          const part = (kind, name) => ({ kind, name });
          const device = (name, more) => ({ name, label: name, kind: "switch", address: "192.0.2.1", reach: "ok", level: "ok", troubles: [], ports: [], parts: [part("supply", "PSU 1")], noted: [], ...more });
          const dark = device("sw1", { level: "note", noted: [part("supply", "PSU 2"), part("fan", "팬 1")] }), body = device("sw2", { level: "note" });
          const says = (...devices) => { gearData = { devices }; drawGearAll(); return plain(shown.gearTop); }, open = (data) => { gearOne = { name: data.name, data }; try { drawGearOne(); } catch { } return plain(shown.gearOneTop); };
          tell([[dark, body, { ...dark, noted: undefined }, { ...dark, reach: "silent" }].map(gearWord), says(body), says(dark, body), says(dark, device("sw3", { reach: "new", level: "unknown", parts: [] })), open(dark), open(body)]);
        """)
        self.assertEqual(words, ["참고", "정상", "정상", "응답 없음"])  # The racks do not bring it.
        self.assertEqual(fine, ["모든 장비가 정상입니다", "장비 1대를 지켜보고 있습니다. (스위치 1대)"])
        self.assertEqual(plugged, ["고장 난 장비가 없습니다", "장비 2대를 지켜보고 있습니다. (스위치 2대) 고장은 아니지만 알아 둘 부품이 2개 있습니다: sw1 PSU 2, sw1 팬 1"])
        self.assertEqual(dark[0], "상태를 아는 장비 가운데 고장은 없습니다")
        self.assertEqual((one, whole), (["참고", "고장은 아니지만 알아 둘 부품이 2개 있습니다: PSU 2, 팬 1"], ["정상", "장비가 알려 준 값이 모두 정상입니다."]))


if __name__ == "__main__":
    unittest.main()
