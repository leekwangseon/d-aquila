"""Many problems that began together are one line on the screens. Nothing of that may hide one, or change how many there are."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import test_troubles_page, test_wall
from tests.test_troubles_page import part


ROOT = Path(__file__).resolve().parents[1]
TROUBLES = (ROOT / "troubles.js").read_text(encoding="utf-8")
MANY = """
  const many = (count, more = {}) => Array.from({ length: count }, (_, index) => ({ id: `n${index + 1}`, kind: "node.down", server: `n${index + 1}`, level: "bad", title: `n${index + 1} 꺼짐`, detail: "", since: 1000 + index * 10, next: "전원", keys: [`k${index + 1}`], ...more }));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class Together(unittest.TestCase):
    def run_page(self, commands: str):
        page = "\n".join([test_troubles_page.LIST, "const whenTrouble = ({ since }) => `since ${since}`, drawTroubles = () => drawTroublesPage();", MANY])
        return test_troubles_page.run_page(self, commands, page)

    def test_what_belongs_together(self):
        found = self.run_page("""
          const seen = (all) => foldTroubles(all).map((line) => (line.together ? [line.title, line.detail, line.since, line.together.length] : line.id));
          const later = many(3).map((row) => ({ ...row, id: `late ${row.id}`, since: row.since + 5000 }));
          tell([seen(many(9)), seen([{ id: "look" }, { id: "x", kind: "disk.full", since: 1000 }, ...many(12).reverse(), { id: "y", since: 1000 }]), seen([...many(10), ...later]), seen([...many(6), ...many(6, { level: "warn" }), ...many(6, { paused: true })]),
            seen(many(200).map((row, index) => ({ ...row, since: 100000 - 60 * index }))).length, seen(many(20, { since: null })).length, seen(many(20, { hurry: true })).length, seen(many(20, { kind: undefined })).length]);
        """)
        self.assertEqual(found[0], [f"n{number}" for number in range(1, 10)])
        self.assertEqual(found[1], ["look", "x", ["서버 꺼짐 12건", "n1, n2, n3, n4, n5 외 7건", 1000, 12], "y"])  # The others are not as bad, and keep their places.
        self.assertEqual(found[2], [["서버 꺼짐 10건", "n1, n2, n3, n4, n5 외 5건", 1000, 10], "late n1", "late n2", "late n3"])
        self.assertEqual(len(found[3]), 18)
        self.assertEqual(found[4:], [1, 1, 20, 20])  # One after the other for hours belongs together as well.

    def test_the_page_opens_it_and_each_stands_there_by_itself(self):
        closed, opened, again, all_of_them = self.run_page("""
          rows = [{ id: "x", kind: "disk.full", level: "warn", title: "x", detail: "" }, ...many(60)];
          const seen = [], look = () => { drawTroublesPage(); seen.push(shown.troublesNow); };
          look(); pressTogether("together n1"); look(); pressTogether("together n1"); look(); pressTogether("together n1"); troublesAll = true; look(); tell(seen);
        """)
        self.assertIn("<span>61</span>", closed)
        self.assertIn('aria-expanded="false"', closed)
        self.assertIn("since 1000 · 하나씩 보기", closed)
        self.assertEqual(re.findall(r"<page (\w+)>", closed), ["x"])
        self.assertEqual(re.findall(r"<page (\w+)>", opened), ["x", *(f"n{number}" for number in range(1, 39))])
        self.assertIn("나머지 22건 보기", opened)
        self.assertEqual(again, closed)
        self.assertEqual(len(re.findall(r"<page n\d+>", all_of_them)), 60)

    def test_what_hit_many_at_once_stands_first(self):
        """The screen on the wall has room for five lines. A fan that stopped later must not push a whole rack off it."""
        found = self.run_page("""
          const seen = (all) => foldTroubles(all).map((line) => (line.together ? `${line.level} ${line.together.length}` : line.id)), weak = many(11, { level: "warn", kind: "disk.full" }).map((row) => ({ ...row, id: `w${row.id}` }));
          tell(seen([{ id: "look", hurry: true, level: "bad" }, { id: "a", level: "bad" }, { id: "b", level: "bad" }, ...many(10), { id: "c", level: "warn" }, ...weak, { id: "p", level: "bad", paused: {} }, ...many(12, { paused: {} }).map((row) => ({ ...row, id: `p${row.id}` }))]));
        """)
        self.assertEqual(found, ["look", "bad 10", "a", "b", "warn 11", "c", "bad 12", "p"])

    def test_one_that_comes_or_goes_does_not_close_it(self):
        self.assertEqual(self.run_page("""
          rows = many(20); const seen = [], look = () => { drawTroublesPage(); seen.push((shown.troublesNow.match(/<page /g) || []).length); };
          drawTroublesPage(); pressTogether("together n1"); look(); rows = many(25).slice(2); look(); rows = many(12).slice(3); look(); tell(seen);
        """), [20, 23, 9])

    def test_closing_a_part_of_it_closes_the_whole(self):
        """Closed while somebody searched, it stood there open again as soon as the search was over."""
        self.assertEqual(self.run_page("""
          rows = [...many(60), ...many(12, { kind: "disk.full" }).map((row) => ({ ...row, id: `d${row.id}` }))]; const seen = [], look = () => { drawTroublesPage(); seen.push((shown.troublesNow.match(/aria-expanded="true"/g) || []).length); };
          drawTroublesPage(); pressTogether("together n1"); pressTogether("together dn1"); look(); incidentWords = "n1"; incidentKind = "node.down"; look(); pressTogether("together n1"); look(); incidentWords = incidentKind = ""; look(); tell([...seen, togetherOpen.size]);
        """), [1, 1, 0, 1, 12])  # The twelve of the other line stay open, further down than the page shows at once.

    def test_a_search_and_a_filter_find_the_single_ones(self):
        found = self.run_page("""
          rows = [...many(60), { id: "x", kind: "disk.full", server: "", level: "warn", title: "x", detail: "" }]; const seen = [], look = () => { drawTroublesPage(); seen.push((shown.troublesNow.match(/<page \\w+>|서버 꺼짐 \\d+건|<span>\\d+/g) || []).join(" ")); };
          incidentWords = "n17"; look(); incidentWords = "n1"; look(); incidentWords = ""; incidentServer = "n40"; look(); incidentServer = ""; incidentKind = "disk.full"; look(); tell(seen);
        """)
        self.assertEqual(found, ["<span>1 <page n17>", "<span>11 서버 꺼짐 11건", "<span>1 <page n40>", "<span>1 <page x>"])

    def test_who_looks_after_some_of_them(self):
        self.assertIn("맡은 사람이 있는 장애 2건", self.run_page("""rows = many(12).map((row, index) => ({ ...row, takenBy: index < 2 ? "kim" : "" })); drawTroublesPage(); tell(shown.troublesNow);"""))

    def test_the_overview_counts_every_one(self):
        found = self.run_page(f"""{{
          const TROUBLES_SHOWN = 6, eventRows = () => "none", drawTroubleSign = () => {{}}, drawPlans = () => {{}}, drawIncidentCare = () => {{}}, drawWall = () => {{}}, drawServerPage = () => {{}}, sumTroubles = (all) => ({{ count: all.length }});
          let troublesOpen = false, troubleRowsNow = new Map(); const seen = [];
          {part(TROUBLES, "drawTroubles")}
          const look = () => {{ drawTroubles(); seen.push([(shown.alerts.match(/<n\\d+>|<own \\d+>/g) || []).length, shown.alerts.match(/외 \\d+건 모두 보기/)?.[0] || "", troubleSum.count, troubleRowsNow.size]); }};
          rows = many(200); look();
          rows = [...many(200), ...Array.from({{ length: 8 }}, (_, index) => ({{ id: `own ${{index}}`, level: "warn", title: "", detail: "" }}))]; look();
          rows = [...rows.slice(200), ...rows.slice(0, 200)]; look();
          togetherOpen.add("n5"); look(); troublesOpen = true; look(); tell(seen);
        }}""")
        self.assertEqual(found, [[0, "", 200, 200], [5, "외 3건 모두 보기", 208, 208], [6, "외 202건 모두 보기", 208, 208], [6, "외 202건 모두 보기", 208, 208], [208, "", 208, 208]])


@unittest.skipUnless(shutil.which("node"), "needs node")
class OnTheWall(unittest.TestCase):
    def test_one_line_for_all_of_them(self):
        names = 'const REPORT_TROUBLES = { "node.down": "서버 꺼짐" }, shownName = (name) => name, drawTroubles = () => {};'
        found = test_wall.OnTheWall.run_page(self, f"""{names} {MANY}
          troubleSum = {{ level: "bad", title: "확인하세요", detail: "" }}; const list = [...many(200), ...["a", "b", "c", "d", "e", "f"].map((id) => ({{ id, level: "warn", title: id, detail: "" }}))];
          troubleRowsNow = new Map(list.map((row) => [row.id, row])); openWall(false); drawWall(); tell(shown.wallRows);""")
        self.assertEqual(re.findall(r"<strong>(.*?)</strong>", found), ["서버 꺼짐 200건", "a", "b", "c", "d"])
        self.assertIn("외 2건", found)


if __name__ == "__main__":
    unittest.main()
