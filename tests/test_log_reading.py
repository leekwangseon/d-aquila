"""How the logs are read: the journal through a stand-in for journalctl, and the files in a folder that looks like /var/log."""

from __future__ import annotations

import inspect
import json
import os
import re
import sys
import tempfile
import unittest
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

from backend import accounts, alerts, d_aquila, happened  # noqa: E402


NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc).timestamp()
SEOUL = timezone(timedelta(hours=9))
FIRST, SECOND = "a" * 32, "b" * 32
REFUSED = "Failed password for root from 192.0.2.7 port 51234 ssh2"
ABOUT_PEOPLE = {"sshd", "sudo", "su", "useradd", "userdel", "passwd"}  # What they write is marked as private.
BROKEN = "I/O error, dev sdb, sector 123456 op 0x0:(READ) flags 0x80700 phys_seg 1 prio class 0"


class Clock:
    """It goes on when the test wants it to."""

    def __init__(self) -> None:
        self.now, self.running = NOW, 1000.0

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.running

    def go_on(self, seconds: float) -> None:
        self.now, self.running = self.now + seconds, self.running + seconds


class Journal:
    """Answers like journalctl from the lines that were written into it, and remembers what it was asked."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.rows: list[tuple[int, int, dict[str, str]]] = []  # (time, priority, everything)
        self.asked: list[str] = []
        self.most_at_once = self.written = 0
        self.words, self.answers = "", True

    def write(self, program: str, text: str, ago: float = 0, priority: int = 6, **more: str) -> None:
        self.written += 1
        moment = round((self.clock.now - ago) * 1e6)
        self.rows.append((moment, priority, {
            "__CURSOR": f"i={self.written:x}", "__REALTIME_TIMESTAMP": str(moment), "_BOOT_ID": SECOND, "_HOSTNAME": "master.example.com", "_UID": "0",
            "_TRANSPORT": "kernel" if program == "kernel" else "syslog", "SYSLOG_FACILITY": "0" if program == "kernel" else "10" if program in ABOUT_PEOPLE else "3",
            "SYSLOG_IDENTIFIER": program, "_PID": "1" if program == "systemd" else str(self.written), "PRIORITY": str(priority), "MESSAGE": text, **more,
        }))

    def ask(self, question: list[str], most: int) -> tuple[list[dict[str, str]], str, bool]:
        self.asked.append(" ".join(question))
        if not self.answers:
            return [], "stopped after 20 seconds", False
        if not self.rows:
            return [], self.words, not self.words
        self.rows.sort(key=lambda row: row[0])
        if "--list-boots" in question:
            return [], " ".join(f"{number} {name} Thu 2026-12-24" for number, name in enumerate(dict.fromkeys(row["_BOOT_ID"] for _, _, row in self.rows))), True
        since, until, levels, pattern = 0, 1 << 60, range(8), None
        groups: list[dict[str, set[str]]] = [{}]
        words = iter(question)
        for word in words:
            if word.startswith(("--since=@", "--until=@")):
                moment = round(float(word[9:]) * 1e6)
                since, until = (moment, until) if word.startswith("--since") else (since, moment)
            elif word == "-p":
                levels = {"warning": range(5), "notice..debug": range(5, 8)}[next(words)]
            elif word == "-g":
                pattern = re.compile(next(words))
            elif word == "+":
                groups.append({})
            elif not word.startswith("-"):
                name, value = word.split("=", 1)
                groups[-1].setdefault(name, set()).add(value)
        between = self.rows[bisect_left(self.rows, since, key=lambda row: row[0]):bisect_right(self.rows, until, key=lambda row: row[0])]
        found = list(islice((
            row for _, priority, row in (reversed(between) if "-r" in question else between)
            if priority in levels and any(all(row.get(name) in values for name, values in group.items()) for group in groups) and (not pattern or pattern.search(row["MESSAGE"]))
        ), most))
        self.most_at_once = max(self.most_at_once, len(found))
        return (found, f"stopped after {most} lines", False) if len(found) == most else (found, self.words, True)


class WithServer(unittest.TestCase):
    """A server with a journal and a folder for its log files. It stands in Seoul, wherever the container thinks that it is."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.clock = Path(folder.name), Clock()
        self.journal = Journal(self.clock)
        (self.root / "var/log").mkdir(parents=True)
        self.replace(accounts, "host_root", lambda: str(self.root))
        self.replace(alerts, "server_zone", lambda _root: SEOUL)
        self.replace(d_aquila, "ask_journal", self.journal.ask)
        self.replace(d_aquila, "time", self.clock)
        self.replace(d_aquila, "IS_WINDOWS", False)
        self.replace(d_aquila.socket, "gethostname", lambda: "master.example.com")
        self.logs = d_aquila.ServerLogs()

    def replace(self, target: object, name: str, value: object) -> None:
        patch = mock.patch.object(target, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def look(self, later: float = 0, hours: int = 24) -> dict:
        self.clock.go_on(later)
        self.logs.read()
        return self.logs.tell(hours)

    def append(self, name: str, *lines: str, end: str = "\n") -> Path:
        path = self.root / "var/log" / name
        with path.open("a", encoding="utf-8", newline="") as stream:
            stream.write("".join(line + end for line in lines))
        os.utime(path, (self.clock.now, self.clock.now))
        return path

    def stamp(self, ago: float = 0) -> str:
        """The way rsyslog writes the time: without the year, and without the zone."""
        moment = datetime.fromtimestamp(self.clock.now - ago, SEOUL)
        return f"{moment:%b} {moment.day:2} {moment:%H:%M:%S}"

    @staticmethod
    def counts(answer: dict) -> dict[str, int]:
        return {f"{event['kind']} {event['host']}": event["count"] for event in answer["events"]}

    @staticmethod
    def source(answer: dict, name: str = "journal") -> tuple[str, str]:
        return next(((source["status"], source["detail"]) for source in answer["sources"] if source["name"] == name), ("not there", ""))


class JournalTests(WithServer):
    def test_what_is_new_is_shown_while_the_rest_of_the_week_is_read(self) -> None:
        self.journal.write("systemd", "old.service: Failed with result 'exit-code'.", 3 * happened.DAY, 4)
        self.journal.write("sshd", REFUSED, 3600)
        self.assertEqual((self.logs.tell(24)["ready"], self.logs.tell(24)["sources"]), (False, []))
        stages = []

        def ask(question: list[str], most: int) -> tuple:
            stages.append((self.logs.tell(168)["ready"], len(self.logs.tell(168)["events"])))
            return self.journal.ask(question, most)

        with mock.patch.object(d_aquila, "ask_journal", ask):
            answer = self.look(hours=168)
        self.assertEqual(list(dict.fromkeys(stages)), [(False, 0), (False, 1), (False, 2)])
        self.assertEqual((answer["ready"], self.counts(answer)), (True, {"login_refused master": 1, "service_failed master": 1}))
        self.assertEqual((answer["host"], answer["now"], answer["since"], answer["hours"]), ("master", NOW, NOW - 3 * happened.DAY, 168))

    def test_later_only_what_is_new_is_read(self) -> None:
        self.journal.write("sshd", REFUSED, 1)
        self.assertEqual(self.counts(self.look()), {"login_refused master": 1})
        self.journal.asked.clear()
        self.journal.write("sshd", REFUSED, 2)  # The journal was slow, and this one was not there yet when it was asked.
        self.clock.go_on(15)
        self.journal.write("sshd", REFUSED, 3)
        self.assertEqual(self.counts(self.look()), {"login_refused master": 3})
        self.assertEqual(self.journal.asked, [f"-r --since=@{NOW - 5:.6f} --until=@{NOW + 15:.6f}"])
        self.assertEqual(self.counts(self.look(15)), {"login_refused master": 3})
        self.assertEqual(len(self.logs.tell(24)["ordinary"]["lines"]), 3)

    def test_nobody_looked_for_a_long_time(self) -> None:
        self.replace(d_aquila, "NEWEST_LINES", 50)
        self.journal.write("sshd", REFUSED, 1)
        self.look()
        self.clock.go_on(2 * happened.DAY)
        for number in range(300):
            self.journal.write(*(("sshd", REFUSED) if number % 100 == 5 else ("app", "all is well")), 5000 - number)
        answer = self.look(hours=168)
        self.assertEqual((answer["ready"], self.counts(answer), self.source(answer)[0]), (True, {"login_refused master": 4}, "ok"))

    def test_a_program_fills_the_journal_with_warnings(self) -> None:
        self.replace(d_aquila, "NEWEST_LINES", 20)
        self.replace(d_aquila, "IMPORTANT_LINES", 100)
        self.journal.write("kernel", BROKEN, 40000, 3)
        for number in range(500):
            self.journal.write("chatty", f"warning {number}", 36000 - number * 57.6, 4)
        answer = self.look()
        self.assertEqual(self.counts(answer), {"other_warning master": 119, "disk_error master": 1})
        self.assertEqual((answer["ready"], answer["since"]), (True, NOW - 40000))
        self.assertEqual(self.source(answer), ("limited", "warnings only since 2026-12-24 17:05 (stopped after 100 lines)"))
        self.assertEqual(self.source(self.logs.tell(1))[0], "ok")  # In the last hour nothing is missing.

    def test_even_what_is_known_is_too_much(self) -> None:
        self.replace(d_aquila, "NEWEST_LINES", 20)
        self.replace(d_aquila, "IMPORTANT_LINES", 100)
        for number in range(500):
            self.journal.write("kernel", BROKEN, 36000 - number * 60, 3)
        answer = self.look()
        self.assertEqual((self.counts(answer), self.source(answer)[0]), ({"disk_error master": 218}, "limited"))
        self.assertEqual(NOW - answer["since"], 36000 - 282 * 60)  # Nothing is known of the time before.

    def test_what_was_read_stays_when_the_journal_is_thrown_away(self) -> None:
        for ago in range(1, 100):
            self.journal.write("sshd", REFUSED, ago)
        self.look()
        self.journal.rows.clear()
        self.clock.go_on(15)
        self.journal.write("sshd", REFUSED, 2)
        self.assertEqual(self.counts(self.look()), {"login_refused master": 100})

    def test_a_journal_that_does_not_answer_for_a_while(self) -> None:
        self.journal.write("sshd", REFUSED, 10)
        self.look()
        self.journal.answers = False
        self.journal.write("sshd", REFUSED)
        answer = self.look(15)
        self.assertEqual((answer["ready"], self.counts(answer)), (True, {"login_refused master": 1}))
        self.assertEqual(self.source(answer), ("limited", "new lines only since 2026-12-24 21:00 (stopped after 20 seconds)"))
        self.journal.answers = True
        answer = self.look(15)
        self.assertEqual((self.counts(answer), self.source(answer)[0]), ({"login_refused master": 2}, "ok"))

    def test_without_a_journal_the_files_have_to_do(self) -> None:
        self.journal.words = "No journal files were found."
        self.append("secure", f"{self.stamp(60)} master sshd[812]: {REFUSED}")
        answer = self.look()
        self.assertEqual((self.counts(answer), self.source(answer), answer["since"]), ({"login_refused master": 1}, ("missing", "No journal files were found."), NOW - 60))
        self.journal.words = ""
        self.journal.write("sshd", REFUSED, 60)
        self.journal.write("sshd", REFUSED, 30)
        answer = self.look(15)
        self.assertEqual((self.counts(answer), self.source(answer)[0]), ({"login_refused master": 2}, "ok"))

    def test_words_besides_the_lines_are_passed_on(self) -> None:
        self.journal.words = "Hint: You are currently not seeing messages from other users and the system."
        self.journal.write("sshd", REFUSED, 60)
        self.assertEqual(self.source(self.look()), ("limited", self.journal.words))

    def test_somebody_sets_the_clock(self) -> None:
        self.journal.write("sshd", REFUSED, 60)
        self.look()
        self.clock.now += 3600
        self.assertEqual(self.counts(self.look(15)), {"login_refused master": 1})

    def test_a_service_that_was_started_again_is_over(self) -> None:
        self.replace(d_aquila, "NEWEST_LINES", 10)
        self.journal.write("systemd", "slurmd.service: Failed with result 'exit-code'.", 2 * happened.DAY, 4, UNIT="slurmd.service")
        self.journal.write("systemd", "Started slurmd.service - Slurm node daemon.", 100000, UNIT="slurmd.service", MESSAGE_ID=d_aquila.RUNS)
        self.journal.write("systemd", "Started another.service - Something else.", 90000, UNIT="another.service", MESSAGE_ID=d_aquila.RUNS)
        for number in range(30):
            self.journal.write("app", "all is well", 5000 - number)
        event, = self.look(hours=168)["events"]
        self.assertEqual((event["kind"], event["over"], event["ended"]), ("service_failed", True, NOW - 100000))
        self.assertFalse([question for question in self.journal.asked if "UNIT=another.service" in question])

    def test_how_the_server_ended_before_it_was_started(self) -> None:
        def kinds(*last: tuple[str, str]) -> list[str]:
            self.journal.rows.clear()
            for number, (program, text) in enumerate([("cron", "ordinary"), *last]):
                self.journal.write(program, text, 7200 - number, _BOOT_ID=FIRST)
            self.journal.write("kernel", "Linux version 6.12.0-55.el10.x86_64", 7000, 5)
            self.logs = d_aquila.ServerLogs()
            return [event["kind"] for event in self.look()["events"]]

        self.assertEqual(kinds(), ["crashed"])
        self.assertEqual(kinds(("systemd-logind", "The system will reboot now!"), ("systemd-journald", "Journal stopped")), ["started"])

    def test_a_journal_can_be_closed_long_before_the_server_is_off(self) -> None:
        """When it lies on a disk of its own, that one is taken away early. Then its last lines are only about services that were stopped, and what ended before them did not fail."""
        def kinds(*goodbye: tuple[str, str, dict[str, str]]) -> list[str]:
            self.journal.rows.clear()
            self.journal.write("kernel", "i40e 0000:3d:00.0 eno1: NIC Link is Up, 10 Gbps Full Duplex, Flow Control: None", 9000, _BOOT_ID=FIRST)
            for program, text, more in goodbye:
                self.journal.write(program, text, 7200, 5, _BOOT_ID=FIRST, **more)
            self.journal.write("systemd", "elasticsearch.service: Failed with result 'exit-code'.", 7199, 4, _BOOT_ID=FIRST, UNIT="elasticsearch.service")
            self.journal.write("kernel", "i40e 0000:3d:00.0 eno1: NIC Link is Down", 7198, _BOOT_ID=FIRST)
            for number in range(100):
                self.journal.write("systemd", f"Stopped target Number {number}.", 7197 - number / 100, _BOOT_ID=FIRST, UNIT=f"number{number}.target")
            self.journal.write("kernel", "Linux version 6.12.0-55.el10.x86_64", 7000, 5)
            self.logs = d_aquila.ServerLogs()
            return [event["kind"] for event in self.look()["events"]]

        stops = {"MESSAGE_ID": d_aquila.STOPS}
        self.assertEqual(kinds(), ["crashed", "cable_out", "service_failed"])
        self.assertEqual(kinds(("systemd-logind", "System is rebooting.", stops)), ["started"])
        self.assertEqual(kinds(("systemd", "Stopped target Multi-User System.", {"UNIT": "multi-user.target"})), ["started"])
        self.assertEqual(kinds(("systemd-logind", "System is rebooting.", stops | {"_UID": "1000"})), ["crashed", "cable_out", "service_failed"])  # Somebody only says so.

    def test_nobody_talks_of_a_crash_who_could_not_look_for_a_goodbye(self) -> None:
        self.journal.write("cron", "ordinary", 7200, _BOOT_ID=FIRST)
        self.journal.write("kernel", "Linux version 6.12.0-55.el10.x86_64", 7000, 5)
        self.assertEqual(self.counts(self.look()), {"crashed master": 1})

        def ask(question: list[str], most: int) -> tuple:
            return ([], "stopped after 20 seconds", False) if question[-len(d_aquila.GOODBYES):] == d_aquila.GOODBYES else self.journal.ask(question, most)

        self.logs = d_aquila.ServerLogs()
        with mock.patch.object(d_aquila, "ask_journal", ask):
            self.assertEqual(self.counts(self.look()), {"started master": 1})

    def test_a_container_has_a_systemd_of_its_own(self) -> None:
        """It writes through the kernel. That of the server does so as well, but only until the journal runs."""
        self.replace(d_aquila, "NEWEST_LINES", 10)
        through = {"_TRANSPORT": "kernel", "_PID": "", "SYSLOG_PID": "1"}
        self.journal.write("systemd", "early.service: Failed with result 'exit-code'.", 40000.02, 4, **through)
        self.journal.write("systemd-journald", "Journal started", 40000, _TRANSPORT="driver", MESSAGE_ID=d_aquila.BEGINS)
        self.journal.write("systemd", "dbus.service: Failed with result 'exit-code'.", 3600, 4, **through)
        for number in range(30):
            self.journal.write("app", "all is well", 100 - number)
        self.assertEqual([(event["kind"], event["facts"]["service"]) for event in self.look()["events"]], [("service_failed", "early")])

    def test_a_login_with_ldap_is_no_refusal(self) -> None:
        """The accounts of the server itself are asked first and do not know alice. Only the order of the two lines shows that this was no wrong password."""
        self.replace(d_aquila, "NEWEST_LINES", 10)
        self.journal.write("sshd", "pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 tty=ssh ruser= rhost=10.0.0.5  user=alice", 40000, 5, _PID="812")
        self.journal.write("sshd", "Accepted password for alice from 10.0.0.5 port 51234 ssh2", 39999, _PID="812")
        for number in range(30):
            self.journal.write("app", "all is well", 100 - number)
        self.assertEqual(self.counts(self.look()), {"login master": 1})

    def test_a_password_that_was_guessed_does_not_drown_in_others(self) -> None:
        """Everybody who reaches the server can write as many lines into its journal as he likes, also the one who was let in."""
        self.replace(d_aquila, "NEWEST_LINES", 20)
        self.replace(d_aquila, "IMPORTANT_LINES", 100)
        for addresses in ([f"198.51.100.{number}" for number in range(200)], ["192.0.2.7"]):
            self.journal.rows.clear()
            for number in range(12):
                self.journal.write("sshd", REFUSED, 40000 - number * 60)
            self.journal.write("sshd", "Accepted password for root from 192.0.2.7 port 51999 ssh2", 39000)
            for number in range(600):
                self.journal.write("sshd", f"Failed password for invalid user test from {addresses[number % len(addresses)]} port 4000 ssh2", 36000 - number * 50)
            self.logs = d_aquila.ServerLogs()
            answer = self.look()
            self.assertEqual([event["facts"] for event in answer["events"] if event["kind"] == "login_guessed"], [{"from": "192.0.2.7", "user": "root", "failures": 12}])
            self.assertIn("refused logins only since", self.source(answer)[1])

    def test_wrong_passwords_push_out_nothing_else(self) -> None:
        """sshd calls some of them an error."""
        self.replace(d_aquila, "NEWEST_LINES", 20)
        self.replace(d_aquila, "IMPORTANT_LINES", 100)
        self.journal.write("kernel", BROKEN, 40000, 3)
        self.journal.write("useradd", "new user: name=dave, UID=1005, GID=1005, home=/home/dave, shell=/bin/bash, from=/dev/pts/1", 40000)
        self.journal.write("sshd", "Accepted publickey for alice from 10.0.0.5 port 51234 ssh2: RSA SHA256:abc", 40000)
        for number in range(600):
            self.journal.write("sshd", "error: PAM: Authentication failure for root from 192.0.2.7", 36000 - number * 50, 3)
            self.journal.write("sshd", REFUSED, 35999 - number * 50)
        self.assertEqual(set(self.counts(self.look())), {"login_refused master", "disk_error master", "account_changed master", "login master"})

    def test_the_journal_is_asked_for_everything_that_is_looked_at(self) -> None:
        readers = (happened.from_journal, happened.writer_of, happened.of_systemd, happened.kept_back)
        names = set(re.findall(r'"(_?[A-Z][A-Z_]+)"', "".join(inspect.getsource(reader) for reader in readers)))
        self.assertEqual({*names, "_HOSTNAME"}, set(d_aquila.JOURNAL_FIELDS.split(",")))  # How this server calls itself matters for its lines in the files.

    def test_two_hundred_thousand_lines(self) -> None:
        for number in range(200_000):
            ago = 80_000 - number * 0.4
            if number % 10 == 0:
                self.journal.write("sshd", REFUSED, ago)
            elif number % 4 == 1:
                self.journal.write("chatty", f"error: number {number}", ago, 3)
            else:
                self.journal.write("slurmctld", f"sched: Allocate JobId={number} NodeList=node01", ago)
        answer = self.look()
        self.assertEqual({event["kind"] for event in answer["events"]}, {"login_refused", "other_error"})
        self.assertEqual(self.journal.most_at_once, d_aquila.IMPORTANT_LINES)
        self.assertLess(len(json.dumps(answer)), 200_000)


class FileTests(WithServer):
    def setUp(self) -> None:
        super().setUp()
        self.journal.write("systemd", "Started Session 1 of User alice.", happened.DAY)

    def test_other_servers_send_their_lines(self) -> None:
        self.append(
            "messages", f"{self.stamp(90)} oss01 kernel: {BROKEN}", f"{self.stamp(60)} master kernel: {BROKEN}",  # The second one is in the journal.
            "2026-12-24T20:59:30.123456+09:00 oss02.example.com kernel: " + BROKEN, "2026-12-24T11:59:40Z 10.0.0.9 kernel: " + BROKEN,
        )
        answer = self.look()
        self.assertEqual([(event["kind"], event["host"], event["last"]) for event in answer["events"]],
                         [("disk_error", "10.0.0.9", NOW - 20), ("disk_error", "oss02", NOW - 29.877), ("disk_error", "oss01", NOW - 90)])
        self.assertEqual([self.source(answer, name)[0] for name in ("messages", "secure")], ["ok", "not there"])

    def test_what_this_server_said_before_its_journal_begins(self) -> None:
        self.append("messages", f"{self.stamp(2 * happened.DAY)} master kernel: {BROKEN}", f"{self.stamp(3600)} localhost kernel: {BROKEN}", f"{self.stamp(3600)} MASTER kernel: {BROKEN}")
        answer = self.look(hours=168)
        self.assertEqual((self.counts(answer), answer["since"]), ({"disk_error master": 1}, NOW - 2 * happened.DAY))

    def test_another_server_tells_only_the_description_of_a_service(self) -> None:
        """Many versions of systemd do so. This server has files for the same services, and there both names stand."""
        folder = self.root / "usr/lib/systemd/system"
        folder.mkdir(parents=True)
        for name, text in {"mytool.service": "My tool", "mytool@.service": "One of many tools", "of-a-disk.service": "Tool for %f", "mytool.timer": "Every day"}.items():
            (folder / name).write_text(f"[Unit]\nDescription={text}\n\n[Service]\nExecStart=/usr/bin/mytool\n", encoding="utf-8")
        (folder / "another-name.service").symlink_to("mytool.service")
        self.assertEqual(d_aquila.service_names(), {"My tool": "mytool.service"})
        self.append("messages", *(f"{self.stamp(60)} node01 systemd[1]: {text}" for text in ("mytool.service: Failed with result 'signal'.", "Started My tool.")))
        self.assertEqual([(event["kind"], event["host"], event["over"]) for event in self.look()["events"]], [("service_failed", "node01", True)])

    def test_later_only_what_was_added_is_read(self) -> None:
        line = f"{self.stamp(60)} oss01 kernel: {BROKEN}"
        self.append("messages", line, line)
        self.assertEqual(self.counts(self.look()), {"disk_error oss01": 2})
        self.append("messages", f"{self.stamp(-10)} oss01 ker", end="")
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 2})  # The line is not complete.
        self.append("messages", f"nel: {BROKEN}")
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 3})
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 3})

    def test_a_file_that_is_put_aside(self) -> None:
        path = self.append("messages", f"{self.stamp(60)} oss01 kernel: {BROKEN}")
        self.look()
        self.append("messages", f"{self.stamp(50)} oss01 kernel: {BROKEN}")
        path.rename(path.with_name("messages-20261224"))
        self.append("messages", end="")
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 2})
        self.append("messages", f"{self.stamp(5)} oss01 kernel: {BROKEN}")
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 3})
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 3})

    def test_what_was_put_aside_before_the_first_look(self) -> None:
        self.append("syslog", f"{self.stamp(60)} oss01 kernel: {BROKEN}")
        self.append("syslog.1", f"{self.stamp(4000)} oss01 kernel: {BROKEN}")
        self.append("syslog.2.gz", "\x1f\x8b")
        old = self.append("syslog.3", f"{self.stamp(5000)} oss01 kernel: {BROKEN}")
        os.utime(old, (NOW - 8 * happened.DAY,) * 2)
        self.assertEqual(self.counts(self.look()), {"disk_error oss01": 2})

    def test_a_file_that_is_cut_short(self) -> None:
        path = self.append("messages", *[f"{self.stamp(60)} oss01 kernel: {BROKEN}"] * 3)
        self.look()
        path.write_text("", encoding="utf-8")
        self.append("messages", f"{self.stamp(5)} oss01 kernel: {BROKEN}")
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 4})

    def test_the_same_line_in_two_files(self) -> None:
        line = f"{self.stamp(60)} oss01 kernel: {BROKEN}"
        for name in ("syslog", "kern.log"):
            self.append(name, line, line)
        self.assertEqual(self.counts(self.look()), {"disk_error oss01": 2})
        line = f"{self.stamp(5)} oss01 kernel: {BROKEN}"
        self.append("syslog", line)
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 3})
        self.append("kern.log", line)
        self.assertEqual(self.counts(self.look(15)), {"disk_error oss01": 3})

    def test_what_is_no_proper_line(self) -> None:
        path = self.append("messages", "the end of a line that began in another file", f"{self.stamp(60)} oss01 app: one", "  two")
        with path.open("ab") as stream:
            stream.write(b"\0" * 5000 + f"{self.stamp(50)} oss01 app: \xff\xfe three\n".encode("latin-1"))
        os.utime(path, (NOW, NOW))
        self.assertEqual([line["text"] for line in self.look()["ordinary"]["lines"] if line["host"] == "oss01"], ["\ufffd\ufffd three", "one\n  two"])

    def test_only_the_end_of_a_big_file(self) -> None:
        self.replace(d_aquila, "FILE_BYTES", 1000)
        self.append("messages", *(f"{self.stamp(3600 - number)} oss01 app: line {number:04}" for number in range(600)))
        answer = self.look()
        lines = [line for line in answer["ordinary"]["lines"] if line["host"] == "oss01"]
        self.assertEqual((len(lines), lines[0]["text"], lines[-1]["text"]), (27, "line 0599", "line 0573"))
        self.assertEqual(self.source(answer, "messages"), ("limited", "lines only since 2026-12-24 20:09 (the newest 0 MB)"))

    def test_a_file_that_cannot_be_read(self) -> None:
        (self.root / "var/log/secure").mkdir()
        self.append("messages", f"{self.stamp(60)} oss01 kernel: {BROKEN}")
        answer = self.look()
        self.assertEqual((self.source(answer, "secure")[0], self.counts(answer)), ("limited", {"disk_error oss01": 1}))
        self.assertIn("secure", self.source(answer, "secure")[1])


class WindowsTests(WithServer):
    def setUp(self) -> None:
        super().setUp()
        self.replace(d_aquila, "IS_WINDOWS", True)
        self.replace(d_aquila, "hidden_subprocess_kwargs", dict)
        self.asked: list[str] = []
        self.answer: dict[str, object] = {"rows": {}, "said": {}, "cut": {}, "oldest": (NOW - 30 * happened.DAY) * 1000}
        self.replace(d_aquila.subprocess, "run", self.run_powershell)
        self.logs = d_aquila.ServerLogs()

    def run_powershell(self, command: list[str], **_options: object) -> mock.Mock:
        self.asked.append(command[-1])
        return mock.Mock(stdout=json.dumps(self.answer).encode())

    def row(self, ago: float, number: int, program: str, *values: str, level: int = 2) -> dict[str, object]:
        return {"Time": round((self.clock.now - ago) * 1000), "Id": number, "Level": level, "ProviderName": program, "Message": f"Something about {' '.join(values)}.", "Values": list(values)}

    def test_what_windows_tells(self) -> None:
        self.answer["rows"] = {"System1": self.row(60, 7034, "Service Control Manager", "Print Spooler", "1"), "Application9": self.row(2, 1000, "Application Error", "app.exe")}
        self.answer["said"] = {"Security": "Attempted to perform an unauthorized operation."}
        answer = self.look()
        self.assertEqual(self.counts(answer), {"service_failed master": 1, "program_crashed master": 1})
        self.assertEqual((answer["ready"], answer["since"]), (True, NOW - happened.DAY))
        self.assertEqual([self.source(answer, name)[0] for name in ("System", "Security", "Application", "journal")], ["ok", "limited", "ok", "not there"])
        self.assertIn(f"FromUnixTimeMilliseconds({int((NOW - happened.KEPT) * 1000)})", self.asked[0])
        self.answer["rows"] = {"Application9": self.row(2, 1000, "Application Error", "app.exe"), "Application10": self.row(1, 1000, "Application Error", "app.exe")}
        self.assertEqual(self.counts(self.look(15)), {"service_failed master": 1, "program_crashed master": 2})
        self.assertIn(f"FromUnixTimeMilliseconds({int((NOW - 5) * 1000)})", self.asked[1])

    def test_more_than_anybody_reads(self) -> None:
        self.answer["cut"] = {"System": (NOW - 7200) * 1000}
        answer = self.look()
        self.assertEqual(self.source(answer, "System"), ("limited", f"events only since {datetime.fromtimestamp(NOW - 7200):%Y-%m-%d %H:%M} (the newest 1000)"))
        self.assertEqual(self.source(self.logs.tell(1), "System")[0], "ok")

    def test_windows_does_not_answer(self) -> None:
        self.replace(d_aquila.subprocess, "run", mock.Mock(side_effect=FileNotFoundError("powershell")))
        answer = self.look()
        self.assertEqual((answer["ready"], [source["status"] for source in answer["sources"]]), (True, ["limited"] * 3))


class AskTests(unittest.TestCase):
    """The real way to ask, with a small program instead of journalctl."""

    def ask(self, program: str, most: int = 100, seconds: float = 20) -> tuple[list[dict], str, bool]:
        with mock.patch.object(accounts, "server_command", lambda command: [sys.executable, "-c", f"import sys, time\nsay = lambda text: print(text, flush=True)\n{program}", *command]), \
                mock.patch.object(d_aquila, "JOURNAL_SECONDS", seconds):
            return d_aquila.ask_journal(["-r", "SYSLOG_IDENTIFIER=sshd"], most)

    def test_lines_and_words(self) -> None:
        rows, said, whole = self.ask("print('Hint: not all', file=sys.stderr, flush=True)\nsay('{\"MESSAGE\": [237, 149, 156, 255]}')\nsay('{\"asked\": \"%s\"}' % ' '.join(sys.argv[1:]))")
        self.assertEqual((rows[0], said, whole), ({"MESSAGE": [237, 149, 156, 255]}, "Hint: not all", True))
        self.assertRegex(rows[1]["asked"], r"^journalctl --no-pager -a -o json --output-fields=MESSAGE,\S+ -r SYSLOG_IDENTIFIER=sshd$")

    def test_a_complaint_in_the_middle_of_a_line(self) -> None:
        rows, said, whole = self.ask("print('{\"num', end='', flush=True)\nfor _ in range(100): print('Bad message', file=sys.stderr, flush=True)\nsay('ber\": 1}')\nsys.exit(1)")
        self.assertEqual((rows, said.count("Bad message"), whole), ([{"number": 1}], 50, False))

    def test_a_program_that_hangs(self) -> None:
        rows, said, whole = self.ask("say('{\"number\": 1}')\ntime.sleep(60)", seconds=0.7)
        self.assertEqual((rows, said, whole), ([{"number": 1}], "stopped after 0.7 seconds", False))

    def test_a_program_that_never_ends(self) -> None:
        rows, said, whole = self.ask("while True: say('{\"number\": 1}')", most=50)
        self.assertEqual((len(rows), said, whole), (50, "stopped after 50 lines", False))

    def test_a_program_that_is_not_there(self) -> None:
        with mock.patch.object(accounts, "server_command", lambda command: ["/nowhere/journalctl"]):
            rows, said, whole = d_aquila.ask_journal([], 1)
        self.assertEqual((rows, whole), ([], False))
        self.assertIn("/nowhere/journalctl", said)

    def test_nothing_found_is_no_mistake_but_a_complaint_is(self) -> None:
        self.assertEqual(self.ask("sys.exit(1)"), ([], "", True))
        self.assertEqual(self.ask("sys.exit('Compiled without pattern matching support')"), ([], "Compiled without pattern matching support", False))

    def test_lines_that_nobody_can_read(self) -> None:
        rows, said, whole = self.ask("say('{\"text\": \"' + 'x' * 3000000 + '\"}')\nsay('{broken')\nsay('{\"number\": 2}')\nsys.stdout.write('{\"number\": 3')")
        self.assertEqual((rows, said, whole), ([{"number": 2}], "", True))


class PageTests(WithServer):
    def setUp(self) -> None:
        super().setUp()
        self.replace(d_aquila, "SERVER_LOGS", self.logs)
        self.replace(d_aquila, "LOGS", d_aquila.InTime(lambda: d_aquila.SERVER_LOGS.read(), None, good_for=10))

    def test_the_answer_for_the_page(self) -> None:
        self.journal.write("sshd", REFUSED, 60)
        problem = {"kind": "node.down", "place": "node05", "title": "node05 꺼짐", "detail": "Slurm 상태 DOWN", "since": NOW - 7200, "ended": NOW - 3600}
        with mock.patch.object(d_aquila.WATCHER.problems, "history", lambda at_once: [problem]):
            answer = d_aquila.logs()
        self.assertEqual([(event["kind"], event["host"], event["over"]) for event in answer["events"]], [("login_refused", "master", False), ("problem", "node05", True)])
        self.assertEqual(set(answer), {"host", "now", "since", "hours", "ready", "events", "left_out", "strip", "ordinary", "harmless", "sources", "servers"})
        json.dumps(answer)

    def test_what_calls_for_somebody_is_the_same_as_on_the_overview(self) -> None:
        """n2 is paused, and n3 stands there under a worse name already."""
        places = [("node.down", "n1"), ("node.down", "n2"), ("disk.failed", "n3/box:3 weak"), ("disk.failed", "n3/box:3")]
        rows = [{"kind": kind, "place": place, "server": place[:2], "title": place, "detail": "", "since": NOW - 7200, "ended": None} for kind, place in places]
        items = {f"{row['kind']}:{row['place']}": {**row, "opened": row["since"]} for row in rows}
        with mock.patch.multiple(d_aquila.WATCHER.problems, items=items, past=[], hushed=lambda now: lambda server: server == "n2"):
            answer = d_aquila.logs()
        found = {event["facts"]["title"]: (event["host"], event["level"], event["over"]) for event in answer["events"]}
        self.assertEqual(found, {"n1": ("n1", "bad", False), "n2": ("n2", "warn", False), "n3/box:3 weak": ("n3", "warn", False), "n3/box:3": ("n3", "bad", False)})

    def test_what_gets_worse_calls_for_somebody_all_the_time(self) -> None:
        """At first the worse one is only a sign and not in the log. The milder one must not go before it comes."""
        for kind, mild, worse in (("disk.full", "/home", "/home severe"), ("disk.failed", "n1/box:3 weak", "n1/box:3"), ("gpu.failed", "n1/0 weak", "n1/0")):
            with self.subTest(worse), tempfile.TemporaryDirectory() as folder:
                book, called = alerts.ProblemBook(Path(folder) / "alerts.json"), []
                for step in range(40):
                    places = [mild] if step < 20 else [mild, worse]
                    book.update(alerts.Findings(bad=[alerts.Problem(kind, place, place, "") for place in places]), NOW - 7200 + 30 * step)
                    with mock.patch.object(d_aquila.WATCHER, "problems", book):
                        called.append([event["level"] for event in d_aquila.logs()["events"]].count("bad"))
                self.assertEqual(called[19:], [1] * 21)

    def test_whoever_asks_soon_again_gets_the_same_answer(self) -> None:
        self.journal.write("sshd", REFUSED, 60)
        d_aquila.logs()
        asked = len(self.journal.asked)
        self.clock.go_on(5)
        d_aquila.logs(168)
        self.assertEqual(len(self.journal.asked), asked)
        self.clock.go_on(6)
        d_aquila.logs(1)
        self.assertEqual(len(self.journal.asked), asked + 1)

    def test_only_the_four_times_of_the_page(self) -> None:
        for hours in (0, 2, 25, -1):
            with self.assertRaises(HTTPException) as refused:
                d_aquila.logs(hours)
            self.assertEqual(refused.exception.status_code, 400)
        self.assertEqual(self.journal.asked, [])


if __name__ == "__main__":
    unittest.main()
