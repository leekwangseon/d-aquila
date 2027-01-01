"""Checks of the screen for administrators: what needs attention, versions and warranties. They need neither root nor Slurm."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import alerts, d_aquila, inspection, upkeep


def server(name, model="R760", **values):
    return {"name": name, "label": name, "vendor": "Dell Inc.", "model": model, "serial": "", "virtual": False, "kind": "slurm", "state": "IDLE", "condition": "idle", "versions": {}, **values}


class Versions(unittest.TestCase):
    def test_the_most_common_version_is_the_right_one(self):
        servers = [server(f"n{number}", versions={"kernel": "5.14.0-503" if number < 4 else "5.14.0-427"}) for number in range(1, 5)]
        row, = upkeep.compare(servers, {})
        self.assertEqual((row["kind"], row["model"], row["chosen"], row["right"]), ("kernel", "", "", "5.14.0-503"))
        self.assertEqual(row["versions"], [{"version": "5.14.0-503", "servers": ["n1", "n2", "n3"], "wrong": []}, {"version": "5.14.0-427", "servers": ["n4"], "wrong": ["n4"]}])
        self.assertEqual(upkeep.different([row]), ["n4"])

    def test_the_newer_one_is_right_when_two_are_as_common(self):
        row, = upkeep.compare([server("a", versions={"slurm": "26.05.6"}), server("b", versions={"slurm": "26.05.10"})], {})
        self.assertEqual(row["right"], "26.05.10")

    def test_an_administrator_can_choose_another_one(self):
        servers = [server(name, versions={"nvidia_driver": version}) for name, version in (("a", "550"), ("b", "550"), ("c", "570"))]
        wanted = upkeep.choose_version({"kernel": "x"}, "nvidia_driver", "", "570")
        self.assertEqual(wanted, {"kernel": "x", "nvidia_driver": "570"})
        rows = upkeep.compare(servers, wanted)
        self.assertEqual((rows[0]["chosen"], rows[0]["right"], upkeep.different(rows)), ("570", "570", ["a", "b"]))
        # Nobody has it yet: then everybody is still to do.
        self.assertEqual(upkeep.different(upkeep.compare(servers, {"nvidia_driver": "580"})), ["a", "b", "c"])
        self.assertEqual(upkeep.compare(servers, upkeep.choose_version(wanted, "nvidia_driver", "", ""))[0]["right"], "550")

    def test_firmware_is_only_compared_between_servers_of_the_same_model(self):
        servers = [server("a", versions={"bios": "2.1"}), server("b", versions={"bios": "2.1"}), server("c", "XE9680", versions={"bios": "1.6"}), server("d", "", versions={"bios": "9"})]
        rows = upkeep.compare(servers, {})
        self.assertEqual([(row["kind"], row["model"], row["right"]) for row in rows], [("bios", "R760", "2.1"), ("bios", "XE9680", "1.6")])
        self.assertEqual(upkeep.different(rows), [])
        wanted = upkeep.choose_version({}, "bios", "XE9680", "1.7")
        self.assertEqual(upkeep.choose_version(wanted, "bmc", "XE9680", "7.10"), {"models": {"XE9680": {"bios": "1.7", "bmc": "7.10"}}})
        self.assertEqual(upkeep.different(upkeep.compare(servers, wanted)), ["c"])

    def test_servers_with_other_work_may_have_another_system(self):
        """A file server, the one where people log in and an ARM server beside the nodes are not wrong, whatever is most common."""
        rocky, ubuntu = {"os": "Rocky Linux 9.5", "kernel": "5.14.0-503"}, {"os": "Ubuntu 24.04.1 LTS", "kernel": "6.8.0-51"}
        servers = [
            *(server(f"n{number}", versions=rocky) for number in range(1, 4)), server("nas01", "RS4021xs+", kind="watched", versions={"os": "DSM 7.2", "kernel": "4.4.302+"}),
            server("login", "R450", kind="self", versions=ubuntu), server("n4", "R152", versions=ubuntu),
        ]
        rows = {row["kind"]: row for row in upkeep.compare(servers, {})}
        self.assertEqual(upkeep.different([rows["os"]]), ["n4"])  # This one takes jobs beside the other nodes.
        self.assertEqual(upkeep.different([rows["kernel"]]), [])  # And no kernel of Rocky would run there.
        self.assertEqual([found["version"] for found in rows["os"]["versions"]], ["Rocky Linux 9.5", "Ubuntu 24.04.1 LTS", "DSM 7.2"])
        # What an administrator chose is meant for all.
        self.assertEqual(upkeep.different(upkeep.compare(servers, {"os": "Rocky Linux 9.5"})), ["login", "n4", "nas01"])

    def test_servers_without_slurm(self):
        """The model tells which of them belong together, and where it is not known the name without its number."""
        def alone(name, os, model="", **values):
            return server(name, model, kind="watched", versions={"os": os}, **values)

        servers = [
            alone("a1", "Rocky 9", "SR675"), alone("b7", "Rocky 9", "SR675"), alone("c", "Rocky 8", "SR675"), alone("arm01", "Ubuntu", "R152"),
            alone("web01.lab", "Debian 12"), alone("web02.lab", "Debian 12"), alone("web03.lab", "Debian 11"), alone("db", "Oracle 8"),
            alone("vm-1", "Alma 9", "KVM", virtual=True), alone("proxy", "Alma 8", "KVM", virtual=True),
        ]
        self.assertEqual(upkeep.different(upkeep.compare(servers, {})), ["c", "web03.lab"])

    def test_the_servers_of_a_storage_have_a_kernel_of_their_own(self):
        """It is the one that their Lustre was made for. Compared with the nodes it would always be wrong."""
        kernels = {"n1": "5.14.0-687", "n2": "5.14.0-687", "n3": "5.14.0-687", "oss1": "5.14.0-611_lustre", "oss2": "5.14.0-611_lustre", "mds1": "5.14.0-570_lustre"}
        servers = [server(name, versions={"kernel": kernel, "slurm": "26.05"}, kind="slurm" if name.startswith("n") else "storage") for name, kernel in kernels.items()]
        rows = upkeep.compare(servers, {})
        self.assertEqual([(row["kind"], row["model"], row["right"]) for row in rows], [("kernel", "", "5.14.0-687"), ("kernel", "storage", "5.14.0-611_lustre"), ("slurm", "", "26.05")])
        self.assertEqual(upkeep.different(rows), ["mds1"])
        wanted = upkeep.choose_version({"kernel": "5.14.0-687"}, "kernel", "storage", "5.14.0-570_lustre")
        self.assertEqual(wanted, {"kernel": "5.14.0-687", "storage": {"kernel": "5.14.0-570_lustre"}})
        self.assertEqual(upkeep.different(upkeep.compare(servers, wanted)), ["oss1", "oss2"])


class Warranties(unittest.TestCase):
    TODAY = date(2026, 12, 23)

    def view(self, servers, saved):
        return upkeep.warranties(servers, saved, self.TODAY)

    def test_every_server_and_whatever_else_was_written_down(self):
        saved = [
            {"node": "n1", "service_tag": "ABC", "expires": "2027-01-10", "vendor": "Dell"},
            {"service_tag": "SW-1", "expires": "someday"},
            {"asset": "leaf1", "expires": "2026-12-01"},
            "nonsense", {},
        ]
        view = self.view([server("n1"), server("n2", serial="XYZ"), server("vm", virtual=True)], saved)
        self.assertEqual([(row["name"], row["model"], row["tag"], row["serial"], row["until"], row["days"]) for row in view["servers"]],
                         [("n1", "Dell Inc. R760", "ABC", "", "2027-01-10", 18), ("n2", "Dell Inc. R760", "", "XYZ", "", None)])
        self.assertEqual([(row["name"], row["until"], row["days"]) for row in view["others"]], [("SW-1", "", None), ("leaf1", "2026-12-01", -22)])
        self.assertEqual([row["label"] for row in upkeep.ending(view)], ["leaf1", "n1"])

    def test_what_the_screen_does_not_show_stays(self):
        saved = [{"node": "n1", "service_tag": "ABC", "expires": "2027-01-10", "vendor": "Dell", "contract": "7x24"}, {"asset": "leaf1", "expires": "2026-12-01"}]
        rows = upkeep.keep_warranties(saved, [{"name": "n1", "tag": "", "until": ""}, {"name": "n2", "tag": "", "until": "2028-01-01"}, {"name": "n3", "tag": "", "until": ""}], [])
        self.assertEqual(rows, [{"vendor": "Dell", "contract": "7x24", "node": "n1", "service_tag": "", "expires": ""}, {"node": "n2", "service_tag": "", "expires": "2028-01-01"}])


class StorageAndItsWarranty(unittest.TestCase):
    """Storage that D-aquila finds gets a line of its own, so that somebody only has to fill in the date."""

    TODAY = date(2026, 12, 23)
    BOX = server("box:500c0ff0", "PowerVault ME5084", label="me5-1", kind="box")

    def rows(self, servers, saved):
        view = upkeep.warranties(servers, saved, self.TODAY)
        return [(row["label"], row["model"], bool(row.get("storage")), bool(row.get("box")), row["until"]) for row in view["servers"]], [row["name"] for row in view["others"]]

    def test_it_stands_beside_the_servers(self):
        rows, others = self.rows([server("n1"), server("oss1", kind="storage"), self.BOX], [])
        self.assertEqual(rows, [("n1", "Dell Inc. R760", False, False, ""), ("oss1", "Dell Inc. R760", True, False, ""), ("me5-1", "Dell Inc. PowerVault ME5084", True, True, "")])
        self.assertEqual(others, [])

    def test_a_box_that_is_silent_keeps_its_line_and_its_name(self):
        line = {"name": self.BOX["name"], "tag": "ABC1234", "until": "2027-05-01"}
        saved = upkeep.keep_warranties([], [line], [], [self.BOX])
        self.assertEqual(saved, [{"box": "me5-1", "model": "Dell Inc. PowerVault ME5084", "node": "box:500c0ff0", "service_tag": "ABC1234", "expires": "2027-05-01"}])
        self.assertEqual(self.rows([], saved), ([("me5-1", "Dell Inc. PowerVault ME5084", True, True, "2027-05-01")], []))
        # Saving the list while it is away loses nothing, and an empty line goes.
        self.assertEqual(upkeep.keep_warranties(saved, [line], [], []), saved)
        self.assertEqual(upkeep.keep_warranties(saved, [{**line, "tag": "", "until": ""}], [], []), [])


class Checks(unittest.TestCase):
    def test_states(self):
        self.assertEqual([upkeep.check("x", *values)["state"] for values in ((True, 0, []), (True, 2, []), (True, 2, ["a"]), (False, 2, ["a"]))], ["todo", "ok", "warn", "off"])

    def test_a_program_that_is_away(self):
        found = {name: upkeep.check(name, True, 0, [], away="prometheus")["state"] for name in ("prometheus-targets-up", "ipmi-visible")}
        self.assertEqual(found, {"prometheus-targets-up": "warn", "ipmi-visible": "unknown"})
        self.assertEqual(upkeep.check("ipmi-visible", False, 0, [], away="prometheus")["state"], "off")

    def test_switching_keeps_other_rules(self):
        rules = [{"id": "own-rule", "name": "Mine", "enabled": True}, {"id": "nodes-up", "enabled": True}, "nonsense"]
        rules = upkeep.switch(rules, "nodes-up", False)
        self.assertEqual(rules, [{"id": "own-rule", "name": "Mine", "enabled": True}, "nonsense", {"id": "nodes-up", "enabled": False}])
        self.assertEqual([upkeep.is_on(rules, name) for name in ("nodes-up", "ipmi-visible")], [False, True])


class Screen(unittest.TestCase):
    """The same through the addresses that the page asks."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.servers = [
            server("gpu01", versions={"kernel": "a"}), server("gpu02", versions={"kernel": "a"}), server("gpu03", versions={"kernel": "b"}, condition="down"),
            server("store", kind="watched", condition="watched"),
        ]
        self.asked = [{"job": "node", "instance": "gpu01:9100", "health": "up"}, {"job": "node", "instance": "10.0.0.3:9100", "health": "down"}, {"job": "ipmi", "instance": "gpu01-bmc:9290", "health": "down"}]
        self.written = []
        self.config = {
            "facility_layout": d_aquila.default_facility_layout(), "access_model": d_aquila.default_access_model(),
            "alert_channels": d_aquila.default_alert_channels(), "admin_lifecycle": d_aquila.default_upkeep(),
        }
        for patch in (
            mock.patch.object(d_aquila, "RUNTIME_CONFIG", self.config), mock.patch.object(d_aquila, "AUDIT_LOG_PATH", Path(folder.name) / "audit.log"),
            mock.patch.object(d_aquila, "session_user", side_effect=lambda cookie: cookie), mock.patch.object(d_aquila, "user_role", side_effect=lambda user: user),
            mock.patch.object(d_aquila, "save_runtime_config", side_effect=lambda: self.written.append(1)), mock.patch.object(d_aquila, "hardware_servers", side_effect=lambda: [dict(row) for row in self.servers]),
            mock.patch.object(d_aquila, "targets", side_effect=lambda: {"targets": self.asked}), mock.patch.object(d_aquila, "hardware_names", return_value={"10.0.0.3": "gpu03"}),
            # The machine that runs these tests may have a storage and sensors of its own.
            mock.patch.object(d_aquila, "server_has", return_value=False), mock.patch.object(d_aquila, "BOARDS", d_aquila.InTime(lambda: d_aquila.NO_BOARDS, d_aquila.NO_BOARDS)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, role="admin", path="/api/admin", **values):
        answer = TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: role}).request("POST" if values else "GET", path, **values)
        return answer.json() if answer.status_code == 200 else answer.status_code

    def checks(self, view):
        return {row["id"]: (row["state"], row["wrong"]) for row in view["checks"]}

    def test_what_needs_attention(self):
        view = self.ask()
        self.assertEqual([row["id"] for row in view["checks"]], [name for name in upkeep.CHECKS if name not in {"storage-up", "services-fine", "disks-fine", "parts-fine"}])
        self.assertEqual(self.checks(view), {
            "nodes-up": ("warn", ["gpu03"]), "prometheus-targets-up": ("warn", ["gpu03"]), "ipmi-visible": ("warn", ["gpu01"]), "versions-match": ("warn", ["gpu03"]),
            "warranty-valid": ("todo", []), "alerts-ready": ("todo", []), "login-private": ("todo", []), "audit-enabled": ("ok", []),
        })

    def test_a_newer_kernel_is_no_check(self):
        """It stands below them. Nobody has to do anything about it."""
        before = self.ask()
        with mock.patch.object(d_aquila, "inside_of", side_effect=lambda row: {"kernel": "6.8.0-101-generic"} if row["name"] == "gpu01" else {"kernel": None}):
            view = self.ask()
        self.assertEqual((before["kernels"], view["kernels"]), ([], [{"label": "gpu01", "version": "6.8.0-101-generic"}]))
        self.assertEqual(view["checks"], before["checks"])

    def test_planned_work_is_no_problem(self):
        """The alarms say nothing about these, and the page that counts them must not disagree."""
        self.asked = [{"job": job, "instance": f"gpu0{number}:9100", "health": "down" if number > 1 else "up"} for number in (1, 2, 3) for job in ("node", "ipmi")]
        for state in ("DOWN+MAINT", "DOWN+REBOOT_ISSUED", "IDLE+DRAIN+MAINT"):
            with self.subTest(state=state):
                seen = {"on": False, "gpu_total": 0, "gpus": []}
                self.servers[:] = [server("gpu01", **{**seen, "on": True}), server("gpu02", state="IDLE+POWERED_DOWN", **seen), server("gpu03", state=state, condition=alerts.node_condition(state), **seen)]
                view = self.ask()
                found = self.checks(view)
                self.assertEqual([found[name] for name in ("nodes-up", "prometheus-targets-up", "ipmi-visible")], [("ok", [])] * 3)
                self.assertEqual(next((row["count"], row["planned"]) for row in view["checks"] if row["id"] == "nodes-up"), (3, 1))
                self.assertEqual(alerts.judge_nodes([{"name": "gpu03", "state": state}]).bad, [])
                sheet = inspection.make(d_aquila.inspection_facts())
                self.assertEqual({row["id"]: row["state"] for group in sheet["groups"] for row in group["rows"] if row["id"] in {"servers", "slurm", "collecting"}}, {"servers": "ok", "slurm": "ok", "collecting": "ok"})
        # The same server without the maintenance.
        self.servers[2] = server("gpu03", state="DOWN", condition="down")
        self.assertEqual([self.checks(self.ask())[name] for name in ("nodes-up", "prometheus-targets-up")], [("warn", ["gpu03"])] * 2)

    def test_programs_that_rest_are_still_set_up(self):
        """All nodes sleep or are in maintenance, and nobody may read that there is nothing yet that tells about the servers."""
        seen = {"on": False, "gpu_total": 0, "gpus": []}
        self.servers[:] = [server("gpu01", state="DOWN+MAINT", condition="down", **seen), server("gpu02", state="IDLE+POWERED_DOWN", **seen)]
        self.asked = [{"job": job, "instance": f"gpu0{number}:9100", "health": "down"} for number in (1, 2) for job in ("node", "ipmi")]
        found = lambda: {row["id"]: (row["state"], row["count"], row["missing"], row["resting"]) for row in self.ask()["checks"] if "resting" in row}  # noqa: E731
        sheet = lambda: [(row["state"], row["says"]) for group in inspection.make(d_aquila.inspection_facts())["groups"] for row in group["rows"] if row["id"] == "collecting"]  # noqa: E731
        self.assertEqual(found(), {"prometheus-targets-up": ("ok", 2, [], 2), "ipmi-visible": ("ok", 2, [], 2)})
        self.assertEqual(sheet(), [("ok", ["점검 중이거나 절전으로 꺼 둔 노드의 측정 프로그램 4개는 지금 답하지 않습니다. 고장이 아닙니다."])])
        # One that never answered does not rest. Nobody has installed it yet.
        for row in self.asked:
            row["answered"] = False
        self.assertEqual(found()["prometheus-targets-up"], ("todo", 2, ["gpu01", "gpu02"], 0))
        self.assertEqual([state for state, _ in sheet()], ["unknown"])

    def test_without_slurm_every_server_is_looked_at(self):
        self.servers = [server("a1", kind="watched", condition="watched"), server("a2", kind="watched", condition="down"), server("shelf", kind="box", condition="unknown")]
        with mock.patch.object(d_aquila, "slurm_here", return_value=False):
            row = next(row for row in self.ask()["checks"] if row["id"] == "nodes-up")
            self.assertEqual((row["state"], row["count"], row["wrong"], row["of"]), ("warn", 2, ["a2"], "servers"))
            # One alone is the one that D-aquila runs on. That it is on needs no line.
            self.servers = self.servers[:1]
            self.assertNotIn("nodes-up", self.checks(self.ask()))

    def test_a_silent_program_is_not_one_that_was_never_there(self):
        self.servers.clear()
        four = ("nodes-up", "prometheus-targets-up", "ipmi-visible", "versions-match")
        with mock.patch.object(d_aquila.WATCHER.problems, "seen", set()) as used, mock.patch.object(d_aquila, "targets", side_effect=HTTPException(503, "x")):
            self.assertEqual([self.checks(self.ask())[name][0] for name in four], ["todo"] * 4)
            used.update({"slurm", "prometheus"})
            view = self.ask()
            self.assertEqual([self.checks(view)[name][0] for name in four], ["warn", "warn", "unknown", "unknown"])
            self.assertEqual([row["away"] for row in view["checks"]][:4], ["slurm", "prometheus", "prometheus", "prometheus"])

    def test_a_program_that_never_ran_is_something_to_do(self):
        self.servers.pop(2)
        self.asked = [{"job": "node", "instance": "gpu01:9100", "health": "up", "answered": True}, {"job": "node", "instance": "gpu02:9100", "health": "down", "answered": False}]
        row = next(row for row in self.ask()["checks"] if row["id"] == "prometheus-targets-up")
        self.assertEqual((row["state"], row["wrong"], row["missing"]), ("todo", [], ["gpu02"]))
        self.asked[0]["health"] = "down"
        self.assertEqual(self.checks(self.ask())["prometheus-targets-up"], ("warn", ["gpu01"]))

    def test_the_servers_of_the_storage(self):
        self.servers += [server(name, kind="storage", storage={"state": state, "roles": ["OSS"], "disks": []}) for name, state in (("oss1", "ok"), ("oss2", "away"), ("oss3", "rest"))]
        self.assertEqual(self.checks(self.ask())["storage-up"], ("warn", ["oss2"]))
        # One that autofs connects when somebody needs it is fine, and so is one that nobody could ask about yet.
        states = {"scratch": {"connected": False}, "home": {"connected": False, "waiting": True}, "data": {"connected": None}, "work": {"connected": True}}
        with mock.patch.object(d_aquila, "storage_view", return_value={"filesystems": [{"name": name, "folder": f"/{name}", **state} for name, state in states.items()], "servers": []}):
            self.assertEqual(self.checks(self.ask())["storage-up"], ("warn", ["/scratch", "oss2"]))

    def test_the_board_management_that_is_asked_without_a_program(self):
        def seen(**boards):
            with mock.patch.object(d_aquila, "boards_view", return_value={"state": "ok", "count": 3, "wrong": [], "file": "/etc/d-aquila/bmc.conf", "silent": [], "refused": [], "without": [], **boards}):
                return next((row["state"], row["count"], row["wrong"], row["mend"]) for row in self.ask()["checks"] if row["id"] == "ipmi-visible")

        self.asked = self.asked[:2]
        self.assertEqual(seen(), ("ok", 3, [], False))
        self.assertEqual(seen(state="none", count=0), ("todo", 0, [], False))
        self.assertEqual(seen(silent=["gpu03"], refused=["gpu01"]), ("warn", 3, ["gpu01", "gpu03"], False))
        self.assertEqual(seen(without=["gpu01"]), ("ok", 3, [], False))  # Nobody can change that.
        for wrong in ({"state": "open", "count": 0}, {"state": "lost", "count": 0}, {"state": "tool"}, {"wrong": [3]}):
            self.assertEqual(seen(**wrong)[::3], ("warn", True), wrong)
        self.assertEqual(seen(state="tool", count=0)[0], "todo")
        # It is asked by D-aquila itself, so Prometheus may be away.
        with mock.patch.object(d_aquila.WATCHER.problems, "seen", {"prometheus"}), mock.patch.object(d_aquila, "targets", side_effect=HTTPException(503, "x")):
            self.assertEqual((seen()[0], seen(state="none", count=0)[0]), ("ok", "unknown"))

    def test_parts_that_were_never_fine_are_not_counted_as_fine(self):
        one = lambda name, level, **more: {"name": name, "level": level, "why": "", **more}  # noqa: E731
        power = [one("PSU 1", "ok"), one("PSU 2", "note"), one("전원 예비", "note", spare=True, quiet=True)]
        view = [{"name": "gpu01", "label": "gpu01", "reach": "ok", "old": False, "looked": 0, "parts": {"power": power, "fan": [one("FAN1", "ok"), one("FAN2", "empty")]}}]
        seen = lambda: next((row["state"], row["count"], row["wrong"], row["noted"]) for row in self.ask()["checks"] if row["id"] == "parts-fine")  # noqa: E731
        with mock.patch.object(d_aquila, "parts_view", return_value=view):
            self.assertEqual(seen(), ("ok", 2, [], {"count": 1, "first": [["gpu01", "PSU 2"]]}))
            power[0]["level"] = "bad"
            self.assertEqual(seen(), ("warn", 2, ["gpu01 PSU 1"], {"count": 1, "first": [["gpu01", "PSU 2"]]}))

    def test_a_check_that_nobody_wants_is_switched_off(self):
        view = self.ask(path="/api/admin/check", json={"id": "ipmi-visible", "on": False})
        self.assertEqual(self.checks(view)["ipmi-visible"][0], "off")
        self.assertEqual(self.checks(self.ask())["ipmi-visible"][0], "off")
        self.assertEqual(self.ask(path="/api/admin/check", json={"id": "something", "on": False}), 422)

    def test_the_change_log(self):
        def seen():
            return next((row["state"], row["wrong"], bool(row["last"])) for row in self.ask()["checks"] if row["id"] == "audit-enabled")

        self.assertEqual(seen(), ("ok", [], False))
        self.ask(path="/api/admin/check", json={"id": "ipmi-visible", "on": False})
        self.assertEqual(seen(), ("ok", [], True))
        with mock.patch.object(d_aquila.os, "access", return_value=False):
            self.assertEqual(seen(), ("warn", ["audit.log"], True))

    def test_whether_passwords_can_be_read_on_the_way(self):
        def seen(proxy=False, local=False, **door):
            with mock.patch.object(d_aquila.certificates, "TLS", d_aquila.certificates.Door(**door)), mock.patch.object(d_aquila, "BEHIND_HTTPS", proxy), \
                    mock.patch.object(d_aquila, "MODE", replace(d_aquila.MODE, bind="127.0.0.1" if local else "0.0.0.0")):
                return next(((row["state"], row["by"]) for row in self.ask()["checks"] if row["id"] == "login-private"), None)

        encrypted = {"kind": "self", "listener": object()}
        self.assertEqual(seen()[0], "todo")
        self.assertEqual([seen(**encrypted), seen(proxy=True), seen(local=True)], [("ok", "own"), ("ok", "proxy"), ("ok", "tunnel")])
        self.assertEqual(seen(kind="own", trouble="x")[0], "warn")
        with mock.patch.object(d_aquila, "AUTH_MODE", "disabled"):  # There is no password.
            self.assertIsNone(seen())

    def test_the_screen_about_the_way_here(self):
        view = self.ask(path="/api/tls")
        self.assertEqual({name: view[name] for name in ("on", "wanted", "names", "until")}, {"on": False, "wanted": "", "names": [], "until": None})
        self.assertEqual(self.ask(path="/api/tls/authority"), 404)
        certificate = mock.Mock(text="-----BEGIN PRIVATE KEY-----\nsecret\n-----END PRIVATE KEY-----\n-----BEGIN CERTIFICATE-----\npublic\n-----END CERTIFICATE-----\n")
        with mock.patch.object(d_aquila.certificates, "TLS", d_aquila.certificates.Door(kind="self", port=9443, listener=object(), authority=certificate)):
            answer = TestClient(d_aquila.app, cookies={d_aquila.SESSION_COOKIE: "user"}).get("/api/tls/authority")
            self.assertEqual(TestClient(d_aquila.app).get("/api/auth/me").json()["https_port"], 9443)  # For a page that a program in front passed on openly.
        self.assertEqual((answer.status_code, answer.text), (200, "-----BEGIN CERTIFICATE-----\npublic\n-----END CERTIFICATE-----\n"))
        self.assertEqual(TestClient(d_aquila.app).get("/api/auth/me").json()["https_port"], 0)

    def test_choosing_a_version(self):
        view = self.ask(path="/api/admin/version", json={"kind": "kernel", "version": "b"})
        self.assertEqual(self.checks(view)["versions-match"], ("warn", ["gpu01", "gpu02"]))
        view = self.ask(path="/api/admin/version", json={"kind": "kernel", "version": ""})
        self.assertEqual(self.checks(view)["versions-match"], ("warn", ["gpu03"]))

    def test_writing_down_a_warranty(self):
        soon, later = (str(date.today() + timedelta(days=days)) for days in (30, 900))
        view = self.ask(path="/api/admin/warranty", json={"servers": [{"name": "gpu01", "tag": "ABC", "until": soon}, {"name": "gpu02", "until": later}], "others": [{"name": "leaf1", "until": later}]})
        self.assertEqual(self.checks(view)["warranty-valid"], ("warn", ["gpu01"]))
        self.assertEqual([row["until"] for row in view["warranty"]["servers"]], [soon, later, "", ""])
        self.assertEqual([row["name"] for row in view["warranty"]["others"]], ["leaf1"])
        self.assertEqual(self.ask(path="/api/admin/warranty", json={"servers": [{"name": "gpu01", "until": "tomorrow"}]}), 422)
        # A date belongs to a name. With two of the same name, one of the dates would never be told.
        twice = {"servers": [{"name": "gpu01", "until": soon}], "others": [{"name": "leaf1", "until": later}, {"name": " leaf1 ", "until": soon}]}
        self.assertEqual(self.ask(path="/api/admin/warranty", json=twice), 400)
        self.assertEqual([row["name"] for row in self.ask()["warranty"]["others"]], ["leaf1"])

    def test_alarms_count_only_when_somebody_gets_them(self):
        ready = {**d_aquila.default_alert_channels(), "smtp_host": "mail.example.org", "email_recipients": ["ops@example.org"], "smtp_from": "d-aquila@example.org"}
        self.config["alert_channels"] = ready
        self.assertEqual(self.checks(self.ask())["alerts-ready"], ("ok", []))
        with mock.patch.dict(d_aquila.WATCHER.retry.last, {"mail": {"time": 1.0, "ok": False, "detail": "x"}}, clear=True):
            self.assertEqual(self.checks(self.ask())["alerts-ready"], ("warn", ["mail"]))
        for wrong, says in ((1, ("ok", [], False)), (2, ("warn", ["mail"], True))):  # No message was lost yet, but the quiet look of the day found that the next one would be.
            with mock.patch.object(d_aquila.WATCHER.retry, "known", {"mail": {"look": {"time": 1.0, "ok": False, "partly": False, "detail": "x", "wrong": wrong}}}):
                [check] = [row for row in self.ask()["checks"] if row["id"] == "alerts-ready"]
                self.assertEqual((check["state"], check["wrong"], check["cut"]), says)
        # The mail is only for the storage. Of a disk that fails somebody hears, and of a server that is off nobody does.
        place = {"name": "Kim", "way": "mail", "mails": ["kim@example.org"], "url": "", "chats": [], "groups": ["storage"], "urgent": False}
        self.config["alert_channels"] = {**ready, "email_recipients": [], "places": {"way:storage1": place}, "enabled_events": ["node.down", "node.drain", "disk.failed"]}
        [check] = [row for row in self.ask()["checks"] if row["id"] == "alerts-ready"]
        self.assertEqual((check["state"], check["lost"]), ("warn", ["노드 꺼짐"]))
        self.config["alert_channels"] = {**ready, "enabled_events": ["job.submit"]}
        self.assertEqual(self.checks(self.ask())["alerts-ready"][0], "todo")

    def test_the_services_and_tasks_that_somebody_watches_have_a_line(self):
        def seen(states, tasks=()):
            watched, heard = ([{"name": name, "state": state} for name, state in rows] for rows in (states, tasks))
            with mock.patch.object(d_aquila.SERVICES, "rows", return_value=watched), mock.patch.object(d_aquila.TASKS, "rows", return_value=heard):
                return next(((row["state"], row["count"], row["wrong"]) for row in self.ask()["checks"] if row["id"] == "services-fine"), None)

        self.assertIsNone(seen([]))  # Nobody chose one.
        self.assertEqual(seen([("Portal", "ok"), ("Wiki", "bad"), ("LDAP", "new")], [("Backup", "late"), ("Copy", "failed"), ("Clean-up", "new")]), ("warn", 4, ["Wiki", "Backup", "Copy"]))
        self.assertEqual(seen([("Portal", "ok")], [("Backup", "ok")]), ("ok", 2, []))
        self.assertEqual(seen([("Portal", "new")]), ("todo", 0, []))
        with mock.patch.object(d_aquila, "IS_WINDOWS", True):
            self.assertEqual(seen([("Portal", "ok")]), ("ok", 1, []))

    def test_without_slurm_and_prometheus_there_is_only_something_to_do(self):
        self.servers = [server("alone", kind="self", versions={"kernel": "a"})]
        with mock.patch.object(d_aquila, "targets", side_effect=HTTPException(status_code=503, detail="away")):
            self.assertEqual({state for name, (state, _) in self.checks(self.ask()).items() if name != "audit-enabled"}, {"todo"})

    def test_a_windows_server_has_its_own_short_list(self):
        with mock.patch.object(d_aquila, "IS_WINDOWS", True):
            view, alarms = self.ask(), self.ask(path="/api/alert-channels")
        self.assertEqual([row["id"] for row in view["checks"]], ["warranty-valid", "alerts-ready", "audit-enabled"])
        self.assertEqual(view["versions"], [])
        self.assertEqual((alarms["problem_events"], sorted(alarms["events"])), (["gpu.failed", "gpu.hot", "disk.full", "link.down", "aquila.trouble", "warranty.ends"], sorted(alarms["problem_events"])))
        with mock.patch.object(d_aquila, "IS_WINDOWS", True), mock.patch.dict(d_aquila.RUNTIME_CONFIG, {"gear": [{"name": "ups-a", "address": "192.0.2.5", "community": "public"}]}):
            alarms = self.ask(path="/api/alert-channels")  # Whoever added a switch or a UPS can choose what of it is told.
        self.assertEqual([event for event in alarms["problem_events"] if event.startswith(("ups.", "gear."))], ["ups.power", "gear.failed", "gear.down"])

    def test_only_administrators_change_something(self):
        for role in ("operator", "viewer"):
            self.assertIsInstance(self.ask(role), dict)
            for path, body in (("check", {"id": "nodes-up", "on": False}), ("version", {"kind": "kernel", "version": "b"}), ("warranty", {})):
                self.assertEqual(self.ask(role, f"/api/admin/{path}", json=body), 403, path)
        self.assertEqual(self.ask("user"), 403)
        self.assertEqual(self.written, [])


if __name__ == "__main__":
    unittest.main()
