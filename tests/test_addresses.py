"""Every screen has an address, so that back, forward, loading the page again and a link that somebody sent lead to it. The browser is made up here."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APP, INDEX, INCIDENT = ((ROOT / name).read_text(encoding="utf-8") for name in ("app.js", "index.html", "incident.js"))
ADDRESSES = APP.partition("// --- addresses ---")[2].partition('\ndocument.querySelectorAll(".nav-item").forEach(')[0].partition("\n")[2]

# A browser with its list of entries, and as much of the page as the addresses touch.
PAGE = """
  const said = [], asked = [], frames = [];
  const t = (text) => text;
  const entries = [{ hash: "", state: null }]; let place = 0;
  const heard = {};
  const turn = (to) => { const before = entries[place].hash; place = to; if (entries[place].hash !== before) setTimeout(() => heard.hashchange()); };
  globalThis.window = {
    scrollY: 0, scrollTo: ({ top }) => { window.scrollY = top; }, addEventListener: (name, then) => { heard[name] = then; },
    location: { pathname: "/", search: "", get hash() { return entries[place].hash; } },
    history: {
      get state() { return entries[place].state; },
      replaceState: (state, _, address) => { entries[place] = { state, hash: address ?? entries[place].hash }; },
      pushState: (state, _, address) => { place += 1; entries.splice(place, Infinity, { state, hash: address }); },
      go: (steps) => { if (entries[place + steps]) turn(place + steps); }
    }
  };
  const back = () => window.history.go(-1), forward = () => window.history.go(1);
  const type = (hash) => { const before = place; entries.splice(place + 1, Infinity, { state: null, hash }); turn(before + 1); };
  globalThis.requestAnimationFrame = (then) => then();
  const care = new Set(), note = { hidden: true };
  // hides: the classes that styles.css hides in this installation.
  const hides = new Set(), item = (care, classes = "", hidden = false) => ({ dataset: { care }, hidden, classes: classes.split(" "), classList: { contains: (name) => classes.split(" ").includes(name) } });
  const pages = [item("checks"), item("alarms"), item("backup", "", true), item("links", "slurm-only"), item("jobs", "full-only slurm-only")];
  let phone = false, arrived = 1, latestParts = {};
  const careBack = { get hidden() { return !phone; } }, gearTab = { hidden: false };
  globalThis.getComputedStyle = ({ hidden, classes = [] }) => ({ display: hidden || classes.some((name) => hides.has(name)) ? "none" : "grid" });
  let dialog = null, slurm = true;
  globalThis.document = {
    querySelectorAll: (what) => (what === "dialog[open]" ? (dialog ? [dialog] : []) : pages), body: { classList: { contains: () => !slurm } }
  };
  const element = (id) => ({ care: { classList: { contains: (name) => care.has(name) } }, careBack, gearTab, linkTab: gearTab })[id] || note;
  const setText = (id, text) => { said.push(text); };
  const viewTitles = Object.fromEntries("overview clusters graphs hardware jobs nodes logs report settings".split(" ").map((name) => [name, name]));
  const hidden = new Set(["clusters"]), canOpen = (view) => !hidden.has(view);
  let inside = true, rights = true, answers = { nodes: true }, onTelevision = false;
  const isScreen = () => onTelevision;
  const signedIn = () => inside, can = () => rights, startView = () => (rights ? "overview" : "jobs"), wait = () => new Promise((done) => setTimeout(done)), lastGood = (name) => answers[name];
  let currentView = "overview";
  const wall = { open: false }, openWall = () => { wall.open = true; tellAddress(true); }, closeWall = () => { if (wall.open) { wall.open = false; tellAddress(true); } };
  const switchView = (view) => { tellAddress(); nodeShown = ""; note.hidden = true; if (view !== "overview") closeWall(); currentView = view; window.scrollY = 0; if (view === "hardware") openHardware(); if (view === "settings") care.clear(); };
  const openView = (view) => switchView(view);
  const HARD_TABS = ["racks", "parts", "gear", "links", "log", "stock"];
  let hardTab = "racks", partServer = null, partKind = null, gearOne = null, partTrouble = "", partData = null, gearData = null;
  const openHardware = () => tellAddress();
  const openPartServer = (name) => { partServer = { name }; hardTab = "parts"; openHardware(); }, openGear = (name) => { gearOne = name ? { name } : null; hardTab = "gear"; openHardware(); };
  let carePage = "checks"; const openCare = (page) => { tellAddress(); carePage = page; care.add("open"); };
  const REPORT_KINDS = new Map([["whole"], ["check"], ["incident"]]), INCIDENT_ID = /^[0-9a-f]{12}$/;
  let reportKind = "whole", incidentName = "", mayLeave = true;
  const openIncident = (name) => { incidentName = name; reportKind = "incident"; openView("report"); }, forgetIncident = () => { incidentName = ""; };
  const mayLeaveIncident = async () => { asked.push(incidentName); return mayLeave; };
  const servers = ["node01", "가속 1/2"], serverCalled = (name) => servers.filter((one) => one === name).map((one) => ({ name: one }))[0];
  const showNode = (name) => { openView("nodes"); nodeShown = name; };
  const settle = () => new Promise((done) => setTimeout(done, 40));
  const there = () => [currentView, window.location.hash];
  const tell = (value) => console.log(JSON.stringify(value));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class Addresses(unittest.TestCase):
    def run_page(self, commands: str, page: str = PAGE):
        done = subprocess.run(["node", "-"], input="\n".join([page, ADDRESSES, f"(async () => {{ {commands} }})();"]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    def test_back_and_forward_lead_through_the_screens(self):
        self.assertEqual(self.run_page("""
          phone = true;
          const seen = [], look = async () => { await settle(); seen.push([...there(), nodeShown || partServer?.name || (care.has("open") ? carePage : "")]); };
          followAddress(true); await look(); showNode("가속 1/2"); await look(); openView("hardware"); openPartServer("node01"); await look();
          partServer = null; openView("settings"); await look(); openCare("alarms"); await look();
          for (const step of [back, back, back, back, forward]) { partData = { ready: true, servers: [{ name: "node01" }] }; step(); await look(); }
          tell([seen, entries.length]);
        """), [[
            ["overview", "", ""], ["nodes", "#server/%EA%B0%80%EC%86%8D%201%2F2", "가속 1/2"], ["hardware", "#hardware/parts/node01", "node01"],
            ["settings", "#settings", ""], ["settings", "#settings/alarms", "alarms"],
            ["settings", "#settings", ""], ["hardware", "#hardware/parts/node01", "node01"], ["nodes", "#server/%EA%B0%80%EC%86%8D%201%2F2", "가속 1/2"], ["overview", "", "node01"],
            ["nodes", "#server/%EA%B0%80%EC%86%8D%201%2F2", "가속 1/2"]], 5])

    def test_beside_the_list_the_address_always_says_which_page_of_the_settings_is_open(self):
        """Otherwise "back" changed the address and not the screen, and the link led to another page."""
        self.assertEqual(self.run_page("""
          const seen = [], look = async () => { await settle(); seen.push([...there(), carePage]); };
          followAddress(true); openView("settings"); await look(); openCare("alarms"); await look(); back(); await look(); forward(); await look();
          openView("nodes"); await look(); openView("settings"); await look(); type("#settings"); await look(); tell([seen, said]);
        """), [[
            ["settings", "#settings/checks", "checks"], ["settings", "#settings/alarms", "alarms"], ["settings", "#settings/checks", "checks"], ["settings", "#settings/alarms", "alarms"],
            ["nodes", "#nodes", "alarms"], ["settings", "#settings/alarms", "alarms"], ["settings", "#settings/checks", "checks"]], []])

    def test_what_this_installation_does_not_have_is_not_opened(self):
        """styles.css hides it, and which edition it is or whether there are switches is known only after the first answers."""
        self.assertEqual(self.run_page("""
          const seen = [], look = async (hash) => { type(hash); await settle(); seen.push([...there(), said.length]); };
          followAddress(true); await look("#settings/jobs"); await look("#overview"); hides.add("full-only"); await look("#settings/jobs"); await look("#settings/links");
          arrived = 0; await look("#settings/links"); await look("#overview"); await look("#settings/links"); hides.add("slurm-only"); arrived = 1; await settle(); seen.push([...there(), said.length]);
          arrived = 0; gearTab.hidden = true; await look("#hardware/gear"); arrived = 1; await settle(); seen.push([...there(), said.length]);
          latestParts = { unavailable: true }; await look("#hardware/gear"); tell(seen);
        """), [
            ["settings", "#settings/jobs", 0], ["overview", "#overview", 0], ["overview", "#overview", 1], ["settings", "#settings/links", 1],
            ["settings", "#settings/links", 1], ["overview", "#overview", 1], ["settings", "#settings/links", 1], ["overview", "#overview", 2],
            ["hardware", "#hardware/gear", 2], ["overview", "#overview", 3], ["hardware", "#hardware/gear", 3]])

    def test_the_list_of_a_report_stays_the_one_from_which_somebody_came(self):
        """Also when back leads from the report that it named to the first one."""
        real = re.search(r"^function openIncident\(.*?^}", INCIDENT, re.M | re.S).group(0).replace("function openIncident(name)", "const openIncident = (name) =>")
        page = re.sub(r"const openIncident = .*?, forgetIncident", lambda _: f"{real}; const forgetIncident", PAGE)
        page = page.replace("{ care: {", "{ incidentSheet: sheet, care: {").replace("const openView = (view) => switchView(view);", """
          const sheet = { hidden: true }, incidentHasDrafts = () => false; let incidentBack = "";
          const openView = (view) => { switchView(view); if (view === "report") sheet.hidden = !incidentName; };
        """)
        self.assertEqual(self.run_page("""
          const [one, other] = ["0123456789ab", "ffffffffffff"], seen = [], look = async () => { await settle(); seen.push([currentView, incidentName, incidentBack]); };
          followAddress(true); openView("logs"); await settle(); openIncident(one); await look(); openIncident(other); await look(); back(); await look();
          back(); await settle(); openView("report"); await settle(); openIncident(one); await look(); openIncident(other); await look(); back(); await look(); tell(seen);
        """, page), [["report", name, back] for back in ("troubles", "report") for name in ("0123456789ab", "ffffffffffff", "0123456789ab")])

    def test_the_same_screen_again_is_no_step(self):
        self.assertEqual(self.run_page("""
          followAddress(true); openView("overview"); await settle(); openView("logs"); await settle(); openView("logs"); await settle(); tell([entries.map(({ hash }) => hash)]);
        """), [["", "#logs"]])

    def test_every_screen_opens_by_its_address_and_keeps_it(self):
        """After loading the page again, or when somebody sent it."""
        addresses = ["#overview", "#graphs", "#jobs", "#nodes", "#logs", "#hardware/racks", "#hardware/stock", "#hardware/parts/node01", "#hardware/gear/leaf%20(1)", "#hardware/links", "#report", "#report/check", "#report/incident",
                     "#report/incident/0123456789ab", "#settings", "#settings/alarms", "#server/node01", "#wall"]
        self.assertEqual(self.run_page(f"""
          const seen = []; partData = {{ ready: true, servers: [{{ name: "node01" }}] }}; gearData = {{ devices: [{{ name: "leaf (1)" }}] }};
          for (const hash of {json.dumps(addresses)}) {{
            phone = hash === "#settings"; wall.open = false; currentView = "overview"; incidentName = ""; entries.splice(0, Infinity, {{ hash, state: null }}); place = 0; followAddress(true); await settle(); seen.push(window.location.hash);
          }}
          tell([seen, said, entries.length]);
        """), [addresses, [], 1])

    def test_the_names_may_come_later_than_the_address(self):
        self.assertEqual(self.run_page("""
          answers = {}; entries[0].hash = "#server/node01"; followAddress(true); await settle(); const before = [...there(), nodeShown];
          answers = { nodes: true }; await settle(); const after = [...there(), nodeShown];
          answers = {}; type("#server/node01x"); await settle(); openView("logs"); await settle(); answers = { nodes: true }; await settle(); tell([before, after, there(), said]);
        """), [["nodes", "#server/node01", ""], ["nodes", "#server/node01", "node01"], ["logs", "#logs"], []])

    def test_what_is_not_here_or_not_for_this_person_opens_the_first_screen_and_says_so(self):
        wrong = ["#clusters", "#nothing", "#constructor", "#hardware/none", "#report/none", "#report/incident/%3Cb%3E", "#settings/backup", "#settings/none", "#%", "#jobs"]
        seen, said, shown = self.run_page(f"""
          const seen = []; slurm = false; followAddress(true);
          for (const hash of {json.dumps(wrong)}) {{ openView("logs"); await settle(); type(hash); await settle(); seen.push([...there(), note.hidden]); }}
          openView("logs"); tell([seen, new Set(said).size + said.length, note.hidden]);
        """)
        self.assertEqual((seen, said, shown), ([["overview", "#overview", False]] * len(wrong), 1 + len(wrong), True))

    def test_nothing_of_the_address_is_written_into_the_page(self):
        """A link with a sentence in it would look as if D-aquila said it."""
        said, name = self.run_page("""
          followAddress(true); type("#server/Your%20password%20has%20ended"); await settle(); partData = { ready: true, servers: [] }; type("#hardware/parts/Call%20this%20number"); await settle(); tell([said, [nodeShown, partServer]]);
        """)
        self.assertEqual((len(said), set(said), name), (2, {"이 주소의 서버나 장비를 지금은 찾을 수 없습니다."}, ["", None]))

    def test_back_closes_an_open_window_before_the_screen_changes(self):
        self.assertEqual(self.run_page("""
          let refuses = true, tries = 0;
          followAddress(true); openView("logs"); await settle();
          dialog = { dispatchEvent: () => { tries += 1; return !refuses; }, close: () => { dialog = null; } };
          back(); await settle(); const asks = [...there(), !!dialog]; refuses = false; back(); await settle(); const closed = [...there(), !!dialog]; back(); await settle(); tell([asks, closed, there(), tries]);
        """), [["logs", "#logs", True], ["logs", "#logs", False], ["overview", ""], 2])

    def test_whoever_keeps_an_unsaved_report_stays_there(self):
        self.assertEqual(self.run_page("""
          followAddress(true); openView("logs"); await settle(); openIncident("0123456789ab"); await settle(); mayLeave = false;
          back(); await settle(); const stays = [...there(), incidentName]; type("#report/incident/ffffffffffff"); await settle(); const other = [...there(), incidentName];
          mayLeave = true; back(); await settle(); tell([stays, other, [...there(), incidentName], asked.length]);
        """), [["report", "#report/incident/0123456789ab", "0123456789ab"], ["report", "#report/incident/0123456789ab", "0123456789ab"], ["logs", "#logs", ""], 3])

    def test_a_report_in_the_background_is_not_thrown_away_by_another_screen(self):
        self.assertEqual(self.run_page("""
          followAddress(true); openIncident("0123456789ab"); await settle(); openView("logs"); await settle(); openView("nodes"); await settle(); back(); await settle(); tell([...there(), incidentName, asked.length]);
        """), ["logs", "#logs", "0123456789ab", 0])

    def test_the_place_on_the_page_comes_back_too(self):
        self.assertEqual(self.run_page("""
          followAddress(true); openView("logs"); await settle(); window.scrollY = 700; showNode("node01"); await settle(); const down = window.scrollY; back(); await settle(); tell([down, there(), window.scrollY]);
        """), [0, ["logs", "#logs"], 700])

    def test_the_wall_ends_when_somebody_goes_back(self):
        self.assertEqual(self.run_page("""
          followAddress(true); openView("logs"); await settle(); openView("overview"); openWall(); await settle(); const on = there(); back(); await settle(); tell([on, there(), wall.open]);
        """), [["overview", "#wall"], ["logs", "#logs"], False])

    def test_a_television_opens_the_wall_whatever_the_address_says(self):
        self.assertEqual(self.run_page("""
          onTelevision = true; type("#logs"); followAddress(true); await settle(); const first = [currentView, wall.open]; type("#settings/people"); await settle(); tell([first, [currentView, wall.open], said]);
        """), [["overview", True], ["overview", True], []])

    def test_nobody_is_led_anywhere_before_signing_in(self):
        self.assertEqual(self.run_page("""
          followAddress(true); openView("logs"); await settle(); inside = false; type("#nodes"); await settle(); const out = there(); inside = true; followAddress(); await settle(); tell([out, there()]);
        """), [["logs", "#nodes"], ["nodes", "#nodes"]])


class InThePage(unittest.TestCase):
    def test_nothing_else_writes_an_address(self):
        """Two that write would lead back and forth."""
        writers = [name for name in re.findall(r'<script (?:type="module" )?src="\./([\w-]+\.js)', INDEX) if re.search(r"(?:replace|push)State\(|location\.hash = ", (ROOT / name).read_text(encoding="utf-8"))]
        self.assertEqual(writers, ["app.js"])
        self.assertLess(max(match.start() for match in re.finditer(r"history\.(?:replace|push)State\(", APP.replace(APP.partition('querySelector("#logoutButton")')[2], ""))), APP.index('\ndocument.querySelectorAll(".nav-item").forEach('))

    def test_the_address_is_told_where_something_opens(self):
        for name, start in (("app.js", "function switchView("), ("parts.js", "function openHardware("), ("settings.js", "function openCare("), ("report_kinds.js", "function openReportKind("), ("incident.js", "async function closeIncident(")):
            body = (ROOT / name).read_text(encoding="utf-8").partition(f"\n{start}")[2].partition("\n}\n")[0]
            self.assertIn("tellAddress();", body, name)

    def test_an_unsaved_report_is_asked_about_on_every_way_out(self):
        self.assertIn("mayLeaveIncident()", INCIDENT.partition("async function closeIncident() {")[2].partition("\n}\n")[0])
        self.assertRegex(ADDRESSES, r"if \(!\(await mayLeaveIncident\(\)\)\) \{\s+stay\(\);")

    def test_the_first_person_and_the_one_who_comes_back_are_led_there(self):
        self.assertRegex(APP, r"(?s)if \(isNewUser\) \{\n +followAddress\(true\);\n +\} else \{.*?followAddress\(\);")


if __name__ == "__main__":
    unittest.main()
