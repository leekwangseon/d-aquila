"""What the form of the alarms says about each way to the people."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WAYS = (ROOT / "ways.js").read_text(encoding="utf-8")

# What the file needs of the rest of the page.
PAGE = """
  const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
  const serverSeconds = () => 2000000, clusterAgo = (seconds) => `${Math.floor(seconds / 86400)}일 전`;
  const element = () => ({ addEventListener: () => {} }), document = { addEventListener: () => {} };
  const careForms = { alarmForm: { about: { names: {}, words: {}, many: () => "usual" }, settle: (values, _clash, fields) => Object.assign(values, fields) } };
  const fromServer = String, careRow = ({ tone, title, detail, after: buttons = "" }) => { after = buttons; return [tone, title, detail]; };
  let after = "";
  const CHANNEL_NAMES = { mail: "메일", teams: "Teams", telegram: "텔레그램", slack: "Slack", webhook: "다른 프로그램" };
  const addressesIn = (text) => text.split(/[,;\\s]+/).filter(Boolean), inOrder = (chats) => chats.sort((a, b) => a.id.localeCompare(b.id));
  let careData = {};
  const tell = (value) => console.log(JSON.stringify(value));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class ThePage(unittest.TestCase):
    def run_page(self, commands: str):
        done = subprocess.run(["node", "-"], input=f"{PAGE}\n{WAYS}\n{commands}", capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_when_something_arrived_for_the_last_time(self):
        self.assertEqual(self.run_page("""
          careData.alarms = { ways: { mail: "all", teams: "urgent", slack: "all", telegram: "" }, status: { sent: { mail: 2000000 - 12 * 86400, teams: 2000000 - 5, telegram: 5, webhook: 5 } } };
          tell(["mail", "teams", "slack", "telegram", "webhook"].map(lastArrival));
        """), ["12일 전에 마지막으로 보냄", "방금 보냄", "보낸 기록이 없습니다. 시험 알림을 보내 보세요.", "", ""])

    KIM = 'const KIM = { name: "Kim", way: "mail", mails: "a@x.org, b@x.org", url: "", chats: [], groups: ["storage"], urgent: false };'

    def test_how_a_place_is_doing(self):
        self.assertEqual(self.run_page(self.KIM + """
          careData.alarms = { ways: {}, status: { last: {} }, groups: [{ id: "servers", name: "서버와 서비스" }, { id: "storage", name: "저장소와 디스크" }, { id: "room", name: "정전, 온도, 네트워크" }] };
          const seen = [], look = (place) => { places = { "way:aaaaaaaa": { ...KIM, ...place } }; seen.push(placeState("way:aaaaaaaa")[1]); };
          [{ name: " " }, { mails: " " }, { groups: [] }, { way: "slack" }, { way: "telegram" }, {}, { way: "slack", url: "https://x" }].forEach(look);
          careData.alarms.ways["way:aaaaaaaa"] = "all";
          [{}, { urgent: true }, { groups: ["storage", "room"] }, { groups: ["servers", "storage", "room"] }, { groups: ["servers", "storage", "room"], urgent: true }].forEach(look);
          careData.alarms.status.last["way:aaaaaaaa"] = { ok: false, detail: "no" };
          look({});
          tell(seen);
        """), ["다 채우지 않음"] * 5 + ["저장하면 켜짐"] * 2 + [
            "켜짐: 저장소와 디스크", "켜짐: 저장소와 디스크 (급한 장애만)", "켜짐: 저장소와 디스크 외 1가지", "켜짐: 모든 장애", "켜짐: 급한 장애만", "보내지 못함"])

    def test_the_addresses_of_a_place(self):
        self.assertEqual(self.run_page(self.KIM + """
          places = { one: KIM, two: { ...KIM, mails: "" } };
          tell([Object.values(readPlaces()).map((place) => place.mails), usedByPlaces("mail", { places: readPlaces() }), usedByPlaces("slack", { places: readPlaces() }), /^way:[a-z0-9]{8}$/.test(newPlaceId())]);
        """), [[["a@x.org", "b@x.org"], []], True, False, True])

    def test_what_reaches_nobody(self):
        self.assertEqual(self.run_page("""
          const lost = (lost, used = ["mail"]) => { careData.alarms = { lost, events: { a: "A", b: "B" }, urgent_events: ["a"], in_use: used }; return lostAlarms(); };
          tell([lost([]), lost(["a"], []), lost(["a", "b"]).slice(0, 2), lost(["b"])[0], lost(["b"])[2]]);
        """), ["", "", ["warn", "급한 장애인데 아무에게도 가지 않는 종류가 있습니다"], "off", "B. 받으려면 한 곳에서 '모든 장애'를 고르세요."])

    def test_a_drill(self):
        self.assertEqual(self.run_page("""
          let may = true;
          const mayCare = () => may, seen = [], look = (more) => { const [tone, , detail] = drillRow({ title: "n1 서버 응답 없음", by: "Kim", taken: null, told: false, ended: null, stopped: false, ...more }); seen.push([tone, detail, (after.match(/data-drill="(\\w+)"/g) || []).length]); };
          [{}, { told: true }, { told: true, taken: { by: "Lee" } }, { told: true, stopped: true }, { told: true, ended: 5 }].forEach(look);
          may = false;
          look({ told: true });
          tell([seen, drillReceiver({ name: "", way: "mail", where: "a@x" }), drillReceiver({ name: "Kim", way: "slack", where: "" })]);
        """), [[
            ["warn", "Kim 님이 시작한 훈련입니다. 곧 알림이 나갑니다.", 1], ["warn", "Kim 님이 시작한 훈련입니다. 실제 장애가 아닙니다.", 2], ["ok", "Lee 님이 맡았습니다. 곧 끝납니다.", 1],
            ["warn", "훈련을 끝내는 중입니다.", 0], ["ok", "훈련을 끝내는 중입니다.", 0], ["warn", "Kim 님이 시작한 훈련입니다. 실제 장애가 아닙니다.", 0]
        ], "메일 (a@x)", "'Kim'"])

    def test_two_people_and_a_place(self):
        self.assertEqual(self.run_page(self.KIM + """
          places = { one: KIM };
          const { about, settle } = careForms.alarmForm, values = { places: { one: KIM, two: KIM } };
          settle(values, { at: ["places", "one"] }, null);
          settle(values, { at: ["places", "two"] }, { name: "Lee" });
          settle(values, { at: [] }, { remind: false });
          tell([values, about.where(["places", "one"]), about.where([]), about.many(["name", "chats"]), about.many(["smtp_host"])]);
        """), [{"places": {"two": {"name": "Lee"}}, "remind": False}, "받는 곳 'Kim'", "", "", "usual"])

    def test_how_the_look_of_the_day_went(self):
        self.assertEqual(self.run_page("""
          const look = (more) => ({ time: 2000000 - 86400, ok: false, partly: false, detail: "no", wrong: 0, ...more });
          careData.alarms = { ways: { mail: "all", telegram: "all" }, status: { sent: { mail: 2000000 - 12 * 86400 }, looks: { mail: look({ ok: true }), telegram: look({ ok: true, time: 2000000 }) } } };
          const seen = [lastArrival("mail"), lastArrival("telegram"), wrongLook("mail"), wrongLook("teams")];
          [{ wrong: 1 }, { wrong: 2 }, { partly: true }].forEach((more) => { careData.alarms.status.looks.mail = look(more); seen.push(wrongLook("mail"), lastArrival("mail")); });
          tell(seen);
        """), [
            "12일 전에 마지막으로 보냄 · 1일 전에 연결 확인함", "보낸 기록 없음 · 방금 연결 확인함", None, None,
            ["warn", "연결되지 않음", "no"], "12일 전에 마지막으로 보냄", ["bad", "연결되지 않음", "no"], "12일 전에 마지막으로 보냄", ["warn", "일부에게는 가지 않음", "no"], "12일 전에 마지막으로 보냄",
        ])


if __name__ == "__main__":
    unittest.main()
