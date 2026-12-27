"""The pages of the inspection and of the handover document: a new one has fields, a kept one has none, and nothing that people typed gets into the page as code."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from backend import handover, inspection
from tests.test_handover import PARTS, bay, box, paper, switch
from tests.test_inspection import disk, facts, kept


ROOT = Path(__file__).resolve().parents[1]
REPORT = (ROOT / "report.js").read_text(encoding="utf-8")
PARTS_PAGE = (ROOT / "parts.js").read_text(encoding="utf-8")
SOURCES = [(ROOT / name).read_text(encoding="utf-8") for name in ("papers.js", "inspection.js", "handover.js")]
HELPERS = [
    *(re.search(rf"^const {name} = .*$", REPORT, re.M).group(0) for name in ("reportNumber", "reportSign", "reportFacts", "reportPart", "reportSay")),
    *(re.search(rf"^function {name}\(.*?^}}", REPORT, re.M | re.S).group(0) for name in ("reportTable", "reportCut")),
    re.search(r"^const diskCalled = .*$", PARTS_PAGE, re.M).group(0),
]
PAGE = """
  const LOCALE = "ko-KR", REPORT_ROWS = 30, currentView = "report";
  const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const escapeHtml = (text) => String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");
  const fromServer = (text) => text, inSentences = (texts) => texts.join(" "), careMark = () => "", can = () => allowed, partKindName = (kind) => kind, reportDate = (day) => day, reportFile = (...words) => words.join(" ");
  let allowed = true; const kinds = {}, addReportKind = (key, kind) => { kinds[key] = kind; }, parts = {}, asked = [];
  const element = () => ({ hidden: false, disabled: false, innerHTML: "", dataset: {}, setAttribute() {}, addEventListener() {}, scrollIntoView() {} });
  const host = { ...element(), firstElementChild: {}, querySelector: (name) => (parts[name] ||= element()), querySelectorAll: () => [] };
  const document = { addEventListener() {}, querySelector: () => element() }, window = { print() { asked.push("print"); }, confirm: () => true };
  const showReportPages = () => {}; let answers = {};
  const apiGet = async (path) => { asked.push(path); if (path in answers) return answers[path]; throw new Error("no " + path); };
  const apiPost = async (path, body) => { asked.push([path, body]); return { number: 4 }; };
  const tell = (value) => console.log(JSON.stringify(value)), shown = () => parts[".report-paper"].innerHTML;
"""
COVER = {"day": "2027-01-15", "place": "Demo", "zone": "Asia/Seoul", "by": "root", "version": "1", "cover": {"customer": "", "company": "", "person": "", "phone": ""}}


@unittest.skipUnless(shutil.which("node"), "needs node")
class PaperPages(unittest.TestCase):
    def run_page(self, commands: str, **given):
        source = "\n".join([PAGE, *HELPERS, *SOURCES, f"const given = {json.dumps(given)};", f"(async () => {{ {commands} }})();"])
        done = subprocess.run(["node", "-"], input=source, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def inspection(self, last=None, **more):
        made = inspection.make(facts(**more))
        told, _ = inspection.since_last(last, made.pop("book"))
        return {**made, **COVER, "days": "last" if last else 1, "since": told, "id": "abc", "past": inspection.past([], [], made["time"] - 86400, made["time"], 0, 0.0)}

    def test_an_inspection(self):
        last = kept(disks=[disk("failed"), disk("failed", place="b:2")])
        now = self.inspection(last, disks=[disk(), disk("failed", place="b:2"), disk("failed", place="b:3")])
        old = {**self.inspection(), "number": 4, "kept": now["time"], "kept_by": "root", "typed": {"remark": "<i>all</i> seen", "by": "Kim", "seen": ""}}
        draft, paper, asked, first = self.run_page("""
          answers = { "/api/inspection?days=last": given.now, "/api/papers/check/4": given.old, "/api/papers/check": { rows: [], zone: "" } };
          kinds.check.open(host); await 0; await 0; await 0;
          const draft = shown(); checked.typed.by = "Kim";
          await keepCheck({ disabled: false });
          const paper = shown(), before = asked.slice(); allowed = false; checked.kept = 0; checked.data = given.first; drawCheck();
          tell([draft, paper, before, shown()]);
        """, now=now, old=old, first=self.inspection())
        self.assertRegex(draft, r"지난 점검\(제1호, .*\) 뒤에 달라진 것")
        self.assertEqual([word for word in ("b 1 디스크 고장", "점검 2번째 그대로", '<input name="by"', "<textarea") if word not in draft], [])
        self.assertEqual([word for word in ("<input", "<textarea", "<i>all", "뒤에 달라진 것") if word in paper], [])
        self.assertEqual([word for word in ("제4호", "&lt;i>all", "Kim") if word not in paper], [])
        self.assertEqual(asked, ["/api/inspection?days=last", ["/api/papers/check", {"id": "abc", "typed": {"remark": "", "by": "Kim", "seen": ""}}], "/api/papers/check", "/api/papers/check/4", "print"])
        self.assertIn("저장되지 않습니다", first)  # For whoever may not keep it.

    def test_the_day_of_a_handover(self):
        """The page stays open over night, and somebody presses "again" in the morning."""
        made = {**handover.shown(paper()), **COVER, "id": "abc"}
        days = self.run_page("""
          answers = { "/api/handover": given.made, "/api/papers/handover/4": { ...given.made, typed: { day: "2027-01-16" } }, "/api/papers/handover": { rows: [], zone: "" } };
          kinds.handover.open(host); await 0; await 0; await 0;
          const day = () => shown().match(/name="day" value="([^"]*)"/)[1], found = [day()];
          handed.data = { ...given.made, day: "2027-01-16" }; drawHandover(); found.push(day());
          await keepHandover({ disabled: false }); found.push(asked.find((one) => Array.isArray(one))[1].typed.day);
          handed.kept = 0; handed.data = given.made; handed.typed.day = "2027-01-10"; drawHandover(); found.push(day());
          tell(found);
        """, made=made)
        self.assertEqual(days, ["2027-01-15", "2027-01-16", "2027-01-16", "2027-01-10"])

    def test_what_ended_without_being_mended(self):
        last = kept(problems=[{**disk(), "key": "link.down:n1:ib0", "kind": "link.down", "urgent": True, "sure": True, "server": "n1", "title": "n1 ib0", "detail": "", "since": 0.0, "taken": None}])
        made = inspection.make(facts(measured={"n1"}))
        told, _ = inspection.since_last(last, made.pop("book"), [("link.down", "n1:ib0", "n1", 1.0, "gone")])
        text = self.run_page("checked.data = given.now; checked.host = host; drawCheck(); tell(shown());", now={**self.inspection(), "since": told})
        self.assertIn("알림은 끝났지만 고쳐졌는지는 알 수 없음", text)
        self.assertNotIn("지금은 볼 수 없음", text)

    def test_a_handover(self):
        made = paper(gear=[switch()], parts=[PARTS[0], {**PARTS[1], "reach": "first"}], given=facts(disks=[disk("failed", why="<b>bad</b>")]))
        draft = {**handover.shown(made), **COVER, "id": "abc"}
        whole = paper(gear=[switch()])
        old = {**handover.shown(whole), **COVER, "number": 2, "kept": 5.0, "kept_by": "root", "typed": {"day": "2027-01-10", "giver": "Kim", "taker": "<b>Lee", "remark": "", "logo": ""}}
        now = paper(gear=[switch()], boxes=[box("n1", bay(0, "NEW-DISK-0"), bay(1, "n1-DISK-1")), box("n2")], parts=[PARTS[0], {**PARTS[1], "reach": "silent", "old": True}])
        found = {**handover.compare({**whole, "number": 2}, now, [{"serial": "NEW-DISK-0", "time": 1_800_000_000.0, "what": "replaced"}]), "time": now["time"], "since": 1_790_000_000.0, "zone": "", "waits": []}
        new, kept_one, changes, asked = self.run_page("""
          answers = { "/api/handover": given.draft, "/api/papers/handover/2": given.old, "/api/papers/handover/2/changes": given.found, "/api/papers/handover": { rows: [], zone: "" } };
          kinds.handover.open(host); await 0; await 0; await 0;
          const draft = shown(); await openHandoverPaper(2); const kept = shown(); await openHandoverPaper(2, true);
          tell([draft, kept, shown(), asked]);
        """, draft=draft, old=old, found=found)
        self.assertEqual([word for word in ("아직 보관할 수 없습니다.", "부품을 처음 읽는 중입니다", 'type="date"', "SW-0001", "b 1 디스크 고장", "&lt;b>bad", "이대로 보관") if word not in new], [])
        self.assertEqual([word for word in ("<input", "<textarea", "<b>Lee", "아직 보관할 수") if word in kept_one], [])
        self.assertEqual([word for word in ("제2호", "SN-0002", "Kim", "남은 일은 없습니다", "2027-01-10") if word not in kept_one], [])
        self.assertEqual([word for word in ("슬롯 0", "N1-DISK-0", "NEW-DISK-0", "교체됨", "2027", "지금은 부품이나 디스크를 읽을 수 없습니다.", "나머지가 모두 그대로라고 할 수는 없습니다.") if word not in changes], [])
        self.assertEqual(asked, ["/api/handover", "/api/papers/handover/2", "/api/papers/handover/2/changes"])


if __name__ == "__main__":
    unittest.main()
