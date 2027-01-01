"""A page that stays open during an update has to notice that the server has another one now."""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import alerts, d_aquila, report, services, slurm_jobs, tasks


ROOT = Path(__file__).resolve().parents[1]


class MarkOfThePage(unittest.TestCase):
    def test_the_page_and_every_answer_have_the_same(self):
        client = TestClient(d_aquila.app)
        page = client.get("/")
        self.assertIn(f'data-page="{d_aquila.PAGE_MARK}"', page.text)
        self.assertEqual(client.get("/index.html").text, page.text)
        self.assertEqual(page.text.replace(d_aquila.PAGE_MARK, "", 1), (ROOT / "index.html").read_text(encoding="utf-8"))
        self.assertIn("no-store", page.headers["cache-control"])
        with mock.patch.object(d_aquila, "session_user", lambda token: None):
            for path, status in (("/api/health", 200), ("/api/auth/me", 200), ("/api/summary", 401)):  # Whoever has to sign in again needs it most.
                answer = client.get(path)
                self.assertEqual((answer.status_code, answer.headers.get("x-aquila-page")), (status, d_aquila.PAGE_MARK), path)

    def test_what_the_browser_has_already_is_not_sent_again(self):
        """All files together are 800 KB. They came anew with every opening and every reload, also through a VPN and on a phone."""
        client = TestClient(d_aquila.app)
        kept = [*(f"/{name}" for name in sorted(d_aquila.PAGE_FILES - {"index.html"})), "/assets/d-aquila.svg", "/vendor/three/three.core.min.js"]
        for path in kept:
            first = client.get(path)
            self.assertEqual((first.status_code, first.headers["cache-control"]), (200, "private, no-cache"), path)  # Kept, but the browser has to ask every time.
            again = client.get(path, headers={"If-None-Match": first.headers["etag"]})
            self.assertEqual((again.status_code, again.content, again.headers["cache-control"]), (304, b"", "private, no-cache"), path)
        for path in ("/", "/index.html"):  # It says which files belong together.
            self.assertIn("no-store", client.get(path).headers["cache-control"], path)
        with tempfile.TemporaryDirectory() as name, mock.patch.object(d_aquila, "ROOT", Path(name)):  # After an update the new one comes at once.
            for words in ("the old one", "the other one"):
                (Path(name) / "app.js").write_text(words, encoding="utf-8")
                answer = client.get("/app.js", headers={"If-None-Match": first.headers["etag"]} if words == "the old one" else {"If-None-Match": answer.headers["etag"]})
                self.assertEqual((answer.status_code, answer.text), (200, words))

    def test_another_one_after_every_change(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for file in d_aquila.PAGE_FILES:
                (folder / file).write_bytes((ROOT / file).read_bytes())
            self.assertEqual(d_aquila.mark_of_page(folder), d_aquila.PAGE_MARK)
            marks = {d_aquila.PAGE_MARK}
            for file in ("index.html", "racks.js", "styles.css"):
                with (folder / file).open("ab") as end:
                    end.write(b"\n")
                marks.add(d_aquila.mark_of_page(folder))
            (folder / "files.js").unlink()
            marks.add(d_aquila.mark_of_page(folder))
        self.assertEqual(len(marks), 5)


class Scripts(unittest.TestCase):
    """The scripts of the page share their names and its parts. The later one would quietly replace what the earlier one calls."""

    def setUp(self):
        self.page = (ROOT / "index.html").read_text(encoding="utf-8")

    def test_no_name_is_declared_twice(self):
        owners: dict[str, list[str]] = {}
        for file in re.findall(r'<script src="\./(\w+\.js)', self.page):
            for name in re.findall(r"^(?:async )?(?:function\*?|const|let|var|class) (\w+)", (ROOT / file).read_text(encoding="utf-8"), re.M):
                owners.setdefault(name, []).append(file)
        self.assertGreater(len(owners), 300)
        self.assertEqual({name: files for name, files in owners.items() if len(files) > 1}, {})

    def test_no_part_of_the_page_has_the_id_of_another(self):
        ids = re.findall(r'\sid="([^"]+)"', self.page)
        self.assertEqual({name for name in ids if ids.count(name) > 1}, set())

    def test_every_file_of_the_page_can_be_fetched(self):
        files = set(re.findall(r'(?:src|href)="\./([\w-]+\.(?:js|css))', self.page))
        self.assertEqual(files - d_aquila.PAGE_FILES, set())
        windows = [(ROOT / "scripts" / name).read_text(encoding="utf-8") for name in ("package-windows.ps1", "package-windows-setup.ps1")]
        self.assertEqual({file for file in d_aquila.PAGE_FILES for script in windows if f'"{file};.' not in script}, set())

    def test_the_picture_of_the_racks_comes_with_the_first_look_at_them(self):
        """It takes a second place on the graphics card. Whoever only opens the overview does not wait for it."""
        self.assertEqual(self.page.count("hardware3d.js"), 0)
        later = {file for name in re.findall(r'<script src="\./([\w-]+\.js)', self.page) for file in re.findall(r'\bimport\("\./([\w-]+\.js)"\)', (ROOT / name).read_text(encoding="utf-8"))}
        self.assertEqual(later, {"hardware3d.js"})
        self.assertLessEqual(later, d_aquila.PAGE_FILES)
        opening = (ROOT / "parts.js").read_text(encoding="utf-8").partition("\nfunction openHardware() {")[2].partition("\n}")[0]
        self.assertRegex(opening, r'if \(hardTab === "racks"\) \{\s*bringRackScene\(\);')

    def test_without_slurm_no_box_speaks_of_it(self):
        """Most clusters that this page shows may have another way to share their servers, or none."""
        def box(name: str) -> str:
            return self.page[:self.page.index(f'id="{name}"')].rpartition("<article")[2].partition(">")[0]

        for name in ("jobFlowChart", "allocationChart", "nodeStateChart", "nodeStateDonut", "jobCountChart", "nodeHistoryChart"):
            self.assertIn("needs-slurm", box(name), name)
        for name in ("nodeSpreadChart", "busiestTitle"):  # One server has nothing to differ from.
            self.assertIn("needs-many", box(name), name)
        self.assertRegex(self.page, r'class="nav-item needs-slurm" type="button" data-view="jobs"')
        styles = (ROOT / "styles.css").read_text(encoding="utf-8")
        self.assertRegex(styles, r"body\.without-slurm \.needs-slurm,[^{}]*\{\s*display: none;")


class Programs(unittest.TestCase):
    def test_no_name_is_written_twice(self):
        """The later function would quietly take the place of the one before, in a module as well as in a class."""
        twice = {}
        for file in sorted((ROOT / "backend").glob("*.py")):
            tree = ast.parse(file.read_text(encoding="utf-8"))
            for place in (tree, *(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef))):
                names = [node.name for node in place.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not any(isinstance(mark, ast.Attribute) and mark.attr == "setter" for mark in node.decorator_list)]
                twice.update({(file.name, getattr(place, "name", ""), name): names.count(name) for name in names if names.count(name) > 1})
        self.assertEqual(twice, {})


class LinesOfAScript(unittest.TestCase):
    """The page moves #SBATCH lines into its form, and the server counts what they ask for. Both have to read the same in them."""

    def test_both_know_the_same_options(self):
        words = (ROOT / "directives.js").read_text(encoding="utf-8")
        short = re.search(r"DIRECTIVE_NAMES = \{(.*?)\};", words, re.S).group(1)
        self.assertEqual(dict(re.findall(r'(\w): "([\w-]+)"', short)), slurm_jobs.SHORT_OPTIONS)
        gpus = re.search(r"GPU_DIRECTIVES = \[(.*?)\];", words).group(1)
        self.assertEqual(set(re.findall(r'"([\w-]+)"', gpus)), slurm_jobs.GPU_OPTIONS)
        memory = re.search(r"MEMORY_DIRECTIVES = \{(.*?)\};", words).group(1)
        self.assertEqual({field: name for name, field in re.findall(r'"?([\w-]+)"?: "(\w+)"', memory)}, slurm_jobs.MEMORY_OPTIONS)

    def test_every_value_of_the_form_is_known_to_the_server(self):
        fields = re.search(r"SCRIPT_FIELDS = \[(.*?)\];", (ROOT / "directives.js").read_text(encoding="utf-8")).group(1)
        self.assertEqual(set(re.findall(r'"(\w+)"', fields)) - set(d_aquila.SubmitRequest.model_fields), set())


class TheField(unittest.TestCase):
    """The field at the top finds screens by the names that are in the menu."""

    def test_every_word_for_a_screen_belongs_to_one_of_the_menu(self):
        views = set(re.findall(r'class="nav-item[^"]*" type="button" data-view="(\w+)"', (ROOT / "index.html").read_text(encoding="utf-8")))
        table = re.search(r"^const FIND_WORDS = \{\n(.*?)^\};", (ROOT / "find.js").read_text(encoding="utf-8"), re.M | re.S).group(1)
        self.assertGreater(len(views), 8)
        self.assertEqual(set(re.findall(r"(\w+): t\(", table)) - views, set())

    def test_long_lists_get_more_time_than_the_rest(self):
        """Slurm may take ten seconds (COMMAND_TIMEOUT), and the page asks again after fifteen."""
        page = (ROOT / "app.js").read_text(encoding="utf-8")
        for path in ("/api/nodes", "/api/jobs"):
            limit = int(re.search(rf'load(?:Optional|Where)\([^"]*"{path}", .*?, (\d+)\)', page).group(1))
            self.assertTrue(10000 < limit < 15000, path)

    def test_nobody_asks_for_jobs_without_slurm(self):
        """The answer would be an error every fifteen seconds, and the search would say that the jobs are missing."""
        self.assertIn('loadWhere(usesSlurm(), "/api/jobs"', (ROOT / "app.js").read_text(encoding="utf-8"))
        self.assertIn("latestJobError && usesSlurm()", (ROOT / "find.js").read_text(encoding="utf-8"))

    def test_every_way_to_the_files_is_left_out_for_root(self):
        page = (ROOT / "index.html").read_text(encoding="utf-8")
        ways = [tag for tag in re.findall(r"<button[^>]*>", page) if 'data-view="files"' in tag or re.search(r'id="(?:openJupyter|browseWorkdir|openServerScript)"', tag)]
        self.assertEqual((len(ways), [tag for tag in ways if "own-files" not in tag]), (4, []))
        self.assertIn("job.workdir && opensFiles()", (ROOT / "jobs.js").read_text(encoding="utf-8"))


class TheMenu(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_last_entry_is_in_sight_as_long_as_there_is_something_to_leave_out(self):
        """With twelve entries in English the settings were cut off on a screen of 1440 points."""
        fit = re.search(r"^function fitMenu\(\) {.*?^}", (ROOT / "app.js").read_text(encoding="utf-8"), re.M | re.S)[0]
        done = subprocess.run(["node", "-"], input=f"""
          let room = 0; const needs = [1500, 1300, 1200, 850, 800];
          const menuBar = {{ dataset: {{}} }}, menuList = {{ get clientWidth() {{ return room; }}, get scrollWidth() {{ return Math.max(room, needs[menuBar.dataset.less]); }} }};
          {fit}
          console.log(JSON.stringify([1600, 1299, 900, 700, 1600].map((wide) => {{ room = wide; fitMenu(); return menuBar.dataset.less; }})));
        """, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(json.loads(done.stdout), [0, 2, 3, 4, 0])
        for step in range(1, 5):  # Every step has something that goes.
            self.assertIn(f'[data-less="{step}"]', (ROOT / "styles.css").read_text(encoding="utf-8"))


class SigningIn(unittest.TestCase):
    def test_the_button_rests_while_a_password_is_checked(self):
        """Refusing a wrong one takes seconds, and backend/login_guard.py counts every question. The fifth shuts the person out for ten minutes."""
        handler = re.search(r'^loginForm\?\.addEventListener\("submit".*?^\}\);', (ROOT / "app.js").read_text(encoding="utf-8"), re.M | re.S).group(0)
        self.assertRegex(handler, r'(?s)button\.disabled = true;.*apiPost\("/api/auth/login".*?\}\)\.finally\(\(\) => \{ button\.disabled = false; \}\);')


class SigningOut(unittest.TestCase):
    def test_the_page_says_so_only_after_the_server_did_it(self):
        """The page cannot reach the cookie. After a lost request the next person would be inside by loading the page again."""
        handler = re.search(r'querySelector\("#logoutButton"\)\?\.addEventListener\(.*?^\}\);', (ROOT / "app.js").read_text(encoding="utf-8"), re.M | re.S).group(0)
        self.assertNotIn("finally", handler)
        failed, _, done = handler.partition("catch (error) {")[2].partition("\n  }\n")
        self.assertIn("return;", failed)
        self.assertNotIn("showLogin", failed)
        self.assertIn("showLogin", done)
        # Names of servers and people stayed in the covered page, for whoever sat down there next.
        self.assertRegex(done, r"(?s)if \(isBusy\(\)\) return;.*loadAgain\(\);")


class LateAnswers(unittest.TestCase):
    """What was asked before a change may come after it, and must not put on the screen again what is gone."""

    def test_every_change_in_the_settings_turns_older_answers_away(self):
        """loadCare() asks every 15 seconds, waits up to 30, and throws away what was asked at an earlier careTurn."""
        found = 0
        for file in ("settings.js", "gear.js", "pauses.js"):
            lines = (ROOT / file).read_text(encoding="utf-8").splitlines()
            for number, line in enumerate(lines):
                near = "\n".join(lines[max(number - 2, 0):number + 2])
                # saveForm() does it for every form, and the names of the accounts are only read.
                if re.match(r"\s*careData\.(?!accounts)[\w.]+ = ", line) and "take: (answer) => {" not in near:
                    self.assertIn("careTurn += 1", near, f"{file}:{number + 1}")
                    found += 1
        self.assertGreater(found, 6)

    def test_the_settings_say_when_nothing_newer_came(self):
        """Somebody presses "다시 점검" and the check fails. What stands there from before must not pass for its result."""
        settings = (ROOT / "settings.js").read_text(encoding="utf-8")
        load = re.search(r"^async function loadCare\(.*?^\}", settings, re.M | re.S).group(0)
        self.assertRegex(load, r"(?s)careLate\[name\] = stays \? answer\.failed : \"\";.*drawCare\(\);")
        self.assertRegex(settings, r'put\("careOld", careLate\[')
        self.assertIn('id="careOld"', (ROOT / "index.html").read_text(encoding="utf-8"))

    def test_the_backup_card_names_every_kind_of_record(self):
        """A copy without one of them is not a good one, and people read what it lacks, not the name of a file."""
        settings, backend = (ROOT / "settings.js").read_text(encoding="utf-8"), "".join(path.read_text(encoding="utf-8") for path in (ROOT / "backend").glob("*.py"))
        named = re.search(r"const RECORDS = \{(.*?)\}", settings).group(1)
        self.assertEqual(set(re.findall(r'"(\w+\.sqlite3)"', named)), set(re.findall(r'GENERATED_DIR / "(\w+\.sqlite3)"', backend)))
        draw = re.search(r"^function drawBackups\(.*?^\}", settings, re.M | re.S).group(0)
        self.assertLess(draw.index('missing ? careVerdict("warn"'), draw.index('newest ? careVerdict("ok"'))
        self.assertRegex(settings, r'missingIn\(newest\) \? \["warn"')

    def test_the_names_of_the_accounts_are_asked_for_again(self):
        """While LDAP was away the list was short, and stayed so until somebody loaded the page again."""
        load = re.search(r"^async function loadAccounts\(\) {\n(.*?)^}", (ROOT / "settings.js").read_text(encoding="utf-8"), re.M | re.S).group(1)
        self.assertNotIn("if (careData.accounts) return", load)
        self.assertRegex(load, r"if \(performance\.now\(\) < accountsNext\) return;\n\s*accountsNext = performance\.now\(\) \+ 300_000;")
        self.assertRegex(load, r"(?s)catch {\n\s*accountsNext = performance\.now\(\) \+ 60_000;[^\n]*\n\s*}\s*$")

    def test_the_next_name_stays_while_the_one_before_is_checked(self):
        add = re.search(r"^async function addPerson\(\) \{\n(.*?)^\}", (ROOT / "settings.js").read_text(encoding="utf-8"), re.M | re.S).group(1)
        self.assertRegex(add, r'(?s) await .*\n  if \(input\.value\.trim\(\) === typed\) input\.value = "";')

    def test_a_report_keeps_what_was_saved_while_an_older_answer_was_on_its_way(self):
        script = (ROOT / "incident.js").read_text(encoding="utf-8")
        for start in (r"async function loadIncident\(\)", r"async function renewIncident\(\)"):
            ask = re.search(rf"^{start} \{{\n(.*?)^\}}", script, re.M | re.S).group(1)
            self.assertRegex(ask, r"(?s)before\] = \[.*incidentData\];.* await apiGet.*incidentData [!=]== before.*takeIncident\(answer\)", start)

    def test_past_jobs_are_those_of_the_days_that_were_chosen_last(self):
        ask = re.search(r"^async function loadPastJobs\(\) \{\n(.*?)^\}", (ROOT / "jobs.js").read_text(encoding="utf-8"), re.M | re.S).group(1)
        self.assertRegex(ask, r"(?s)const turn = \+\+pastTurn;.* await .*if \(turn !== pastTurn\) return;.*pastJobs = answer;")


class LongLists(unittest.TestCase):
    """Three thousand jobs or five hundred servers held a slow PC for a second, every fifteen seconds."""

    def script(self, name: str) -> str:
        return (ROOT / name).read_text(encoding="utf-8")

    def test_the_tables_of_jobs_are_short_and_say_how_many_more_there_are(self):
        jobs = self.script("jobs.js")
        self.assertEqual(len(re.findall(r"^ +putJobs\(table, rows, \(job\) => \[", jobs, re.M)), 3)
        self.assertNotIn("table.innerHTML", jobs)
        body = re.search(r"^function putJobs\(.*?\{\n(.*?)^\}", jobs, re.M | re.S).group(1)
        self.assertIn("rows.slice(0, JOB_ROWS)", body)
        self.assertIn("t`작업 ${rows.length}개 중 ${JOB_ROWS}개만 표시합니다.", body)
        self.assertIn("pastJobs.total > pastJobs.jobs.length ? t`", jobs)  # The server keeps the rest for itself.
        self.assertEqual(len(re.findall(r"\bolder\b", jobs)), 3)

    def test_the_table_of_all_servers_is_short_until_somebody_asks_for_the_rest(self):
        parts = self.script("parts.js")
        self.assertIn("(all ? rows : rows.slice(0, PART_ROWS)).map(", parts)
        self.assertIn('data-part-fold="servers">${more}</button>', parts)

    def test_cards_that_nobody_sees_are_not_drawn_but_can_be_found(self):
        self.assertIn('list.classList.toggle("many", ', self.script("app.js"))
        self.assertRegex(self.script("styles.css"), r"\.many \.node-card \{\s*content-visibility: auto;")


class Keyboard(unittest.TestCase):
    """Whoever moves through the page with the keyboard keeps the place."""

    def setUp(self):
        page = (ROOT / "index.html").read_text(encoding="utf-8")
        self.scripts = {name: (ROOT / name).read_text(encoding="utf-8") for name in re.findall(r'<script (?:type="module" )?src="\./([\w-]+\.js)', page)}
        self.scripts["index.html"] = page
        self.all = "\n".join(self.scripts.values())

    def test_lists_that_come_again_every_few_seconds_write_only_what_is_new(self):
        for name in ("rackDetail", "rackDiskList", "storageServers", "healthSignals", "powerSources", "powerEventList", "jobDialogState", "jobDialogFacts", "jobDialogActions", "jobDialogTasks"):
            self.assertIn(f'put("{name}", ', self.all, name)
        for name in ("rackDetail", "rackDiskList", "storageServers", "healthSignals", "powerSources", "powerEventList", "jobUserFilter", "myApprovals"):
            self.assertNotRegex(self.all, rf'"#?{name}"\)\.(?:innerHTML|replaceChildren)', name)  # put() would not know of it.

    def test_the_keyboard_goes_to_what_took_the_place_of_the_old(self):
        page = self.scripts["app.js"]
        watch = page.partition("new MutationObserver(")[2].partition(".observe(document.body, { childList: true, subtree: true })")[0]
        self.assertIn("if (nobodyIsAnywhere()) returnKeyboard(place);", watch)
        self.assertRegex(page, r'addEventListener\("close", .*\n.*returnKeyboard\(cameFrom\.get\(target\)\)')

    def test_escape_closes_every_form_that_opens_in_the_page(self):
        for name, form, close in (("pauses.js", 'element("pauseForm")', "closeForm("), ("clusters.js", 'element("clusterAddForm")', "openClusterAdd(false)"), ("names.js", "nameBox", "closeName()")):
            script = self.scripts[name]
            self.assertRegex(script, re.escape(form) + r'\.addEventListener\("keydown", \(event\) => \{\s*if \(event\.key === "Escape"\) ' + re.escape(close), name)
            self.assertIn(f"rememberOpener({form})", script)
            self.assertIn(f"closeForm({form})", script)

    def test_every_head_of_a_table_says_what_it_is_the_head_of(self):
        for name, text in self.scripts.items():
            self.assertEqual([head for head in re.findall(r"<th(?=[ >])[^>]*>", text) if ' scope="' not in head], [], name)

    def test_the_keyboard_never_goes_to_a_button_that_does_something_to_another_thing(self):
        """Somebody else decided the request on which it was. The next Enter must not approve the one below, which nobody read."""
        page, buttons = self.scripts["app.js"], re.findall(r"<(?:button|a)\b(?:\$\{[^}]*\}|[^>$])*>", self.all)
        harmless = re.search(r"^const ONLY_OPENS = '(.*)';", page, re.M)[1].split(", ")
        back = re.search(r"^function returnKeyboard\(.*?^\}", page, re.M | re.S)[0]
        self.assertIn("near && opens ? all[Math.min(index, all.length - 1)] : null", back)
        self.assertIn("same.length === 1 && alone && (near || opens) ? same[0]", back)  # Two buttons "delete" say the same, and then one of them is gone.
        self.assertRegex(back, r"else if \(near\) standAt\(host\);")
        acts = [button for button in buttons if re.search(r"data-(?:approval|submit-approval|template|remove|take|forget|array|let-go|gear-out|cluster-do|job-action)\b", button)]
        self.assertGreater(len(acts), 9)
        for button in acts:
            for one in harmless:
                name = re.search(r"[\w-]+", one)[0]
                self.assertNotRegex(button, rf"[\s\"]{name}[\s\"=>]", button)

    def test_the_gpus_of_the_jobs_are_counted_as_in_the_overview(self):
        """A job on 7 of 14 slices (MIG) says 7 GPUs, and the overview 1 of 2 cards."""
        tile = re.search(r'\{ key: "gpu", label: t\("쓰는 GPU"\).*', self.all)[0]
        self.assertIn("value: now.nodesKnown ? now.gpuAlloc : null", tile)
        self.assertNotIn('sumOf(running, "gpus")', self.all)


class LookingBack(unittest.TestCase):
    """Nothing old may be taken for now."""

    page, script, charts, styles = ((ROOT / name).read_text(encoding="utf-8") for name in ("index.html", "dashboards.js", "charts.js", "styles.css"))

    def part(self, name: str) -> str:
        return re.search(rf"^(?:async )?function\*? {name}\(.*?^}}", self.script, re.M | re.S).group(0)

    def run_page(self, names: str, commands: str):
        """These functions of the page, with the little that they need of the rest."""
        parts = [re.search(rf"^(?:async )?function {name}\(.*?^}}", self.script, re.M | re.S).group(0) for name in names.split()]
        source = """
          const t = (texts, ...values) => (typeof texts === "string" ? texts : texts.raw.reduce((all, text, index) => all + values[index - 1] + text));
          const MOMENT_DAYS = 90; let [moment, graphRange, moved] = [null, null, null]; const [serverSeconds, moveMoment] = [() => 100 * 86400, (then) => { moved = then; }];
          const looksBack = () => true; const fromServer = (text) => text; const roughSpan = (seconds) => `${seconds / 3600}h`; const formatWhen = (time) => time / 1000;
          const tell = (value) => console.log(JSON.stringify(value));
        """
        done = subprocess.run(["node", "-"], input="\n".join([source, *parts, commands]), capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return json.loads(done.stdout)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_troubles_that_began_together_are_one_bar_and_the_short_ones_lie_on_top(self):
        self.assertEqual(self.run_page("barsThen", """
          const row = (title, since, ended, urgent = false) => ({ title, since, ended, urgent });
          const isInReach = () => true;
          tell(barsThen({ start: 1000, end: 2000, troubles: [row("old", 200, 1300), row("a", 1500, 1501), row("b", 1505, null, true), row("last", 2000, null)] }).map(({ place, rows, wide, urgent }) => [place, rows.length, wide, urgent]));
        """), [[50, 2, 50, True], [0, 1, 30, False], [99, 1, 1, False]])

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_a_bar_leads_to_a_trouble_whose_graphs_are_still_there(self):
        """One that began before the oldest graphs would swallow every press, and with it those that began soon after the first day shown."""
        self.assertEqual(self.run_page("barsThen", """
          const isInReach = (time) => time >= 1000;
          const row = (title, since) => ({ title, since, ended: null, urgent: false });
          const leads = (...troubles) => barsThen({ start: 1000, end: 2000, troubles }).map(({ rows, lead }) => [rows.length, lead?.title ?? null]);
          tell([leads(row("old", 200)), leads(row("old", 200), row("new", 1005)), barsThen({ start: 1500, end: 2000, troubles: [row("before", 1200)] })[0].lead.title]);
        """), [[[1, None]], [[2, "new"]], "before"])

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_only_a_bar_that_leads_somewhere_can_be_pressed(self):
        shown = self.run_page("barsThen drawTroublesThen", """
          const isInReach = (time) => time >= 1000, escapeHtml = (text) => text, shown = {}, parts = {};
          const element = (id) => (parts[id] ||= {}), setText = (id, text) => { shown[id] = text; }, put = (id, html) => { shown[id] = html; };
          const row = (title, since) => ({ title, since, ended: null, urgent: false });
          const draw = (more, ...troubles) => { moment = { troubles: { start: 1000, end: 2000, number: troubles.length, troubles, ...more } }; drawTroublesThen(); return [shown["#troublesThenText"], (shown.troublesThenBars.match(/<(button|span) /g) || []).join("")]; };
          tell([draw({}, row("old", 200)), draw({}, row("old", 200), row("new", 1500)), draw({ unread: "voll" }), draw({ unread: "voll" }, row("new", 1500)), draw({})]);
        """)
        press = " 막대를 누르면 그때의 그래프가 나옵니다."
        self.assertEqual(shown, [
            ["이 기간의 장애 1건입니다.", "<span "], [f"이 기간의 장애 2건입니다.{press}", "<span <button "], ["이 기간의 장애를 불러오지 못했습니다. voll", ""],
            [f"이 기간의 장애 1건입니다.{press} 빠진 기록이 있을 수 있습니다. voll", "<button "], ["이 기간에 기록된 장애가 없습니다.", ""]])

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_what_could_not_be_read_is_asked_for_again(self):
        """The answer comes also while Prometheus is away, with what the ledger knows. It must not stay for good, and the bar has to say that something is missing."""
        self.assertEqual(self.run_page("fetchGraphs lackOf", """
          let [graphRequest, currentView, graphsSettled, graphData, pastData, recordsSince, answer] = [0, "graphs", "", null, null, null, null];
          const RANGE_VIEWS = new Set(["graphs"]), nodeGraphs = new Map(), document = { querySelector: () => ({ classList: { remove() {} } }) };
          const graphsAreLive = () => false, nodeMetrics = () => ["cpu"], sayGraphTrouble = () => {}, drawMoment = () => {};
          let [asked, again] = [0, 0]; const askTroublesThen = () => { again += 1; };
          const apiGet = async (path) => { asked += path.includes("/nodes"); return path.includes("/nodes") ? answer : { since: 5 }; };
          (async () => {
            [graphRange, moment] = [{ start: 86400, end: 2 * 86400 }, { trouble: "", troubles: { failed: "x" } }];
            const seen = [];
            for (answer of [{ nodes: {}, error: "weg", away: true }, { nodes: {}, unread: "voll" }, { nodes: {}, error: "nie da" }, { nodes: { a: [1] } }, { nodes: { a: [2] } }]) { await fetchGraphs(); seen.push([asked, moment.trouble]); }
            tell([seen, again, nodeGraphs.get("cpu").nodes.a]);
          })();
        """), [[[1, "Prometheus가 답하지 않아 빠진 기록이 있을 수 있습니다. 답하면 저절로 채워집니다."], [2, "빠진 기록이 있을 수 있습니다. voll"], [3, ""], [4, ""], [4, ""]], 5, [1]])

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_time_before_and_after_ends_where_the_records_do(self):
        self.assertEqual(self.run_page("stepMoment", """
          const day = 86400; const step = (begin, end, way) => { graphRange = { start: begin * day, end: end * day }; stepMoment(way); return [moved.begin / day, moved.end / day]; };
          tell([step(93, 100, -1), step(93, 100, 1), step(15, 45, -1), step(80, 95, 1)]);
        """), [[86, 93], [93, 100], [10, 40], [85, 100]])

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_picture_of_all_servers_says_what_a_cell_is_and_since_when(self):
        self.assertEqual(self.run_page("aboutCells", """
          tell([[{ start: 0, step: 14400, count: 4, nodes: { a: [null, null, 1, 2] } }, false], [{ start: 0, step: 14400, count: 2, nodes: { a: [1, 2] } }, true], [{ start: 0, step: 540, count: 2, hourly: 540, nodes: {} }, false]].map((all) => aboutCells(...all)));
        """), ["한 칸은 4h의 평균입니다. 여기에는 28800부터의 값이 있습니다.", "한 칸은 4h 가운데 가장 높은 값입니다.", "540까지는 한 시간에 값이 하나씩이고, 그 바로 뒤는 한 시간까지 비어 있을 수 있습니다."])

    def test_the_live_buttons_come_first_and_stay_the_choice_of_the_browser(self):
        self.assertLess(self.page.index('id="rangePicker"'), self.page.index('id="pastButton"'))
        self.assertRegex(self.page, r'<form class="past-picker" id="pastPicker" hidden>')
        self.assertEqual(re.findall(r'data-days="(\d+)"', self.page), ["1", "7", "30", "90"])
        self.assertEqual(re.findall(r'localStorage\.setItem\("graphRange", [^\n]*', self.script), ['localStorage.setItem("graphRange", name);'])
        self.assertIn('if (!moment) localStorage.setItem("graphRange", name);', self.part("setRange"))

    def test_a_chosen_time_is_asked_for_by_its_begin_and_its_end(self):
        self.assertIn("start=${graphRange.start}&end=${graphRange.end}", self.part("fetchGraphs"))
        self.assertIn("/api/history/troubles?start=${range.start}&end=${range.end}", self.part("askTroublesThen"))

    def test_a_bar_says_from_when_to_when_and_leads_back(self):
        bar = re.search(r'<div class="moment" id="moment" hidden>.*?\n        </div>', self.page, re.S).group(0)
        self.assertEqual(re.findall(r'<button[^>]* id="(\w+)"', bar), ["momentEarlier", "momentLater", "momentBack", "momentNow"])
        self.assertIn("t`지난 기록: ${day(graphRange.start)} ~ ${day(Math.min(graphRange.end, serverSeconds()))}`", self.part("drawMoment"))
        self.assertIn("if (!RANGE_VIEWS.has(view)) leaveMoment();", self.part("openDashboard"))

    def test_lines_of_another_time_are_out_of_sight_until_the_new_ones_are_there(self):
        self.assertIn('chart.classList.add("waits")', self.part("forgetGraphs"))
        self.assertRegex(self.styles, r"\.chart\.waits \{\s*visibility: hidden;")
        self.assertEqual(self.charts.count('this.host.classList.remove("waits");'), 2)  # Lines, and the picture of all servers.

    def test_what_only_knows_now_says_so(self):
        for name in ("overview", "resource", "node", "power"):
            # The tiles are a grid. In it the sign would be a tile of its own, as large as the others.
            self.assertIn(f'<div data-now><div id="{name}Stats"></div></div>', self.page)
        self.assertEqual(len(re.findall(r"<div[^>]* data-now", self.page)), 4)
        views = dict(re.findall(r'data-view-panel="(\w+)">(.*?)(?=<section class="view|\Z)', self.page, re.S))
        self.assertEqual({view: text.count("<h2 data-now>") for view, text in views.items() if "<h2 data-now>" in text}, {"overview": 6, "resources": 2, "nodes": 2, "power": 5})
        self.assertEqual(self.page.count("<h2 data-now>"), 15)
        self.assertRegex(self.styles, r"\.looking-back \[data-now\]:is\(h2\)::after,\n\.looking-back div\[data-now\]::before \{\n  content: var\(--now-sign\);")
        self.assertIn("points: []", re.search(r"^const tiles = .*$", self.script, re.M).group(0))
        self.assertEqual(re.findall(r'Charts\.stats\(document\.querySelector\("#(\w+)"\)', self.script), ["jobStats"])  # That screen has no past.


class CodesOfTheReport(unittest.TestCase):
    """The server sends codes and report.js has the words. A code without words would leave a gap on paper."""

    def words(self, name: str) -> set[str]:
        page = (ROOT / "report.js").read_text(encoding="utf-8")
        table = re.search(rf"^const {name} = \{{\n(.*?)^\}};", page, re.M | re.S).group(1)
        return set(re.findall(r'(?:^|[,{] ?|^  )"?([\w.-]+)"?: (?:t[(`]|\(\{|\(\) =>)', table, re.M))

    def test_every_code_has_its_words(self):
        source = (ROOT / "backend/report.py").read_text(encoding="utf-8")
        gaps = re.search(r"^def missing\(.*?^    return rows$", source, re.M | re.S).group(0)
        codes = {code for call in re.findall(r'tell\("\w+", (.*)\)', gaps) for code in re.findall(r'"((?:[a-z]+-)+[a-z]+)"', call)}
        self.assertGreater(len(codes), 15)
        self.assertEqual(codes - self.words("REPORT_MISSING"), set())
        self.assertEqual({rule.code for rule in report.RULES if rule.urgent != "plan"} - self.words("REPORT_REASONS"), set())
        self.assertEqual({kind for kind in alerts.PROBLEMS if not kind.startswith(("cluster.", "warranty."))} - self.words("REPORT_TROUBLES"), set())

    def test_every_change_has_a_name(self):
        """The change log and the report show them. A new one needs its words in AUDIT_NAMES of logs.js."""
        source = (ROOT / "backend/d_aquila.py").read_text(encoding="utf-8")
        actions = set(re.findall(r'\baudit\(\s*"([\w.]+)"', source)) | set(re.findall(r'save_upkeep\(user, "([\w.]+)"', source))
        self.assertGreater(len(actions), 20)
        self.assertEqual(actions - set(report.names_of_actions()), set())
        self.assertIs(report.names_of_actions(), report.names_of_actions())  # The change log asks for every line, and the file is large.

class Troubles(unittest.TestCase):
    """troubles.js knows what to do about each kind of problem, and puts the words of Slurm into plain ones."""

    script = (ROOT / "troubles.js").read_text(encoding="utf-8")

    def test_only_kinds_that_there_are(self):
        named = set(re.findall(r'"((?:node|slurm|server|service|memory|gpu|room|disk|part|storage|link|clock|target|aquila|cluster)\.[a-z]+)"', self.script))
        self.assertGreater(len(named), 10)
        self.assertLessEqual({"service.failed", "server.restarted", "memory.out"}, named)
        self.assertEqual(named - set(alerts.PROBLEMS), set())

    def test_what_stopped_inside_a_server_leads_to_that_server(self):
        """The page about services has only those that somebody chose to watch."""
        pattern = re.search(r'if \(/(.*)/\.test\(kind\)\) return toSettings\("services"\);', self.script)[1]
        self.assertEqual({kind for kind in alerts.PROBLEMS if re.match(pattern, kind)}, {*services.KINDS, *tasks.KINDS})

    def test_the_sentence_that_the_page_takes_apart(self):
        pattern = re.search(r"const found = /(\^.*\$)/s\.exec\(detail\)", self.script)[1]
        for state, reason in (("IDLE+DRAIN", "disk check"), ("DOWN*", "(null)"), ("DOWN+NOT_RESPONDING", "Not responding")):
            found = alerts.judge_nodes([{"name": "node01", "state": state, "reason": reason}])
            for problem in found.bad:
                parts = re.match(pattern, problem.detail, re.S)
                self.assertEqual((parts[2], parts[3]), (state, None if reason == "(null)" else reason), problem.detail)

    def test_a_pause_is_counted_by_the_clock_of_the_server(self):
        """It ends when the server says so. With a PC two hours ahead, "one hour" kept every alarm quiet for three."""
        pauses = (ROOT / "pauses.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"Date\.now\(\)|new Date\(\)", pauses), [])
        self.assertIn("serverSeconds()", pauses)


class ScriptOrderTests(unittest.TestCase):
    def test_no_file_uses_at_once_what_comes_only_later(self):
        # Such a file stops in the middle when the page loads, and nothing of it works.
        page = (ROOT / "index.html").read_text(encoding="utf-8")
        names = re.findall(r'<script src="\./([\w.-]+\.js)', page)
        self.assertIn("settings.js", names)
        for name in names[:names.index("settings.js")]:
            self.assertNotRegex((ROOT / name).read_text(encoding="utf-8"), r"(?m)^(element|put|putRows)\(", name)


if __name__ == "__main__":
    unittest.main()
