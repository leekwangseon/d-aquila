"""Checks of the forms of the page, as text. That every one of them saves in the same way and says what it was filled with."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FORMS = ("settings.js", "report.js")


def script(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def part(text: str, start: str, end: str = "\n}\n") -> str:
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


class TheOneWay(unittest.TestCase):
    def forms(self):
        return {name: body for file in FORMS for name, body in re.findall(r'^careForm\("(\w+)", (.*?)^\}\);', script(file), re.M | re.S)}

    def test_every_form_that_saves_settings_uses_the_helper(self):
        forms = self.forms()
        self.assertEqual(set(forms), {"warrantyForm", "addressForm", "ondemandForm", "watchedForm", "alarmForm", "peopleForm", "placeForm", "policyForm", "templateForm", "reportForm"})
        for name, body in forms.items():
            for piece in ("data:", "fill:", "read:", "path:", "take:"):
                self.assertIn(piece, body, name)

    def test_nothing_is_sent_past_it(self):
        """The server only notices another person when the page says what the form was filled with."""
        paths = {re.search(r'path: "([^"]+)"', body).group(1) for body in self.forms().values()}
        for file in ("names.js", "racks.js", "settings.js", "report.js", "clusters.js"):
            for call in re.findall(r'(?:apiPost|changeAtOnce|changeClusters)\((.*)\);?$', script(file), re.M):
                sent = re.search(r'"(/api/[^"]+)"', call)
                if sent and sent.group(1) in paths | {"/api/servers/name", "/api/hardware/layout", "/api/admin/version", "/api/report/note", "/api/clusters/change"}:
                    self.assertIn("before", call, sent.group(1))

    def test_what_somebody_typed_while_it_was_saved_stays(self):
        save = part(script("settings.js"), "async function saveForm(")
        self.assertRegex(save, r"if \(JSON\.stringify\(entry\.read\(\)\) === sent\) \{\s+fillForm\(entry, true\);")
        self.assertIn("saved: sent", save)

    def test_an_error_brings_the_answer_along(self):
        self.assertIn("answer: data", part(script("app.js"), "async function apiPost("))


class Loading(unittest.TestCase):
    def test_a_slow_answer_is_not_thrown_away_by_the_next_question(self):
        load = part(script("settings.js"), "async function loadCare(")
        self.assertNotIn("careTurn += 1", load)
        self.assertNotIn("++careTurn", load)
        self.assertIn("return asked.answer", load)

    def test_what_is_emptied_for_the_next_person_is_written_again(self):
        self.assertIn("written.delete(element(id))", part(script("settings.js"), "function resetCare("))

    def test_nodes_that_come_later_are_offered(self):
        self.assertIn("drawWatched()", part(script("settings.js"), "function drawLinks("))

    def test_programs_that_are_missing_stand_beside_those_that_are_silent(self):
        self.assertIn("missing ?", next(line for line in part(script("settings.js"), "function prometheusLink(").splitlines() if "if (silent)" in line))
        self.assertIn("missingTargets()", part(script("settings.js"), "function targetTiles("))

    def test_a_name_that_is_typed_leaves_its_other_role(self):
        self.assertIn("putRole(lists,", part(script("settings.js"), "function readPeople("))

    def test_the_minutes_of_a_cluster_count_with_the_clock_of_the_server(self):
        self.assertIn("const clusterNow = () => serverSeconds()", script("clusters.js"))


class Racks(unittest.TestCase):
    def test_nothing_can_be_changed_while_the_racks_are_saved(self):
        racks = script("racks.js")
        self.assertIn("editing: !!rackDraft && !rackSaving", racks)
        self.assertIn(".inert = rackSaving", racks)

    def test_what_stands_in_a_form_is_saved_as_well(self):
        save = part(script("racks.js"), 'document.querySelector("#rackSave").addEventListener("click"', "\n});\n")
        self.assertLess(save.index("rackForms.every(applyForm)"), save.index("apiPost("))
        self.assertIn("before: draft.before", save)
        self.assertIn("rackForms.filter(isTyped)", part(script("racks.js"), "function changeCount("))


@unittest.skipUnless(shutil.which("node"), "needs node")
class Behaviour(unittest.TestCase):
    """Single functions of the settings page, run without a browser."""

    def run_page(self, names, commands):
        settings = script("settings.js")
        pieces = [re.search(rf"^(?:const|let|function|async function) {name}\b(?:.*?^\}}$|[^\n]*;$)", settings, re.M | re.S if f"function {name}(" in settings else re.M).group(0) for name in names]
        start = "const careData = {}; const t = (text, ...values) => (typeof text === 'string' ? text : String.raw({ raw: text }, ...values)); const escapeHtml = String; const written = new Map();"
        done = subprocess.run(["node", "-"], input="\n".join([start, *pieces, f"(async () => {{ {commands} }})();"]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_the_accounts_are_asked_for_again(self):
        asked = self.run_page(("accountsNext", "loadAccounts"), """
          let now = 0, answer = { users: ["root"] };
          const performance = { now: () => now };
          Object.defineProperty(globalThis, "performance", { value: performance, configurable: true });
          const calls = [];
          globalThis.apiGet = async () => { calls.push(now / 1000); if (!answer) throw new Error("away"); return answer; };
          globalThis.offerNames = () => {};
          const names = [];
          for (; now <= 720000; now += 15000) {
            if (now === 300000) answer = null;
            if (now === 420000) answer = { users: ["root", "alice"] };
            await loadAccounts();
            if (now % 60000 === 0) names.push(careData.accounts.users.length);
          }
          console.log(JSON.stringify([calls, names]));
        """)
        self.assertEqual(asked, [[0, 300, 360, 420, 720], [1] * 7 + [2] * 6])
        self.assertIn("accountsNext = 0", part(script("settings.js"), "function resetCare("))

    def test_two_changes_right_after_each_other(self):
        """The first answer may well be the slower one, and it knows nothing of the second change."""
        drawn, sent, together, controls, said = self.run_page(("lastChange", "changesWaiting", "changeAtOnce"), """
          const [saved, drawn, sent, said] = [{ a: 1, b: 1, c: 1 }, [], [], []];
          let [now, together] = [0, 0];
          Object.assign(globalThis, {
            careTurn: 0, alert: (text) => said.push(text), drawCare: () => drawn.push(careData.admin),
            apiPost: async (path, { name, value }) => {
              now += 1;
              together = Math.max(together, now);
              sent.push(name);
              if (value) saved[name] = value;
              const answer = { ...saved };
              await new Promise((done) => setTimeout(done, name === "a" ? 60 : 5));
              now -= 1;
              if (!value) throw Object.assign(new Error("no"), value === null ? { answer: { clash: [{}], now: { ...answer, c: 7 } } } : {});
              return answer;
            }
          });
          const controls = [{}, {}, {}, {}];
          const press = (index, name, value) => changeAtOnce(controls[index], { value: 1 }, "/x", { name, value });
          await Promise.all([press(0, "a", 2), press(1, "b", 0), press(2, "b", 2)]);
          await press(3, "c", null);
          console.log(JSON.stringify([drawn, sent, together, controls, said]));
        """)
        self.assertEqual(drawn, [{"a": 2, "b": 2, "c": 1}, {"a": 2, "b": 2, "c": 7}])
        self.assertEqual((sent, together), (["a", "b", "b", "c"], 1))
        self.assertEqual(controls, [{"disabled": False}, {"disabled": False, "value": 1}, {"disabled": False}, {"disabled": False, "value": 1}])
        self.assertEqual([("바꾸지 못했습니다" in text, "다른 사람" in text) for text in said], [(True, False), (True, True)])
        self.assertIn("changesWaiting", part(script("settings.js"), "async function loadCare("))  # Nor may what came meanwhile be drawn.

    def test_the_card_of_the_copies(self):
        def shown(*lacks):
            """The verdict and the command for copies that lack these files, the newest first."""
            copies = [{"name": f"copy{number}", "kind": "night", "time": number, "size": 1, "without": without} for number, without in enumerate(lacks)]
            return self.run_page(("BACKUP_KINDS", "RECORDS", "missingIn", "backupTime", "backupLink", "drawBackups"), f"""
              const page = {{}};
              Object.assign(globalThis, {{ put: (id, html) => {{ page[id] = html; }}, careVerdict: (tone, title, text) => [tone, title, text], careRow: ({{ tone, detail }}) => `${{tone}} ${{detail}};`, formatBytes: String, formatWhen: String, onWindows: () => false, fromServer: String }});
              careData.backups = {{ copies: {json.dumps(copies)}, trouble: "", folder: "/x", keeps: 7 }};
              drawBackups();
              console.log(JSON.stringify([page.backupVerdict, page.backupRows, page.backupReturn.match(/--restore (\\S+?)</)[1]]));
            """)

        self.assertEqual((shown([])[0][0], shown(None)[0][0], shown([])[2]), ("ok", "ok", "copy0"))
        verdict, rows, command = shown(["ledger.sqlite3", "later.sqlite3"], None, [])
        self.assertEqual((verdict[:2], command), (["warn", "마지막 사본에 빠진 기록이 있습니다"], "copy2"))
        self.assertIn("리포트의 기록, 다른 기록", verdict[2])
        self.assertIn("2000에 만든 것", verdict[2])
        self.assertIn("빠진 것: 리포트의 기록, 다른 기록;", rows)
        self.assertIn("모두 들어 있는 사본은 이 서버에 없습니다", shown(["ledger.sqlite3"])[0][2])
