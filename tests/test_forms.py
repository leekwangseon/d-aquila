"""Checks of two people who save in the same form. They need neither root nor Slurm."""

from __future__ import annotations

import errno
import json
from unittest import mock

from fastapi.testclient import TestClient

from backend import d_aquila, forms, hardware
from backend.ledger import Ledger
from tests.test_hardware import server
from tests.test_settings import SettingsFile
from tests.test_upkeep import server as full_server


class Joining(SettingsFile):
    def join(self, mine, before, now, **more):
        join = forms.Join()
        return join.fields(mine, before, now, **more), join.clashes

    def test_what_only_one_of_them_changed_is_no_question(self):
        self.assertEqual(self.join({"a": 1, "b": 5}, {"a": 1, "b": 2}, {"a": 7, "b": 2}), ({"a": 7, "b": 5}, []))
        self.assertEqual(self.join({"a": {"x": 1, "y": 2}}, {"a": {"x": 1, "y": 1}}, {"a": {"x": 9, "y": 1}}), ({"a": {"x": 9, "y": 2}}, []))

    def test_both_changed_the_same(self):
        self.assertEqual(self.join({"a": 3}, {"a": 1}, {"a": 2}), ({"a": 3}, [{"at": [], "now": {"a": 2}, "mine": {"a": 3}}]))
        self.assertEqual(self.join({"a": " x "}, {"a": ""}, {"a": "x"})[1], [])

    def test_lists_take_what_both_did(self):
        self.assertEqual(self.join({"a": ["2", "3", "mine"]}, {"a": ["1", "2", "3"]}, {"a": ["1", "2", "theirs"]}), ({"a": ["2", "theirs", "mine"]}, []))

    def test_what_belongs_together_is_one_question(self):
        done, clashes = self.join({"host": "a", "port": 1, "x": 1}, {"host": "", "port": 1, "x": 1}, {"host": "", "port": 2, "x": 2}, together=[("host", "port")])
        self.assertEqual((done["x"], clashes), (2, [{"at": [], "now": {"host": "", "port": 2}, "mine": {"host": "a", "port": 1}}]))

    def test_rows_that_come_and_go(self):
        rows, join = {name: {"v": 1} for name in "abcd"}, forms.Join()
        mine = {"a": {"v": 1}, "b": {"v": 2}, "d": {"v": 1}, "new": {"v": 1}}  # without c, another b
        now = {"b": {"v": 1}, "c": {"v": 3}, "d": {"v": 1}, "new": {"v": 2}}  # without a, another c
        self.assertEqual(join.rows(mine, rows, now), {"b": {"v": 2}, "d": {"v": 1}, "new": {"v": 1}})
        self.assertEqual([(clash["at"], clash["now"], clash["mine"]) for clash in join.clashes], [(["c"], {"v": 3}, None), (["new"], {"v": 2}, {"v": 1})])

    def test_nonsense_in_before_is_like_nothing(self):
        for before in ({}, None, 3, {"a": None}, {"a": {"b": []}}, {"a": [1, {}]}):
            for now in ({"a": ["x"]}, {"a": {"b": 1}}, {"a": "text"}):
                self.join({"a": ["y"]}, before, now, together=[("a", "q")])
                forms.join_people({"admin_users": ["a"]}, before, now)
                forms.join_warranties({"servers": []}, before, {"servers": [{"name": "x", "tag": "", "until": ""}], "others": []})


class FormTest(SettingsFile):
    """Two people have the same form open. The first one saved already."""

    def setUp(self):
        super().setUp()
        self.start("http://localhost:9090")
        self.names = ["a", "b", "c"]
        self.written = []
        for name, value in {
            "session_user": lambda cookie: cookie, "has_permission": lambda _user, _key: True, "prometheus_test": lambda _address: {"ok": True, "detail": ""}, "nodes": lambda: {"nodes": [{"name": name} for name in self.names], "others": []},
            "audit": lambda *about: self.written.append(about), "hardware_servers": lambda: [{**full_server(name), **server(name), "watts": None, "watts_from": "", "model": "", "vendor": ""} for name in self.names],
        }.items():
            patch = mock.patch.object(d_aquila, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.client = TestClient(d_aquila.app, headers={"Cookie": f"{d_aquila.SESSION_COOKIE}=root", "Origin": "http://testserver"})

    def save(self, path, body, before=None, status=200):
        answer = self.client.post(path, json=body if before is None else {**body, "before": before})
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    def get(self, path):
        return self.client.get(path).json()


class Forms(FormTest):
    def test_the_rules_for_jobs(self):
        was = self.get("/api/job-policy")["policy"]
        self.save("/api/job-policy", {**was, "max_gpu": 4, "allowed_partitions": ["cpu"]}, was)
        now = self.save("/api/job-policy", {**was, "max_cpu": 32, "allowed_partitions": ["gpu"]}, was)["policy"]
        self.assertEqual((now["max_gpu"], now["max_cpu"], now["allowed_partitions"]), (4, 32, ["cpu", "gpu"]))
        self.assertNotIn("before", now)
        answer = self.save("/api/job-policy", {**was, "max_gpu": 2, "max_time_hours": 48}, was, 409)
        self.assertEqual(answer["clash"], [{"at": [], "now": {"max_gpu": 4}, "mine": {"max_gpu": 2}}])
        # What the page needs so that nobody types again: the form of now, and what would be saved.
        self.assertEqual((answer["now"]["policy"], answer["mine"]["max_time_hours"], answer["mine"]["max_cpu"]), (now, 48, 32))
        self.assertEqual(self.get("/api/job-policy")["policy"], now)
        self.assertEqual(self.save("/api/job-policy", answer["mine"], answer["now"]["policy"])["policy"]["max_gpu"], 2)

    def test_an_older_page_saves_as_before(self):
        was = self.get("/api/job-policy")["policy"]
        self.save("/api/job-policy", {**was, "max_gpu": 4})
        self.assertEqual(self.save("/api/job-policy", {**was, "max_cpu": 32})["policy"]["max_gpu"], was["max_gpu"])

    def test_the_place_and_the_addresses(self):
        was = {"name": "", "facility": ""}
        self.save("/api/site", {"name": "One", "facility": ""}, was)
        self.assertEqual(self.save("/api/site", {"name": "", "facility": "Room"}, was)["site"]["name"], "One")
        self.assertEqual(self.save("/api/site", {"name": "Two", "facility": ""}, was, 409)["now"]["site"], {"name": "One", "facility": "Room"})
        for path in ("/api/ondemand", "/api/prometheus/address"):
            before = {"url": d_aquila.ondemand_url() if path == "/api/ondemand" else d_aquila.prometheus_base_url()}
            self.save(path, {"url": "http://192.0.2.1:80"}, before)
            self.assertEqual(self.save(path, {"url": "http://192.0.2.2:80"}, before, 409)["clash"][0]["now"], {"url": "http://192.0.2.1:80"})
            self.save(path, {"url": "http://192.0.2.1:80"}, before)

    def test_people_and_their_roles(self):
        was = self.get("/api/access-model")["access_model"]
        self.save("/api/access-model", {**was, "operator_users": ["bob"]}, was)
        now = self.save("/api/access-model", {**was, "viewer_users": ["carol"]}, was)["access_model"]
        self.assertEqual((now["operator_users"], now["viewer_users"]), (["bob"], ["carol"]))
        answer = self.save("/api/access-model", {**was, "admin_users": [*was["admin_users"], "bob"]}, was, 409)
        self.assertEqual(answer["clash"], [{"at": ["user", "bob"], "now": {"role": "operator"}, "mine": {"role": "admin"}}])
        self.assertEqual((answer["mine"]["operator_users"], answer["mine"]["viewer_users"]), ([], ["carol"]))
        key = next(name for name, who in was["permissions"].items() if "admin" in who and "operator" not in who)
        self.save("/api/access-model", {**now, "permissions": {**now["permissions"], key: ["admin", "operator"]}}, now)
        self.assertIn("operator", self.save("/api/access-model", now, now)["access_model"]["permissions"][key])

    ALARMS = {"smtp_host": "mail.example.com", "smtp_username": "ops@example.com", "smtp_password": "one", "email_recipients": ["a@example.com"]}

    def alarms(self):
        view = self.get("/api/alert-channels")
        fields = d_aquila.AlertChannelsRequest.model_fields
        return {**{key: value for key, value in view["alert_channels"].items() if key in fields or key == "marks"}, "limits": d_aquila.asdict(d_aquila.alert_limits())}

    def test_the_alarms(self):
        was = self.alarms()
        self.save("/api/alert-channels", {**was, **self.ALARMS}, was)
        now = self.save("/api/alert-channels", {**was, "page_url": "http://192.0.2.9:8000", "limits": {**was["limits"], next(iter(was["limits"])): 77}}, was)["alert_channels"]
        self.assertEqual((now["smtp_host"], now["page_url"], now["smtp_password_set"]), ("mail.example.com", "http://192.0.2.9:8000", True))
        self.assertEqual(d_aquila.RUNTIME_CONFIG["alert_channels"]["smtp_password"], "one")
        for key in ("before", "marks"):
            self.assertNotIn(key, d_aquila.RUNTIME_CONFIG["alert_channels"])
        answer = self.save("/api/alert-channels", {**was, "smtp_host": "other.example.com", "smtp_password": "hidden-two", "email_recipients": ["b@example.com"]}, was, 409)
        self.assertEqual([clash["now"]["smtp_host"] for clash in answer["clash"]], ["mail.example.com"])
        self.assertEqual(answer["mine"]["email_recipients"], ["a@example.com", "b@example.com"])
        self.assertNotIn("hidden-two", json.dumps(answer))
        self.assertNotIn('"one"', json.dumps(answer))

    def test_two_passwords_for_the_same_account(self):
        self.save("/api/alert-channels", {**self.alarms(), **self.ALARMS})
        was = self.alarms()
        self.save("/api/alert-channels", {**was, "smtp_password": "two"}, was)
        self.assertEqual(self.save("/api/alert-channels", {**was, "smtp_password": "three"}, was, 409)["clash"][0]["mine"]["smtp_password"], "typed")
        self.save("/api/alert-channels", {**was, "smtp_password": "two"}, was)
        self.save("/api/alert-channels", {**was, "page_url": "http://192.0.2.9"}, was)
        self.assertEqual(d_aquila.RUNTIME_CONFIG["alert_channels"]["smtp_password"], "two")
        with mock.patch.object(d_aquila, "SECRET_KEY", b"another start"):  # Then nobody can say whether it is another one.
            self.save("/api/alert-channels", {**was, "smtp_password": "three"}, was)

    def test_only_who_may_change_the_alarms_hears_of_the_marks(self):
        self.assertTrue(self.alarms()["marks"])
        with mock.patch.object(d_aquila, "has_permission", lambda *_: False):
            self.assertEqual(d_aquila.alert_settings("bob")["alert_channels"]["marks"], {})

    def test_the_warranties(self):
        was = d_aquila.upkeep_view()["warranty"]
        row = lambda name, until, tag="": {"name": name, "tag": tag, "until": until}
        self.save("/api/admin/warranty", {"servers": [row("a", "2030-01-01"), row("b", ""), row("c", "")], "others": [row("leaf1", "2031-01-01")]}, was)
        body = {"servers": [row("a", ""), row("b", "2032-01-01"), row("c", "")], "others": [row("leaf2", "")]}
        now = self.save("/api/admin/warranty", body, was)["warranty"]
        self.assertEqual({item["name"]: item["until"] for item in now["servers"] + now["others"]}, {"a": "2030-01-01", "b": "2032-01-01", "c": "", "leaf1": "2031-01-01", "leaf2": ""})
        body["servers"][0] = row("a", "2029-01-01", "TAG")
        answer = self.save("/api/admin/warranty", body, was, 409)
        self.assertEqual(answer["clash"], [{"at": ["a"], "now": {"until": "2030-01-01"}, "mine": {"until": "2029-01-01"}}])
        self.assertEqual({item["name"]: item["tag"] for item in answer["mine"]["servers"]}["a"], "TAG")

    def test_the_right_version(self):
        self.save("/api/admin/version", {"kind": "kernel", "version": "5"}, {"version": ""})
        self.assertEqual(self.save("/api/admin/version", {"kind": "kernel", "version": "6"}, {"version": ""}, 409)["clash"][0]["now"], {"version": "5"})
        self.save("/api/admin/version", {"kind": "kernel", "version": "6"}, {"version": "5"})

    def test_the_mails_with_reports(self):
        was = self.get("/api/report/settings")
        mine = {key: was[key] for key in ("customer", "company", "person", "phone", "price", "language", "recipients")}
        mails = {kind: {key: row[key] for key in ("when", "hour", "to")} for kind, row in was["mails"].items()}
        body = {**mine, "mails": mails}
        self.save("/api/report/settings", {**body, "customer": "Demo", "mails": {**mails, "check": {**mails["check"], "hour": 3}}}, body)
        now = self.save("/api/report/settings", {**body, "price": 150, "mails": {**mails, "check": {**mails["check"], "to": ["a@example.com"]}}}, body)
        self.assertEqual((now["customer"], now["price"], now["mails"]["check"]["hour"], now["mails"]["check"]["to"]), ("Demo", 150, 3, ["a@example.com"]))
        self.assertNotIn("before", d_aquila.RUNTIME_CONFIG["report"])
        answer = self.save("/api/report/settings", {**body, "mails": {**mails, "check": {**mails["check"], "hour": 5}}}, body, 409)
        self.assertEqual(answer["clash"], [{"at": ["mails", "check"], "now": {"hour": 3}, "mine": {"hour": 5}}])

    def test_the_opinion_in_a_report(self):
        days = {"begin": "2026-11-01", "end": "2026-11-10"}
        with mock.patch.object(d_aquila, "LEDGER", Ledger(self.path.with_name("ledger.db"))):
            self.save("/api/report/note", {**days, "text": "first"}, {"text": ""})
            answer = self.save("/api/report/note", {**days, "text": "second"}, {"text": ""}, 409)
            self.assertEqual((answer["now"]["note"]["text"], answer["mine"]["text"]), ("first", "second"))
            self.assertEqual(self.save("/api/report/note", {**days, "text": "second"}, {"text": "first"})["note"]["text"], "second")

    def test_a_template(self):
        body = {"id": "", "name": "One", "partition": "cpu", "cpu": 1, "gpu": 0, "memory": "1G", "time": "01:00:00", "script": "echo", "requires_approval": True}
        kept = self.save("/api/job-templates", body)["template"]
        self.assertNotIn("before", kept)
        self.save("/api/job-templates", {**kept, "cpu": 2}, kept)
        self.assertEqual(self.save("/api/job-templates", {**kept, "script": "date"}, kept)["template"]["cpu"], 2)
        self.assertEqual(self.save("/api/job-templates", {**kept, "cpu": 3}, kept, 409)["clash"][0]["now"], {"cpu": 2})
        self.save(f"/api/job-templates/{kept['id']}/delete", {})
        self.assertIn("지웠습니다", self.save("/api/job-templates", {**kept, "cpu": 3}, kept, 409)["detail"])
        self.save("/api/job-templates", {**kept, "id": "", "cpu": 3}, kept)

    def test_the_name_of_a_server(self):
        self.save("/api/servers/name", {"name": "a", "label": "First"}, {"label": ""})
        self.assertEqual(self.save("/api/servers/name", {"name": "a", "label": "Other"}, {"label": ""}, 409)["now"], {"label": "First"})
        self.save("/api/servers/name", {"name": "a", "label": "Other"}, {"label": "First"})

    # -- the racks -----------------------------------------------------------

    def racks(self):
        view = d_aquila.hardware_view()
        return view["version"], forms.rack_form(view)

    def arrange(self, version, form, moves=(), status=200, **more):
        body = {**json.loads(json.dumps(form)), **more}
        for row in body["servers"]:
            row.update(dict(moves).get(row["name"], {}), **({"pinned": True} if row["name"] in dict(moves) else {}))
        return self.save("/api/hardware/layout", {**body, "version": version}, form, status)

    def stands(self, view=None):
        return {row["name"]: row["start_u"] for row in (view or d_aquila.hardware_view())["servers"]}

    def test_two_people_move_servers(self):
        version, form = self.racks()
        self.arrange(version, form, {"a": {"start_u": 20}}, labels={"a": "First"})
        view = self.arrange(version, form, {"b": {"start_u": 30}}, labels={"b": "Second"})
        self.assertEqual(self.stands(view), {"a": 20, "b": 30, "c": 5})
        self.assertEqual([row["label"] for row in view["servers"]], ["First", "Second", "c"])

    def test_two_people_move_the_same_server_or_to_the_same_place(self):
        version, form = self.racks()
        self.arrange(version, form, {"a": {"start_u": 20}})
        answer = self.arrange(version, form, {"a": {"start_u": 30}, "b": {"start_u": 21}, "c": {"start_u": 10}}, 409)
        self.assertEqual(sorted((clash["at"][1], clash["now"]["start_u"], clash["mine"]["start_u"]) for clash in answer["clash"]), [("a", 20, 30)])
        self.assertEqual({row["name"]: row["start_u"] for row in answer["mine"]["servers"]}, {"a": 30, "b": 21, "c": 10})
        answer = self.arrange(version, form, {"b": {"start_u": 21}, "c": {"start_u": 10}}, 409)
        self.assertEqual([clash["at"] for clash in answer["clash"]], [["servers", "b"]])
        self.assertEqual({row["name"]: row["start_u"] for row in answer["mine"]["servers"]}, {"a": 20, "b": 3, "c": 10})
        self.assertEqual(self.stands(), {"a": 20, "b": 3, "c": 5})
        # What the page got back can be saved.
        self.save("/api/hardware/layout", {**answer["mine"], "version": answer["now"]["version"]}, forms.rack_form(answer["now"]))
        self.assertEqual(self.stands(), {"a": 20, "b": 3, "c": 10})

    def test_a_rack_that_the_other_one_uses(self):
        version, form = self.racks()
        rack = {"id": "r2", "name": "Two", "units": 42, "pdu_watts": 0}
        self.arrange(version, form, racks=[*form["racks"], rack])
        version, form = self.racks()
        self.arrange(version, form, {"c": {"rack": "r2", "start_u": 40}})
        answer = self.arrange(version, form, status=409, racks=form["racks"][:1])
        self.assertEqual([(clash["at"], clash["mine"]) for clash in answer["clash"]], [(["racks", "r2"], None)])
        answer = self.arrange(version, form, status=409, racks=[form["racks"][0], {**rack, "units": 20}])
        self.assertEqual([rack["units"] for rack in answer["mine"]["racks"]], [42, 42])
        view = self.arrange(version, form, racks=[{**form["racks"][0], "name": "One"}, form["racks"][1]])
        self.assertEqual([(rack["name"], rack["units"]) for rack in view["racks"]], [("One", 42), ("Two", 42)])

    def test_nonsense_in_the_racks(self):
        version, form = self.racks()
        for before in ({}, {"racks": 3, "servers": "x", "labels": []}, {"racks": [3, {"id": None}], "servers": [{"name": []}], "labels": {"a": 3}}):
            self.save("/api/hardware/layout", {**form, "version": "old"}, before)
        self.save("/api/hardware/layout", {**form, "version": "old"}, status=409)  # A page from before the update.
        self.save("/api/hardware/layout", {**form, "version": "old", "servers": [{"name": "a", "start_u": "x"}]}, form, 422)

    # -- when it cannot be written -------------------------------------------

    def test_what_is_not_written_down_does_not_count(self):
        was = self.get("/api/job-policy")["policy"]
        with mock.patch.object(d_aquila.own_files, "save_settings", side_effect=OSError(errno.ENOSPC, "full")):
            for path, body in (("/api/job-policy", {**was, "max_gpu": 1}), ("/api/site", {"name": "One"}), ("/api/servers/name", {"name": "a", "label": "First"}), ("/api/ondemand", {"url": "http://192.0.2.1"})):
                self.save(path, body, status=507)
        self.assertEqual((self.get("/api/job-policy")["policy"], d_aquila.written_site()["name"], hardware.clean_labels(d_aquila.rack_layout()[3])), (was, "", {}))
        self.assertNotEqual(d_aquila.ondemand_url(), "http://192.0.2.1")


class Clusters(FormTest):
    def setUp(self):
        super().setUp()
        self.one = {"id": "1" * 16, "name": "One", "address": "192.0.2.1", "tell": False}
        d_aquila.RUNTIME_CONFIG.update(clusters=[self.one])

    def test_the_name_of_a_cluster(self):
        self.save("/api/clusters/change", {"id": self.one["id"], "name": "Two"}, {"name": "One"})
        self.assertEqual(self.save("/api/clusters/change", {"id": self.one["id"], "name": "Three"}, {"name": "One"}, 409)["now"]["clusters"][0]["name"], "Two")
        self.save("/api/clusters/change", {"id": self.one["id"], "tell": True}, {"tell": False})
