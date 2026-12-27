"""What the page says about who looks after a problem, and the part of the form of the alarms about what nobody takes and what waits."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HEARS, INDEX = ((ROOT / name).read_text(encoding="utf-8") for name in ("hears.js", "index.html"))

# What the file needs of the rest of the page. A list of choices takes only what is in it, as in a browser.
PAGE = """
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const escapeHtml = String, fromServer = (text) => text, formatWhen = () => "a time", currentUser = { username: "alice" }, plainText = String;
  const careRow = ({ tone, title, detail }) => `[${tone}|${title}|${detail}]`, addressesIn = (text) => text.split(/[,;\\s]+/).filter(Boolean);
  const boxes = {}, heard = {}, shown = {}, posted = [];
  const element = (id) => (boxes[id] ||= { id, value: "", checked: false, hidden: false, innerHTML: "", addEventListener: (name, then) => { heard[`${id} ${name}`] = then; }, querySelectorAll: () => [] });
  const put = (id, text) => { shown[id] = text; };
  const careForms = { alarmForm: { about: { names: {}, words: {} } } };
  let [incidentName, incidentData, troubleAnswer, troubleSaid, troubleBusy, telegramChats, telegramForgotten, renewed] = ["a", null, null, "", "", [], false, 0];
  let careData = {}; const takeTrouble = async (row) => { posted.push(row); }, renewIncident = () => { renewed += 1; }, loadCare = () => {}, readAlarms = () => readHears();
  const tell = (value) => console.log(JSON.stringify(value));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class ThePage(unittest.TestCase):
    def run_page(self, commands: str):
        done = subprocess.run(["node", "-"], input=f"{PAGE}\n{HEARS}\n{commands}", capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_who_looks_after_what_stands_in_the_report(self):
        free, own, other, gone = self.run_page("""
          incidentData = { rows: [{ id: "a" }, { id: "b" }] };
          const problem = (report, by, more) => ({ key: `node.down:${report}`, report, taken: by ? { by } : null, ...more }), seen = [];
          const look = (may, ...problems) => { troubleAnswer = { may, problems }; drawIncidentCare(); seen.push([shown.incidentCare, careOfIncident]); };
          look(true, problem("a", ""), problem("b", "bob"), problem("c", "")); look(true, problem("a", "alice"), problem("b", "bob")); look(true, problem("a", "bob")); look(true, problem("c", ""), problem("a", "", { paused: true })); tell(seen);
        """)
        self.assertIn("장애 2건 가운데 1건은 아직 맡은 사람이 없습니다", free[0])
        self.assertIn("bob 님이 보는 중", free[0])
        self.assertIn("제가 볼게요", free[0])
        self.assertEqual(free[1], {"id": "incident", "keys": ["node.down:a"], "takenBy": ""})  # Not the one of another report.
        self.assertIn("내가 보는 중, bob 님이 보는 중", own[0])
        self.assertIn("맡기 취소", own[0])
        self.assertEqual((own[1]["keys"], own[1]["takenBy"]), (["node.down:a"], "alice"))
        self.assertNotIn("<button", other[0])  # Whoever was first keeps it.
        self.assertEqual(gone, ["", None])

    def test_opening_it_takes_nothing_and_who_may_not_has_no_button(self):
        self.assertEqual(self.run_page("""
          incidentData = { rows: [{ id: "a" }] }; troubleAnswer = { may: false, problems: [{ key: "k", report: "a", taken: null }] }; drawIncidentCare();
          const without = shown.incidentCare.includes("<button"); troubleAnswer.may = true; drawIncidentCare(); const before = posted.length;
          (async () => { await heard; await pressIncidentCare({ target: { closest: () => null } }); await pressIncidentCare({ target: { closest: () => ({}) } }); tell([without, before, posted.map(({ keys }) => keys), renewed]); })();
        """), [False, 0, [["k"]], 1])

    def test_the_form_gives_back_what_it_was_filled_with(self):
        channels = {
            "again": 60, "next_name": "Kim", "next_mails": ["a@example.com", "b@example.com"], "next_chats": [{"id": "9", "name": "Kim"}], "next_after": 120, "quiet": True, "quiet_from": 23, "quiet_to": 7, "quiet_weekend": True
        }
        self.assertEqual(self.run_page(f"fillHears({json.dumps(channels)}); tell(readHears());"), channels)

    def test_what_has_no_effect_is_not_shown(self):
        self.assertEqual(self.run_page("""
          const channels = { again: 0, next_name: "Kim", next_mails: [], next_chats: [], next_after: 30, quiet: false, quiet_from: 22, quiet_to: 8, quiet_weekend: false }, seen = [];
          const look = (more, next = null) => { careData.alarms = { alert_channels: { ...channels, ...more }, status: { next } }; fillHears(careData.alarms.alert_channels); drawHears();
            seen.push([boxes.alarmNext.hidden, boxes.quietHours.hidden, boxes.nextOnTelegram.hidden, shown.nextState]); };
          look({}); look({ again: 30, quiet: true, telegram_token_set: true }, { ok: false, detail: "no such user" }); look({ again: 30 }, { ok: true, time: 5 }); tell(seen);
        """), [[True, True, True, ""], [False, False, False, "[bad|Kim 님께 보내지 못했습니다|no such user]"], [False, True, True, "[ok|Kim 님께 보냈습니다|a time]"]])

    def test_a_chat_that_was_found_can_be_the_one_of_the_next_person(self):
        self.assertEqual(self.run_page("""
          fillHears({ again: 30, next_name: "Kim", next_mails: [], next_chats: [{ id: "9", name: "Lee" }], next_after: 30 }); telegramChats = [{ id: "7", name: "Kim", on: false }, { id: "9", name: "Lee", on: true }];
          const press = (value, checked) => heard["nextChats change"]({ target: { value, checked } }), seen = []; press("7", true); seen.push(readHears().next_chats); press("9", false); seen.push(readHears().next_chats); tell(seen);
        """), [[{"id": "7", "name": "Kim"}, {"id": "9", "name": "Lee"}], [{"id": "7", "name": "Kim"}]])

    def test_the_usual_choice_comes_first(self):
        again, after, hours = self.run_page('tell([boxes.alarmAgain.innerHTML, boxes.nextAfter.innerHTML, boxes.quietFrom.innerHTML]);')
        self.assertEqual(re.findall(r'value="(\d+)">([^<]+)', again), [("30", "30분 뒤 (보통)"), ("15", "15분 뒤"), ("60", "1시간 뒤"), ("120", "2시간 뒤"), ("0", "알리지 않음")])
        self.assertEqual((after.count("<option"), hours.count("<option")), (4, 24))


class TheFile(unittest.TestCase):
    def test_every_field_is_there(self):
        for name in set(re.findall(r'element\("(\w+)"\)|\bput\("(\w+)"', HEARS)):
            name = "".join(name)
            self.assertTrue(f'id="{name}"' in INDEX or name == "incidentCare", name)


if __name__ == "__main__":
    unittest.main()
