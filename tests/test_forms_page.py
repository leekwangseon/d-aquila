"""Checks of the forms of the page, as text. That every one of them saves in the same way and says what it was filled with."""

from __future__ import annotations

import re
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
