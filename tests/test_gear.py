"""What D-aquila makes of switches, UPS and the power units of racks: what is usual there, what is wrong now, and what somebody hears of it at night.

No device is needed. The reports are small and made up, and so is the clock, so that a week is over in a moment.
"""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import alerts, gear, gear_makers, snmp  # noqa: E402


NOW, MINUTE, HOUR, DAY = 1_790_000_000.0, 60, 3600, 86400
LONG_AGO = NOW - 30 * DAY
GB = 10**9
ONE_ROUND = 2**32  # After so many hundredths of a second the clock of a device begins anew. That is after 497 days.


# ---------------------------------------------------------------------------
# Reports, as gear.look() makes them
# ---------------------------------------------------------------------------


def port(name="Eth1/1", state="up", peer="", **values):
    return {"name": name, "note": "", "type": "ethernet", "state": state, "speed": 25 * GB if state == "up" else None, "since": LONG_AGO, **({"peer": {"name": peer}} if peer else {}), **values}


def report(kind, ports=(), parts=(), **values):
    """Judging changes it, so every look needs a new one."""
    about = {"kind": kind, "maker": "Example", "model": "X-1", "uptime": 100 * DAY * 100, "started": NOW - 100 * DAY, "looked": NOW, "counters": {}}
    return {**about, "parts": [dict(one) for one in parts], "ports": {str(row): one for row, one in enumerate(ports, 1)}, **values}


def switch(*ports, **values):
    return report(gear.SWITCH, ports, **values)


def ups(**values):
    return report(gear.UPS, **{"source": "mains", "battery": "ok", "charge": 100, "minutes": 40, **values})


def pdu(*loads, **values):
    return report(gear.PDU, loads=[{"kind": "phase", "name": name, "amps": amps, "limit": 16.0, "level": ""} for name, amps in loads], **values)


class Ear:
    """Somebody who gets the alarms at night, and the book that decides about them."""

    def __init__(self, test):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.book = alerts.ProblemBook(Path(folder.name) / "alerts.json")
        self.heard = []  # "urgent" or "later" for the start of a trouble, "solved" when somebody saw that it is over, "dropped" when nobody looks after it any more.
        self.quiet = set()  # The servers of which people hear anyway.

    def hear(self, rows, now):
        known = {key: item["server"] for key, item in self.book.items.items()}
        self.found = gear.findings(rows, self.quiet.__contains__, known)
        self.book.update(self.found, now)
        started, over = self.book.news("mail", gear.ALL_KINDS, now)
        keys = {id(item): key for key, item in self.book.items.items()}
        self.heard += [("urgent" if alerts.is_urgent(keys[id(item)]) else "later", item["title"]) for item in started] + [("dropped" if row.get("how") else "solved", row["title"]) for row in over]
        self.book.told(started, "mail", now)
        self.book.told_the_end(over, "mail", now)
        self.book.clean(["mail"], now)

    def open(self):
        return [problem["title"] for problem in self.book.open_problems()]


class Night(Ear):
    """One device that is looked at again and again."""

    def __init__(self, test, name="sw1"):
        super().__init__(test)
        self.name, self.now, self.memory, self.row = name, NOW, gear.Memory(), {}

    def look(self, one):
        judged = gear.judge({**one, "looked": self.now}, self.memory, self.now)
        self.row = {"name": self.name, "address": "192.0.2.5", "reach": "ok", "since": None, "restarts": self.memory.restarts, **judged}
        self.hear([self.row], self.now)

    def goes_on(self, minutes, make, every=1):
        """So long it is like that. make: a new report for each look."""
        for _ in range(round(minutes / every)):
            self.look(make())
            self.now += every * MINUTE

    def level(self, name):
        """How a port or a part was at the last look."""
        return next((one["level"], one["what"]) for one in (*self.row["ports"].values(), *self.row["parts"]) if one["name"] == name)


# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------


class Cables(unittest.TestCase):
    CUT, SLOW, SHAKY, WRONG = "sw1 포트 Eth1/1 연결 끊김", "sw1 포트 Eth1/1 속도가 느려짐", "sw1 포트 Eth1/1 자꾸 끊겼다가 붙음", "sw1 포트 Eth1/1 전송 오류가 늘고 있음"

    def setUp(self):
        self.night = Night(self)

    def plugged(self, minutes=5, every=1, **values):
        self.night.goes_on(minutes, lambda: switch(port(**values)), every)

    def pulled(self, minutes, every=1, **values):
        values.setdefault("since", self.night.now)
        self.night.goes_on(minutes, lambda: switch(port(state="down", **values)), every)

    def test_a_cable_of_a_server_is_told_once_and_so_is_its_end(self):
        self.plugged(peer="gpu01")
        cut = self.night.now
        self.pulled(5, since=cut)
        self.assertEqual(self.night.heard, [])  # A server that starts again is away for as long.
        self.pulled(90, since=cut)
        self.assertEqual(self.night.heard, [("urgent", self.CUT)])
        [problem] = self.night.book.open_problems()
        self.assertEqual((problem["key"], problem["since"], problem["server"]), ("link.down:sw1:port Eth1/1", cut, "gear:sw1"))
        self.assertIn("연결된 장비: gpu01", problem["detail"])  # Whoever goes there has to know which one to look at.
        self.plugged(30, peer="gpu01", since=self.night.now)
        self.assertEqual((self.night.heard[1:], self.night.open()), ([("solved", self.CUT)], []))

    def test_nobody_gets_up_for_a_cable_behind_which_no_server_is_known(self):
        self.plugged(note="복도 프린터")
        self.pulled(60, note="복도 프린터")
        self.assertEqual(self.night.heard, [("later", self.CUT)])
        self.assertIn("메모: 복도 프린터", self.night.book.open_problems()[0]["detail"])

    def test_two_servers_behind_one_port_are_worth_getting_up_for(self):
        self.night.goes_on(5, lambda: switch({**port(), "peer": {"name": "", "count": 2}}))
        self.pulled(60)
        self.assertEqual(self.night.heard, [("urgent", self.CUT)])

    def test_an_empty_socket_where_the_module_was_is_told_as_well(self):
        self.plugged(peer="gpu01")
        since = self.night.now
        self.night.goes_on(10, lambda: switch(port(state="empty", since=since)))
        self.assertEqual(self.night.heard, [("urgent", self.CUT)])
        self.assertIn("광모듈이나 케이블이 빠졌습니다", self.night.book.open_problems()[0]["detail"])

    def test_a_port_that_is_hardly_ever_in_use_says_nothing(self):
        for days, peer in ((3, ""), (0.5, "gpu01")):
            self.night = Night(self)
            self.plugged(since=NOW - days * DAY, peer=peer)
            self.pulled(60)
            self.assertEqual((self.night.heard, self.night.level("Eth1/1")), ([], ("free", "")), days)

    def test_a_new_server_is_known_after_a_day(self):
        self.pulled(5, since=LONG_AGO)
        self.plugged(25 * 60, 30, peer="gpu01", since=self.night.now)
        self.pulled(10)
        self.assertEqual(self.night.heard, [("urgent", self.CUT)])

    def test_a_port_that_somebody_switched_off_in_the_switch_is_no_trouble(self):
        self.plugged(peer="gpu01")
        self.night.goes_on(60, lambda: switch(port(state="off", since=self.night.now)))
        self.assertEqual((self.night.heard, self.night.level("Eth1/1")), ([], ("off", "")))
        self.pulled(60)  # It is switched on again, and nothing is plugged in yet.
        self.assertEqual(self.night.heard, [])

    def test_to_switch_off_the_port_ends_the_alarm_but_solves_nothing(self):
        self.plugged(peer="gpu01")
        self.pulled(30)
        self.night.goes_on(10, lambda: switch(port(state="off")))
        self.assertEqual((self.night.heard, self.night.open()), ([("urgent", self.CUT), ("dropped", self.CUT)], []))

    def test_a_notebook_that_comes_in_the_morning_and_leaves_in_the_evening(self):
        since = NOW
        for half_hour in range(5 * 7 * 48):
            hour, day = half_hour % 48 / 2, half_hour // 48 % 7
            state, since = "up" if 9 <= hour < 18 and day < 5 else "down", self.night.now if hour in (9, 18) else since
            self.night.goes_on(30, lambda: switch(port(state=state, since=since)), 30)
        self.assertEqual(self.night.heard, [])

    def test_a_port_that_became_slower(self):
        self.plugged()
        self.night.goes_on(30, lambda: switch(port(speed=10 * GB)))
        self.assertEqual(self.night.heard, [("later", self.SLOW)])
        self.assertIn("25Gb/s → 10Gb/s", self.night.book.open_problems()[0]["detail"])
        self.plugged(10)
        self.assertEqual(self.night.heard[1:], [("solved", self.SLOW)])

    def test_a_slow_port_that_saves_power_is_no_trouble(self):
        self.plugged(speed=GB)
        self.plugged(60, speed=GB // 10)
        self.assertEqual(self.night.heard, [])

    def test_a_speed_that_nobody_minds_for_a_week_is_the_usual_one(self):
        self.plugged()
        self.plugged(8 * 24 * 60, 30, speed=10 * GB)
        self.assertEqual((self.night.heard, self.night.open(), self.night.level("Eth1/1")), ([("later", self.SLOW), ("dropped", self.SLOW)], [], ("ok", "")))
        self.plugged(8 * 60, 30, speed=10 * GB)
        self.pulled(10)
        self.assertEqual(self.night.heard[2:], [("later", self.CUT)])  # It is watched like before.

    def test_a_port_that_comes_and_goes_is_one_alarm(self):
        self.plugged(peer="gpu01")
        for minute in range(40):
            self.night.goes_on(1, lambda: switch(port(state="down" if minute % 2 else "up", since=self.night.now - 10)))
        self.assertEqual(self.night.heard, [("later", self.SHAKY)])
        self.plugged(70, peer="gpu01", since=self.night.now)
        self.assertEqual((self.night.heard[1:], self.night.open()), ([("solved", self.SHAKY)], []))

    def test_a_port_that_comes_and_goes_faster_than_anybody_looks(self):
        """It is up whenever somebody looks, but since a moment ago each time."""
        self.plugged(peer="gpu01")
        self.night.goes_on(30, lambda: switch(port(peer="gpu01", since=self.night.now - 7)))
        self.assertEqual(self.night.heard, [("later", self.SHAKY)])

    def test_the_time_of_a_port_that_is_told_a_little_differently_each_time(self):
        """An answer that needs some seconds longer moves the time by as much. The port did nothing."""
        self.plugged()
        since = self.night.now
        self.night.goes_on(50, lambda: switch(port(since=since + (self.night.now - since) / MINUTE % 3 * 5)))
        self.assertEqual((self.night.heard, self.night.level("Eth1/1")), ([], ("ok", "")))
        self.night.goes_on(50, lambda: switch(port(since=self.night.now - 40 * MINUTE)))  # Its clock stands still.
        self.assertEqual((self.night.heard, self.night.level("Eth1/1")), ([], ("ok", "")))

    def test_a_cable_that_was_pulled_out_on_purpose_is_the_usual_thing_after_a_week(self):
        self.plugged(peer="gpu01")
        cut = self.night.now
        self.pulled(8 * 24 * 60, 30, since=cut)
        # It is not plugged in again, so nobody may hear that this was solved.
        self.assertEqual((self.night.heard, self.night.open(), self.night.level("Eth1/1")), ([("urgent", self.CUT), ("dropped", self.CUT)], [], ("free", "")))
        self.assertEqual(self.night.row["ports"]["1"].get("peer"), None)
        self.plugged(60, since=self.night.now)
        self.pulled(60)
        self.assertEqual(len(self.night.heard), 2)

    def test_a_server_that_was_moved_to_another_port(self):
        """Somebody plugged something else in where it was. When that is pulled out, nobody has to get up for the server."""
        second = {"since": NOW}
        self.night.goes_on(30, lambda: switch(port(peer="gpu01"), port("Eth1/2", "down", **second)))
        self.night.goes_on(10, lambda: switch(port(), port("Eth1/2", peer="gpu01", **second)))
        cut = self.night.now
        self.night.goes_on(60, lambda: switch(port(state="down", since=cut), port("Eth1/2", peer="gpu01", **second)))
        self.assertEqual(self.night.heard, [("later", self.CUT)])
        self.assertNotIn("gpu01", self.night.book.open_problems()[0]["detail"])

    def test_a_server_of_which_people_hear_anyway(self):
        self.plugged(peer="gpu01")
        self.night.quiet = {"gpu01"}
        self.pulled(60)
        self.assertEqual(self.night.heard, [])
        self.night.quiet = set()  # The server is told to be well, and its cable is still not there.
        self.pulled(1)
        self.assertEqual(self.night.heard, [("urgent", self.CUT)])
        self.night.quiet = {"gpu01"}  # From here nobody can tell whether it is over.
        self.pulled(60)
        self.assertEqual((len(self.night.heard), self.night.open()), (1, [self.CUT]))
        self.plugged(10, peer="gpu01", since=self.night.now)
        self.assertEqual(self.night.heard[1:], [("solved", self.CUT)])

    def test_a_port_that_the_switch_left_out_this_time_is_not_well_again(self):
        self.plugged(peer="gpu01")
        cut = self.night.now
        self.pulled(10, since=cut)
        self.night.goes_on(10, lambda: switch(port(state="unknown", speed=None, since=None)))
        self.assertEqual((self.night.heard, self.night.open()), ([("urgent", self.CUT)], [self.CUT]))

    def test_a_switch_that_does_not_note_when_a_port_changed(self):
        """Some say nothing, and some say for ever when they were started."""
        for since in (None, LONG_AGO):
            self.night = Night(self)
            self.plugged(60 * 24 * 10, 30, peer="gpu01", since=since)
            self.pulled(10, since=since)
            self.assertEqual(self.night.heard, [("urgent", self.CUT)], since)

    def test_what_was_like_that_before_anybody_looked_is_no_news(self):
        broken = [gear.part("supply", "전원 장치 2", "bad"), gear.part("supply", "전원 장치 1", "ok"), gear.part("fan", "팬 1", "ok", value=0, unit="rpm"), gear.part("fan", "팬 2", "ok", value=9000, unit="rpm")]
        self.night.goes_on(60, lambda: switch(port(state="down"), port("Eth1/2", "off"), port("Eth1/3", "empty", since=None), parts=broken))
        self.assertEqual(self.night.heard, [])


class Restarts(unittest.TestCase):
    """A switch that starts again: for some minutes nothing is as it was."""

    def setUp(self):
        self.night = Night(self)

    def started(self, *ports):
        """A look at a switch that started a little while ago. Its counters begin anew as well."""
        return switch(*ports, uptime=round((self.night.now - self.start) * 100), started=self.start, counters={"1": (1, 10, 10, 0, 0, 1, 1)})

    def restart(self):
        self.start = self.night.now + 30
        self.night.now += 4 * MINUTE  # So long it says nothing.

    def test_a_restart_is_no_alarm(self):
        self.night.goes_on(5, lambda: switch(port(peer="gpu01"), counters={"1": (1, 5000, 5000, 0, 0, 9, 9)}))
        self.restart()
        self.night.goes_on(2, lambda: self.started(port(state="down", since=None)))
        self.night.goes_on(60, lambda: self.started(port(peer="gpu01", since=self.start + 5 * MINUTE)))
        self.assertEqual((self.night.heard, self.night.memory.restarts), ([], [self.start]))
        cut = self.night.now
        self.night.goes_on(10, lambda: self.started(port(state="down", since=cut)))
        self.assertEqual(self.night.heard, [("urgent", "sw1 포트 Eth1/1 연결 끊김")])  # What was usual before it still is.

    def test_ports_that_come_later_than_the_others_are_still_known(self):
        """The second switch of a stack needs some minutes more. If one of its cables does not come back, somebody has to hear of it."""
        first, second = port("Eth1/1", peer="gpu01"), port("Eth2/1", peer="gpu02")
        self.night.goes_on(5, lambda: switch(first, second))
        self.restart()
        self.night.goes_on(3, lambda: self.started(port("Eth1/1", peer="gpu01", since=self.start + 60)))
        self.night.goes_on(10, lambda: self.started(port("Eth1/1", peer="gpu01", since=self.start + 60), port("Eth2/1", "down", since=None)))
        self.assertEqual(self.night.heard, [("urgent", "sw1 포트 Eth2/1 연결 끊김")])
        self.assertIn("gpu02", self.night.book.open_problems()[0]["detail"])

    def test_ports_that_never_come_back_are_forgotten_one_day(self):
        self.night.goes_on(5, lambda: switch(port("Eth1/1"), port("Eth2/1")))
        self.night.goes_on(8 * 24 * 60, lambda: switch(port("Eth1/1")), 30)
        cut = "sw1 포트 Eth2/1 연결 끊김"
        self.assertEqual((list(self.night.memory.ports), self.night.heard), (["Eth1/1"], [("later", cut), ("dropped", cut)]))  # Nobody put it back, so it was not solved.

    def test_a_clock_that_begins_anew_after_497_days_is_no_restart(self):
        self.night.goes_on(1, lambda: switch(port(), uptime=ONE_ROUND - 3000))
        self.night.goes_on(5, lambda: switch(port(), uptime=3000))
        self.assertEqual((self.night.memory.restarts, self.night.heard), ([], []))


class PortsThatLeaveTheList(unittest.TestCase):
    """Some switches do not list a port without an optic, and a switch of a stack takes its ports along when it dies."""

    def setUp(self):
        self.night = Night(self)

    def both(self):
        return [port("Eth1/1", peer="gpu01"), port("Eth2/9", peer="gpu02"), port("Eth2/10", "down"), port("Eth2/11", "off"), port("Eth3/1")]

    def test_a_switch_of_a_stack_that_dies(self):
        self.night.goes_on(5, lambda: switch(*self.both()))
        self.night.goes_on(60, lambda: switch(self.both()[0], self.both()[4]))
        self.assertEqual(self.night.heard, [("urgent", "sw1 포트 Eth2/9 연결 끊김")])  # Nobody misses the sockets that nobody used.
        self.assertEqual([one["name"] for one in self.night.row["ports"].values()], ["Eth1/1", "Eth2/9", "Eth3/1"])
        [problem] = self.night.book.open_problems()
        self.assertIn("장비의 포트 목록에서 사라졌습니다.", problem["detail"])
        self.assertIn("연결된 장비: gpu02", problem["detail"])
        self.night.goes_on(5, lambda: switch(*self.both()))
        self.assertEqual((self.night.heard[1:], self.night.open()), ([("solved", "sw1 포트 Eth2/9 연결 끊김")], []))

    def test_another_switch_in_the_same_place_misses_no_port_of_the_old_one(self):
        self.night.goes_on(5, lambda: switch(*self.both()))
        self.night.goes_on(60, lambda: switch(port("swp1", peer="gpu01"), port("swp2", peer="gpu02")))
        self.assertEqual((self.night.heard, [one["name"] for one in self.night.row["ports"].values()]), ([], ["swp1", "swp2"]))

    def test_ports_are_in_the_order_in_which_people_count(self):
        self.assertEqual(sorted(["Eth1/10", "eth1/9", "Eth2/1", "mgmt0", "Eth1/9/2"], key=gear.natural), ["eth1/9", "Eth1/9/2", "Eth1/10", "Eth2/1", "mgmt0"])


class Counters(unittest.TestCase):
    """What goes through a port, and how much of it was broken on its way."""

    def through(self, before, after, minutes=1, **values):
        """What goes in and out, from two looks. Each is: 64 bits or not, bytes in, bytes out."""
        night = Night(self)
        night.look(switch(port(), counters={"1": (*before, 0, 0, 0, 0)}))
        night.now += minutes * MINUTE
        night.look(switch(port(), counters={"1": (*after, 0, 0, 0, 0)}, **values))
        return night.row["ports"]["1"].get("in"), night.row["ports"]["1"].get("out")

    def test_bytes_a_second(self):
        self.assertEqual(self.through((1, 1000, 1000), (1, 6_000_001_000, 1600)), (100_000_000, 10))
        self.assertEqual(self.through((1, 0, 0), (1, 600, 0)), (10, 0))  # Nothing went out, and that is known.

    def test_a_small_counter_begins_anew_after_four_billion(self):
        self.assertEqual(self.through((0, ONE_ROUND - 1000, 0), (0, 5000, 600)), (100, 10))

    def test_a_counter_that_jumped_is_no_traffic(self):
        self.assertEqual(self.through((1, 10**15, 0), (1, 5000, 600)), (None, 10))  # Smaller than before. One with 64 bits does not come round.
        self.assertEqual(self.through((0, 1000, 0), (0, 500, 600)), (None, 10))  # Far away from four billion.
        self.assertEqual(self.through((1, 0, 0), (1, 10**15, 600)), (None, 10))  # More than fits through the cable.

    def test_what_cannot_be_compared(self):
        self.assertEqual(self.through((1, -1, 0), (1, 600, 600)), (None, 10))  # The device left it out.
        self.assertEqual(self.through((0, 0, 0), (1, 600, 600)), (None, None))  # Another counter than the last time.
        self.assertEqual(self.through((1, 0, 0), (1, 600, 600), minutes=90), (None, None))  # That was too long ago.
        self.assertEqual(self.through((1, 0, 0), (1, 600, 600), uptime=500), (None, None))  # It was started again in the meantime.

    def errors(self, night, minutes, errors, packets=100_000):
        def look():
            self.wrong, self.packets = self.wrong + errors, self.packets + packets
            return switch(port(peer="gpu01"), counters={"1": (1, 0, 0, self.wrong, 0, self.packets, 0)})

        night.goes_on(minutes, look)

    def test_errors_that_go_on_are_told_until_they_stop(self):
        night, self.wrong, self.packets = Night(self), ONE_ROUND - 500, 0  # Its counter comes round in the middle.
        self.errors(night, 5, 0)
        self.errors(night, 20, 50)
        self.assertEqual(night.heard, [("later", Cables.WRONG)])
        self.errors(night, 14, 0)
        self.assertEqual(len(night.heard), 1)  # That they stopped for some minutes means nothing.
        self.errors(night, 10, 0)
        self.assertEqual((night.heard[1:], night.open()), ([("solved", Cables.WRONG)], []))

    def test_a_burst_of_errors_or_a_few_among_very_many_packets_are_normal(self):
        for minutes, errors, packets in ((1, 50_000, 100_000), (2, 50_000, 100_000), (60, 50, 100_000_000), (60, 1, 5000)):
            night, self.wrong, self.packets = Night(self), 0, 0
            self.errors(night, 5, 0)
            self.errors(night, minutes, errors, packets)
            self.errors(night, 20, 0)
            self.assertEqual(night.heard, [], (minutes, errors, packets))


# ---------------------------------------------------------------------------
# UPS
# ---------------------------------------------------------------------------


class Batteries(unittest.TestCase):
    GONE, EMPTY, OFF, LOST = "ups1 정전, 배터리로 동작 중", "ups1 배터리가 곧 바닥남", "ups1 출력이 꺼져 있음", "ups1 UPS 본체와 관리 카드의 통신이 끊김"

    def setUp(self):
        self.night = Night(self, "ups1")

    def on_battery(self, so_long, **values):
        """The power went out twenty seconds before the first of these looks."""
        gone = self.night.now - 20
        self.night.goes_on(so_long, lambda: ups(**{"source": "battery", "seconds": self.night.now - gone, "charge": 90, "minutes": 35, **values}))
        return gone

    def test_the_power_fails_and_comes_back(self):
        self.night.goes_on(5, ups)
        gone = self.on_battery(2)
        self.assertEqual(self.night.heard, [("urgent", self.GONE)])  # After one minute. The battery may last for only five.
        [problem] = self.night.book.open_problems()
        self.assertEqual((problem["key"], problem["since"]), ("ups.power:ups1:output:전원 공급", gone))
        self.assertIn("남은 시간 약 35분 · 배터리 90%", problem["detail"])
        self.on_battery(30)
        self.night.goes_on(5, ups)
        self.assertEqual((self.night.heard[1:], self.night.open()), ([("solved", self.GONE)], []))

    def test_a_battery_that_is_nearly_empty_is_the_most_urgent_of_all(self):
        for values in ({"minutes": 9}, {"charge": 18}, {"battery": "low"}, {"alarms": [3]}, {"alarms": [2, 4], "source": None}, {"minutes": None, "charge": 5}):
            self.night = Night(self, "ups1")
            self.on_battery(5)
            self.on_battery(5, **values)
            self.assertEqual(self.night.heard, [("urgent", self.GONE), ("urgent", self.EMPTY)], values)
            problem = next(problem for problem in self.night.book.open_problems() if problem["title"] == self.EMPTY)
            self.assertEqual((problem["key"], problem["urgent"]), ("ups.power:ups1:battery:배터리 severe", True))
            self.assertIn("서버를 지금 안전하게 끄세요", problem["detail"])
            self.night.goes_on(5, lambda: ups(charge=18, minutes=9))  # It is charged again.
            self.assertEqual((sorted(self.night.heard[2:]), self.night.open()), ([("solved", self.EMPTY), ("solved", self.GONE)], []), values)

    def test_the_battery_is_empty_and_the_ups_switches_its_output_off(self):
        """All servers behind it lose their power now, and that is worse than what people heard before. Nothing is over."""
        for off in ({"battery": "low", "charge": 2, "minutes": None}, {"charge": 9, "minutes": None}, {"charge": 15, "minutes": 6, "replace": True}, {"alarms": [4, 15, 23], "charge": None}):
            self.night = Night(self, "ups1")
            self.on_battery(20)
            self.on_battery(10, charge=15, minutes=6)
            self.night.goes_on(120, lambda: ups(source="none", **off))
            self.assertEqual(self.night.heard, [("urgent", self.GONE), ("urgent", self.EMPTY), ("urgent", self.OFF)], off)
            self.night.goes_on(10, lambda: ups(charge=40))
            self.assertEqual((sorted(self.night.heard[3:]), self.night.open()), ([("solved", self.EMPTY), ("solved", self.OFF)], []), off)

    def test_a_ups_that_switches_itself_off_before_its_battery_is_empty(self):
        """Some programs do so once all servers are down. Nobody has to hear hours later that the rest of the battery is used up."""
        self.on_battery(20)
        for charge in (45, 30, 19, 5):
            self.night.goes_on(60, lambda: ups(source="none", charge=charge, minutes=charge / 2))
        self.assertEqual(self.night.heard, [("urgent", self.GONE), ("urgent", self.OFF)])

    def test_right_after_the_power_came_back_it_would_not_last_for_another_time(self):
        self.on_battery(5, battery="low")
        self.night.goes_on(30, lambda: ups(battery="low", charge=8))
        self.assertEqual(sorted(self.night.heard[2:]), [("later", "ups1 배터리가 거의 비어 있음"), ("solved", self.EMPTY), ("solved", self.GONE)])
        self.night.goes_on(5, ups)
        self.assertEqual((self.night.heard[5:], self.night.open()), ([("solved", "ups1 배터리가 거의 비어 있음")], []))

    def test_an_old_battery_can_wait_until_the_morning(self):
        for values in ({"replace": True}, {"alarms": [1]}):
            self.night = Night(self, "ups1")
            self.night.goes_on(10, lambda: ups(**values))
            self.assertEqual(self.night.heard, [("later", "ups1 배터리를 교체할 때가 됨")], values)

    def test_a_broken_battery(self):
        self.night.goes_on(10, lambda: ups(battery="fault", replace=True))
        self.assertEqual(self.night.heard, [("urgent", "ups1 배터리 고장")])

    def test_a_ups_that_tests_itself_has_power(self):
        """It uses its battery for some minutes, and each kind says otherwise that this is a test."""
        for values in ({"testing": True}, {"alarms": [2, 24]}, {"source": "test"}, {"source": "test", "alarms": [2]}):
            self.night = Night(self, "ups1")
            self.night.goes_on(5, ups)
            self.on_battery(9, **values)
            self.assertEqual((self.night.heard, self.night.row["source"]), ([], "test"), values)
            self.night.goes_on(5, ups)
            self.assertEqual(self.night.heard, [], values)

    def test_a_test_that_never_ends_is_no_test(self):
        gone = self.on_battery(9, testing=True)
        self.night.goes_on(5, lambda: ups(source="battery", testing=True, seconds=self.night.now - gone))
        self.assertEqual(self.night.heard, [("urgent", self.GONE)])
        self.assertEqual(self.night.book.open_problems()[0]["since"], gone)

    def test_a_power_failure_right_after_a_test_does_not_wait(self):
        self.on_battery(9, testing=True)
        self.on_battery(3)
        self.assertEqual(self.night.heard, [("urgent", self.GONE)])

    def test_without_the_battery_in_between(self):
        for values in ({"source": "bypass"}, {"source": None, "alarms": [9]}):
            self.night = Night(self, "ups1")
            self.night.goes_on(5, lambda: ups(**values))
            self.assertEqual(self.night.heard, [("later", "ups1 바이패스로 동작 중")], values)

    def test_an_output_that_is_off(self):
        self.night.goes_on(5, lambda: ups(source="none"))
        self.assertEqual(self.night.heard, [("urgent", self.OFF)])
        self.night.goes_on(5, ups)
        self.assertEqual((self.night.heard[1:], self.night.open()), ([("solved", self.OFF)], []))

    def test_a_card_that_lost_its_ups_knows_nothing(self):
        for values in ({"lost": True}, {"alarms": [20]}):
            self.night = Night(self, "ups1")
            self.night.goes_on(5, lambda: ups(load=30, heat=25, watts=900, **values))
            self.assertEqual(self.night.heard, [("urgent", self.LOST)], values)
            self.assertEqual(gear.NOW_ONLY & self.night.row.keys(), set())  # The card still tells the last values. They would look like those of now.
            self.assertEqual({one["level"] for one in self.night.row["parts"]} - {"unknown"}, {"bad"})

    def test_a_power_failure_goes_on_while_the_card_knows_nothing(self):
        self.on_battery(5)
        self.night.goes_on(20, lambda: ups(source="battery", lost=True))
        self.assertEqual((self.night.heard, sorted(self.night.open())), ([("urgent", self.GONE), ("urgent", self.LOST)], sorted([self.GONE, self.LOST])))
        self.night.goes_on(5, ups)
        self.assertEqual((sorted(self.night.heard[2:]), self.night.open()), ([("solved", self.LOST), ("solved", self.GONE)], []))

    def test_a_load_that_swings_around_its_limit(self):
        def levels(*loads):
            return [(self.night.look(ups(load=load)), self.night.level("부하")[0], setattr(self.night, "now", self.night.now + MINUTE))[1] for load in loads]

        self.assertEqual(levels(79, 79.9, 81, 82, 79, 80, 81), ["ok"] * 7)  # Everything is a little too much for a moment.
        self.assertEqual(levels(81, 78, 76, 80, 75, 79), ["warn"] * 6)
        self.assertEqual(levels(74.9, 79, 79.9), ["ok"] * 3)
        self.assertEqual(levels(100, 98, 99, 98.5, 101), ["bad"] * 5)
        self.assertEqual(levels(97.9), ["warn"])  # That is still a lot, and it has been for longer than five minutes.
        self.assertEqual([title for _, title in self.night.heard], ["ups1 부하가 높음", "ups1 부하가 높음", "ups1 과부하"])

    def test_a_load_at_its_limit_for_hours_is_one_alarm(self):
        loads = [99, 101, 98, 100, 99.5]
        self.night.goes_on(120, lambda: ups(load=loads[round((self.night.now - NOW) / MINUTE) % 5]))
        self.assertEqual(self.night.heard, [("urgent", "ups1 과부하")])
        self.assertIn("용량의", self.night.book.open_problems()[0]["detail"])

    def test_too_much_load_by_the_word_of_the_ups_alone(self):
        for load in (None, 60):
            self.night = Night(self, "ups1")
            self.night.goes_on(5, lambda: ups(alarms=[8], load=load))
            self.assertEqual(self.night.heard, [("urgent", "ups1 과부하")], load)
            self.night.goes_on(5, lambda: ups(load=load))
            self.assertEqual((self.night.heard[1:], self.night.open()), ([("solved", "ups1 과부하")], []), load)

    def test_the_heat_of_the_battery(self):
        def levels(*heats):
            return [(self.night.look(ups(heat=heat)), self.night.level("배터리 온도")[0])[1] for heat in heats]

        self.assertEqual(levels(39, 40, 38, 37.9, 39.9), ["ok", "warn", "warn", "ok", "ok"])
        self.assertEqual(levels(50, 47, 46.9, 38, 37), ["bad", "bad", "warn", "warn", "ok"])

    def test_what_a_ups_complains_about_by_its_number(self):
        for number, (level, kind, what) in gear.ALARMS.items():
            self.night = Night(self, "ups1")
            self.night.goes_on(5, ups)
            self.night.goes_on(10, lambda: ups(alarms=[number]))
            self.assertEqual(self.night.heard, [("urgent" if level == "bad" else "later", f"ups1 {what}")], number)
            self.assertEqual([one["kind"] for one in self.night.row["parts"] if one["level"] in gear.TROUBLES], [kind])
            self.night.goes_on(5, ups)
            # The UPS itself took it back, so it is over and not only forgotten.
            self.assertEqual((self.night.heard[1:], self.night.open()), ([("solved", f"ups1 {what}")], []), number)

    def test_a_value_that_is_left_out_is_not_well_again(self):
        """Nobody can tell how it is then, so nobody may hear that it was solved."""
        broken = gear.part("other", "UPS 본체", "bad", "UPS 본체 고장")
        for title, values in (("ups1 과부하", {"load": 101}), ("ups1 배터리 온도가 높음", {"heat": 55}), ("ups1 UPS 본체 고장", {"parts": [broken]})):
            self.night = Night(self, "ups1")
            self.night.goes_on(10, lambda: ups(**values))
            self.night.goes_on(10, ups)
            self.assertEqual((self.night.heard, self.night.open()), ([("urgent", title), ("dropped", title)], []))

    def test_two_that_mean_the_same_are_one_alarm(self):
        self.night.goes_on(10, lambda: ups(source="none", alarms=[14, 15, 23]))
        self.assertEqual(self.night.heard, [("urgent", self.OFF)])

    def test_without_power_nobody_needs_to_hear_that_the_input_is_wrong(self):
        self.on_battery(5, alarms=[2, 6])
        self.assertEqual(self.night.heard, [("urgent", self.GONE)])

    def test_a_test_that_failed(self):
        for values in ({"tested": "failed"}, {"alarms": [19]}, {"alarms": [19], "tested": "ok"}):
            self.night = Night(self, "ups1")
            self.night.goes_on(5, lambda: ups(**values))
            self.assertEqual(self.night.heard, [("later", "ups1 자가 진단에 실패")], values)

    def test_what_a_ups_does_not_tell_is_nowhere(self):
        self.night.goes_on(5, lambda: report(gear.UPS, source=None, battery="unknown"))
        self.assertEqual(([(one["kind"], one["level"]) for one in self.night.row["parts"]], self.night.row["level"]), ([("battery", "unknown")], "unknown"))


# ---------------------------------------------------------------------------
# Power units of racks
# ---------------------------------------------------------------------------


class RackPower(unittest.TestCase):
    def setUp(self):
        self.night = Night(self, "pdu1")

    def test_only_the_phase_that_has_too_much_is_told(self):
        self.night.goes_on(6, lambda: pdu(("L1", 5.0), ("L2", 13.5), ("L3", 5.0)))
        self.assertEqual([load["level"] for load in self.night.row["loads"]], ["ok", "warn", "ok"])
        self.night.goes_on(5, lambda: pdu(("L1", 5.0), ("L2", 13.5), ("L3", 5.0)))
        self.assertEqual(self.night.heard, [("later", "pdu1 L2 한계에 가까움")])
        [problem] = self.night.book.open_problems()
        self.assertEqual(problem["key"], "ups.power:pdu1:load:L2 weak")
        self.assertIn("13.5A / 16A", problem["detail"])
        self.assertEqual([load["percent"] for load in self.night.row["loads"]], [31.2, 84.4, 31.2])

    def test_a_current_that_swings_around_the_limit(self):
        def levels(*amps):
            return [(self.night.look(pdu(("L1", value))), self.night.level("L1")[0], setattr(self.night, "now", self.night.now + MINUTE))[1] for value in amps]

        self.assertEqual(levels(12.7, 12.8, 12.3, 12.8, 12.8, 12.9), ["ok"] * 6)  # Eighty percent are 12.8, and it has to go on for five minutes.
        self.assertEqual(levels(12.8, 12.1, 12.8, 12.0), ["warn"] * 4)
        self.assertEqual(levels(11.9, 12.7), ["ok"] * 2)
        self.assertEqual(levels(16.0, 15.7, 15.9), ["bad"] * 3)
        self.assertEqual(self.night.level("L1")[1], "과부하")
        self.assertNotEqual(levels(15.6), ["bad"])

    def test_too_much_is_told_at_once(self):
        self.night.goes_on(5, lambda: pdu(("L1", 5.0)))
        self.night.goes_on(2, lambda: pdu(("L1", 16.4)))
        self.assertEqual(self.night.heard, [("urgent", "pdu1 L1 과부하")])

    def test_the_unit_itself_knows_its_limit_best(self):
        for level, heard in (("bad", [("urgent", "pdu1 L1 과부하")]), ("warn", [("later", "pdu1 L1 한계에 가까움")]), ("ok", []), ("unknown", []), ("", [])):
            self.night = Night(self, "pdu1")
            self.night.goes_on(10, lambda: report(gear.PDU, loads=[{"kind": "phase", "name": "L1", "amps": 9.0, "limit": None, "level": level}]))
            self.assertEqual((self.night.heard, self.night.row["loads"][0]["percent"]), (heard, None), level)
            self.assertEqual(self.night.level("L1")[0], level or "ok")

    def test_a_breaker_that_tripped(self):
        def breakers(third):
            return pdu(("L1", 5.0), parts=[gear.part("breaker", f"차단기 {number}", level, gear_makers.TRIPPED) for number, level in ((1, "ok"), (2, "ok"), (3, third))])

        self.night.goes_on(5, lambda: breakers("ok"))
        self.night.goes_on(60, lambda: breakers("bad"))
        self.assertEqual(self.night.heard, [("urgent", "pdu1 차단기 3 내려감")])
        self.night.goes_on(5, lambda: breakers("ok"))
        self.assertEqual(self.night.heard[1:], [("solved", "pdu1 차단기 3 내려감")])

    def test_a_unit_that_only_says_how_many_things_are_wrong(self):
        self.night.goes_on(5, lambda: pdu(("L1", 5.0), complaints=0))
        self.assertEqual(self.night.level("장비의 경고"), ("ok", ""))
        self.night.goes_on(5, lambda: pdu(("L1", 5.0), complaints=2))
        self.assertEqual(self.night.heard, [("urgent", "pdu1 장비가 이상을 알림")])
        self.assertIn("2건", self.night.book.open_problems()[0]["detail"])

    def test_one_trouble_is_one_alarm(self):
        self.night.goes_on(10, lambda: pdu(("L1", 16.4), complaints=1, parts=[gear.part("other", "본체", "warn")]))
        self.assertEqual(self.night.heard, [("urgent", "pdu1 L1 과부하")])


class TwoSources(unittest.TestCase):
    def test_one_side_without_power_is_one_alarm(self):
        def both(first, left):
            return report(gear.ATS, using="B", parts=[gear.part("input", "전원 A", first, gear_makers.NO_POWER), gear.part("input", "전원 B", "ok"), gear.part("input", "전원 이중화", left, gear_makers.ONE_LEFT)])

        night = Night(self, "ats1")
        night.goes_on(5, lambda: both("ok", "ok"))
        night.goes_on(60, lambda: both("bad", "warn"))
        self.assertEqual((night.heard, len(night.open())), ([("urgent", "ats1 전원 A 들어오는 전원이 끊김")], 1))
        self.assertEqual(night.book.open_problems()[0]["key"], "ups.power:ats1:input:전원 A")
        night.goes_on(5, lambda: both("ok", "ok"))
        self.assertEqual((night.heard[1:], night.open()), ([("solved", "ats1 전원 A 들어오는 전원이 끊김")], []))

    def test_one_that_only_says_that_one_side_is_left(self):
        night = Night(self, "ats1")
        night.goes_on(10, lambda: report(gear.ATS, parts=[gear.part("input", "전원 이중화", "warn", gear_makers.ONE_LEFT)]))
        self.assertEqual(night.heard, [("later", "ats1 전원 이중화 한쪽 전원만 쓸 수 있음")])


# ---------------------------------------------------------------------------
# Fans and power supplies
# ---------------------------------------------------------------------------


class Pieces(unittest.TestCase):
    OUT = "sw1 전원 장치 2 빠짐"

    def setUp(self):
        self.night = Night(self)

    def fans(self, *turns):
        return switch(port(), parts=[gear.part("fan", f"팬 {number}", "ok", value=value, unit="rpm") for number, value in enumerate(turns, 1)])

    def supplies(self, *levels):
        """One level for each place, and None for one that is not in the list."""
        return switch(port(), parts=[gear.part("supply", f"전원 장치 {number}", level) for number, level in enumerate(levels, 1) if level])

    def test_a_fan_that_stops(self):
        self.night.goes_on(5, lambda: self.fans(9000, 9000, 9000))
        self.night.goes_on(30, lambda: self.fans(9000, 0, 9000))
        self.assertEqual(self.night.heard, [("urgent", "sw1 팬 2 멈춤")])
        self.night.goes_on(5, lambda: self.fans(9000, 8000, 9000))
        self.assertEqual(self.night.heard[1:], [("solved", "sw1 팬 2 멈춤")])

    def test_fans_that_all_rest_because_it_is_cool(self):
        self.night.goes_on(5, lambda: self.fans(9000, 9000))
        self.night.goes_on(60, lambda: self.fans(0, 0))
        self.assertEqual(self.night.heard, [])

    def test_a_power_supply_that_fails(self):
        self.night.goes_on(5, lambda: self.supplies("ok", "ok"))
        self.night.goes_on(30, lambda: self.supplies("ok", "bad"))
        self.assertEqual(self.night.heard, [("urgent", "sw1 전원 장치 2 고장")])
        self.assertEqual(self.night.book.open_problems()[0]["key"], "gear.failed:sw1:supply:전원 장치 2")

    def test_one_that_is_pulled_out_and_put_back(self):
        """Some say that the place is empty, and with others it is not in the list any more."""
        for place in ("empty", None):
            self.night = Night(self)
            self.night.goes_on(5, lambda: self.supplies("ok", "ok"))
            self.night.goes_on(30, lambda: self.supplies("ok", place))
            self.assertEqual((self.night.heard, self.night.level("전원 장치 2")), ([("urgent", self.OUT)], ("bad", "빠짐")), place)
            self.night.goes_on(5, lambda: self.supplies("ok", "ok"))
            self.assertEqual((self.night.heard[1:], self.night.open()), ([("solved", self.OUT)], []), place)

    def test_one_that_stays_out_for_a_week(self):
        for place in ("empty", None):
            self.night = Night(self)
            self.night.goes_on(5, lambda: self.supplies("ok", "ok"))
            self.night.goes_on(8 * 24 * 60, lambda: self.supplies("ok", place), 30)
            # Nobody put it back, so it was not solved.
            self.assertEqual((self.night.heard, self.night.open()), ([("urgent", self.OUT), ("dropped", self.OUT)], []), place)

    def test_a_second_one_that_nobody_ever_plugged_in(self):
        for place in ("empty", "bad", "warn", None):
            self.night = Night(self)
            self.night.goes_on(60, lambda: self.supplies("ok", place))
            self.assertEqual((self.night.heard, self.night.row["level"]), ([], "note" if place in ("bad", "warn") else "ok"), place)

    def test_a_list_that_suddenly_is_empty(self):
        """Then the device only tells less than before. Without all of its power supplies it would not say a word."""
        self.night.goes_on(5, lambda: self.supplies("ok", "ok"))
        self.night.goes_on(60, lambda: switch(port()))
        self.assertEqual((self.night.heard, self.night.row["parts"]), ([], []))
        self.night.goes_on(5, lambda: self.supplies("ok", None))
        self.assertEqual(self.night.heard, [("urgent", self.OUT)])  # Now it talks again, and one is really not there.

    def test_the_last_one_fails_while_the_other_is_away(self):
        self.night.goes_on(5, lambda: self.supplies("ok", "ok"))
        self.night.goes_on(30, lambda: self.supplies("ok", None))
        self.night.goes_on(30, lambda: self.supplies("warn", None))
        self.assertEqual((self.night.heard, sorted(self.night.open())), ([("urgent", self.OUT), ("later", "sw1 전원 장치 1 이상 징후")], ["sw1 전원 장치 1 이상 징후", self.OUT]))

    def test_the_state_of_the_whole_device_is_told_only_without_a_reason(self):
        def whole(level, *others):
            return switch(port(), parts=[gear.part("other", "본체", level), *others])

        self.night.goes_on(5, lambda: whole("ok", gear.part("fan", "팬 1", "ok")))
        self.night.goes_on(10, lambda: whole("bad", gear.part("fan", "팬 1", "ok")))
        self.assertEqual(self.night.heard, [("urgent", "sw1 본체 고장")])
        self.night.goes_on(10, lambda: whole("bad", gear.part("fan", "팬 1", "bad")))
        # The other alarm speaks for it from now on. That is not the same as solved.
        self.assertEqual((sorted(self.night.heard[1:]), self.night.open()), ([("dropped", "sw1 본체 고장"), ("urgent", "sw1 팬 1 고장")], ["sw1 팬 1 고장"]))

    def test_a_broken_unit_with_a_weak_part_is_two_troubles(self):
        """A weak fan does not explain why the whole switch says that it is broken."""
        self.night.goes_on(5, lambda: switch(port(), parts=[gear.part("other", "본체", "ok"), gear.part("fan", "팬 1", "ok")]))
        self.night.goes_on(10, lambda: switch(port(), parts=[gear.part("other", "본체", "bad"), gear.part("fan", "팬 1", "warn")]))
        self.assertEqual(sorted(self.night.heard), [("later", "sw1 팬 1 이상 징후"), ("urgent", "sw1 본체 고장")])

    def test_parts_that_are_called_otherwise_after_an_update(self):
        """The same switch with the same number, and its new software counts the fans from zero. Not one of them was pulled out."""
        def like(name):
            return switch(port(), parts=[gear.part(kind, name.format(what, number), "ok") for kind, what in (("supply", "PSU"), ("fan", "Fan")) for number in (1, 2)], serial="ONE0001")

        self.night.goes_on(5, lambda: like("{} {}"))
        self.night.goes_on(60, lambda: like("{}-0{}"))
        self.assertEqual(self.night.heard, [])
        self.night.goes_on(10, lambda: switch(port(), parts=[gear.part("supply", "PSU-01", "ok"), gear.part("fan", "Fan-01", "ok"), gear.part("fan", "Fan-02", "ok")], serial="ONE0001"))
        self.assertEqual(self.night.heard, [("urgent", "sw1 PSU-02 빠짐")])

    def test_another_device_in_the_same_place(self):
        """The old switch broke. The new one calls its power supplies otherwise, and nobody pulled out those of the old one."""
        old, new = [gear.part("supply", f"PSU-{number}", "ok") for number in (1, 2)], [gear.part("supply", f"Power Supply {number}", "ok") for number in (1, 2)]
        self.night.goes_on(5, lambda: switch(port(), parts=old, serial="OLD0001"))
        self.night.goes_on(60, lambda: switch(port(), parts=new, serial="NEW0001"))
        self.assertEqual(self.night.heard, [])

    def test_one_switch_less_in_a_stack(self):
        """The first one died, so the stack has the number of the second one now. The parts of the first are missing for real."""
        both = [gear.part("supply", f"{unit}/전원 장치", "ok") for unit in (1, 2)]
        self.night.goes_on(5, lambda: switch(port(), parts=both, serial="ONE0001", serials=["TWO0002"]))
        self.night.goes_on(10, lambda: switch(port(), parts=both[1:], serial="TWO0002"))
        self.assertEqual(self.night.heard, [("urgent", "sw1 1/전원 장치 빠짐")])


# ---------------------------------------------------------------------------
# All devices together, with a made-up clock
# ---------------------------------------------------------------------------


class Patience(unittest.TestCase):
    def test_the_clock_of_the_server_is_put_right(self):
        """It was a year ahead when something began. For a year nobody would hear of it."""
        memory = gear.Memory()
        self.assertFalse(memory.goes_on("load", True, NOW + 365 * DAY, 300))
        self.assertTrue(memory.goes_on("load", True, NOW, 300))
        self.assertFalse(memory.goes_on("load", False, NOW, 300))
        self.assertEqual([memory.goes_on("load", True, NOW + later, 300) for later in (0, 299, 300)], [False, False, True])


class Clock:
    def __init__(self):
        self.now = NOW

    def time(self):
        return self.now

    def monotonic(self):
        return self.now - NOW + 5000


class Box:
    """A device that answers over SNMP, as far as gear.py asks. values() has everything that it knows."""

    def __init__(self, clock):
        self.clock, self.started, self.trouble, self.slow, self.questions, self.deaf = clock, NOW - 100 * DAY, None, 0.0, [], set()
        self.until = NOW * 2  # When the time for this look is over.
        self.later = 0  # So many seconds after itself it started the clock of version 3.
        self.gate = None  # Where it stands still once, see Room.meanwhile().

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def ask(self, *oids):
        if self.gate:
            gate, self.gate = self.gate, None
            gate.wait()
            gate.wait()
        self.questions += oids
        self.clock.now += self.slow
        if self.trouble:
            raise self.trouble
        if self.clock.now > self.until:
            raise snmp.Silent("no time left")
        if self.deaf & set(oids):
            self.clock.now += 15  # A table is asked for again and again, with fewer rows each time.
            raise snmp.Silent("no answer")
        seconds = self.clock.now - self.started
        return {gear.DESCR: b"Example OS", gear.NAME: b"box", gear.UPTIME: round(seconds * 100) % ONE_ROUND, gear.SECONDS: int(seconds) - self.later, **self.values()}

    def get(self, *oids):
        said = self.ask(*oids)
        return {oid: said[oid] for oid in oids if oid in said}

    def column(self, oid, most=0):
        return {name[len(oid) + 1:]: value for name, value in self.ask(oid).items() if name.startswith(f"{oid}.")}


class Switch(Box):
    """names: its ports, in the order of their numbers. Each has a server behind it that tells its name."""

    def __init__(self, clock, *names):
        super().__init__(clock)
        self.names, self.first, self.supplies = list(names), 1, {"PSU 1": 3, "PSU 2": 3}
        self.ports = {name: {"state": 1, "wanted": 1, "since": LONG_AGO, "speed": 25_000, "peer": f"gpu0{number}"} for number, name in enumerate(names, 1)}

    def change(self, name, **values):
        self.ports[name].update(since=self.clock.now, **values)

    def restart(self, first=1):
        """first: the number that its first port gets this time. In front of it are others, that nobody uses."""
        self.started, self.first = self.clock.now, first
        for port in self.ports.values():
            port["since"] = self.clock.now + 5

    def values(self):
        found = {}
        others = {f"Unused{number}": {"state": 2, "wanted": 2, "since": self.started, "speed": 100_000, "peer": ""} for number in range(1, self.first)}
        for row, (name, port) in enumerate([*others.items(), *((name, self.ports[name]) for name in self.names)], 1):
            ticks = round((port["since"] - self.started) * 100) % ONE_ROUND if port["since"] > self.started else 0
            found |= {f"{gear.IF}3.{row}": 6, f"{gear.IFX}1.{row}": name.encode(), f"{gear.IF}8.{row}": port["state"], f"{gear.IF}7.{row}": port["wanted"], f"{gear.IF}9.{row}": ticks, f"{gear.IFX}15.{row}": port["speed"], f"{gear.IFX}6.{row}": int((self.clock.now - self.started) * 1000)}
            if port["peer"] and port["state"] == 1:
                found[f"{gear.LLDP}4.1.1.9.0.{row}.1"] = port["peer"].encode()
        for row, (name, state) in enumerate(self.supplies.items(), 100):
            found |= {f"{gear.ENTITY}5.{row}": gear.SUPPLY, f"{gear.ENTITY}7.{row}": name.encode(), f"{gear.STATES}3.{row}": state}
        return found


class Battery(Box):
    """A UPS that knows only the standard."""

    def __init__(self, clock):
        super().__init__(clock)
        self.says = {"battery": 2, "minutes": 40, "charge": 95, "source": 3, "alarms": 0}

    def values(self):
        return {f"{gear.UPS_MIB}{gear.OF_A_UPS[name]}": value for name, value in self.says.items()}


class Room(Ear):
    """The program that asks the devices, and somebody who hears of them."""

    def __init__(self, test, clock, **boxes):
        super().__init__(test)
        self.clock, self.boxes, self.addresses = clock, dict(boxes), {name: f"192.0.2.{number}" for number, name in enumerate(boxes, 1)}
        self.account, self.devices = snmp.Account(community="made-up"), gear.Devices(dict, self.session)

    def session(self, address, account, patience):
        box = next(box for name, box in self.boxes.items() if self.addresses[name] == address)
        box.until = self.clock.now + patience
        return box

    def asked(self):
        return [gear.Asked(name, self.addresses[name], self.account) for name in self.boxes]

    def look(self):
        """What the program does twice a minute."""
        threads = self.devices.look(self.asked())
        for thread in threads:
            thread.join(10)
        self.hear(self.devices.rows(), self.clock.now)
        return len(threads)

    def meanwhile(self, name, what):
        """Something happens while this device is being asked."""
        gate = self.boxes[name].gate = threading.Barrier(2, timeout=10)
        [thread] = self.devices.look(self.asked())
        gate.wait()
        what()
        gate.wait()
        thread.join(10)

    def goes_on(self, minutes, every=0.5):
        for _ in range(round(minutes / every)):
            self.look()
            self.clock.now += every * MINUTE

    def row(self, name):
        return next(row for row in self.devices.rows() if row["name"] == name)

    def level(self, name, called):
        row = self.row(name)
        return next(one["level"] for one in (*row["ports"].values(), *row["parts"]) if one["name"] == called)

    def restart(self):
        """D-aquila itself starts again. It has only what it wrote down."""
        text = json.dumps(self.devices.as_data(), ensure_ascii=False)
        self.devices = gear.Devices(dict, self.session)
        self.devices.load(json.loads(text))


class WithClock(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        patch = mock.patch.object(gear, "time", self.clock)
        patch.start()
        self.addCleanup(patch.stop)

    def room(self, *names, **boxes):
        """names: the ports of a switch that is called sw1."""
        return Room(self, self.clock, **({"sw1": Switch(self.clock, *(names or ("Eth1/1", "Eth1/2", "Eth1/3")))} if not boxes else {}), **boxes)


class Asking(WithClock):
    SILENT, REFUSED = "sw1 스위치 응답 없음", "sw1 상태를 볼 수 없음"

    def test_what_it_is_and_what_is_plugged_in(self):
        room = self.room()
        room.goes_on(1)
        row = room.row("sw1")
        self.assertEqual((row["kind"], row["reach"], row["level"], row["since"], row["address"]), (gear.SWITCH, "ok", "ok", None, "192.0.2.1"))
        self.assertEqual([(one["name"], one["state"], one["peer"]["name"], one["level"]) for one in row["ports"].values()], [("Eth1/1", "up", "gpu01", "ok"), ("Eth1/2", "up", "gpu02", "ok"), ("Eth1/3", "up", "gpu03", "ok")])
        self.assertEqual([(one["name"], one["level"]) for one in row["parts"]], [("PSU 1", "ok"), ("PSU 2", "ok")])

    def test_before_the_first_answer_nobody_knows_anything(self):
        room = self.room()
        room.boxes["sw1"].trouble = snmp.Silent("no answer")
        self.assertEqual(room.devices.rows(), [])
        with mock.patch.object(threading.Thread, "start"):
            room.devices.look(room.asked())
        self.assertEqual((room.row("sw1")["reach"], room.row("sw1")["level"]), ("new", "unknown"))
        self.assertEqual(gear.findings(room.devices.rows()), alerts.Findings())

    def test_each_is_asked_only_when_it_is_time(self):
        room = self.room(sw1=Switch(self.clock, "Eth1/1", "Eth1/2", "Eth1/3"), ups1=Battery(self.clock))
        begun = []
        for _ in range(4):
            begun.append(room.look())
            self.clock.now += 30
        self.assertEqual(begun, [2, 1, 2, 1])  # The UPS every time. When the power is gone every minute counts.

    def test_a_server_without_a_process_left_asks_it_later(self):
        """A switch whose thread was refused once counted as being asked for good. Nobody would have heard of its faults any more."""
        room = self.room()
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.assertEqual(room.look(), 0)
        self.assertEqual(room.look(), 1)
        self.assertEqual(room.row("sw1")["reach"], "ok")

    def test_a_device_that_says_nothing_any_more_and_comes_back(self):
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].change("Eth1/1", state=2)
        room.goes_on(10)
        self.assertEqual(room.heard, [("urgent", "sw1 포트 Eth1/1 연결 끊김")])
        room.boxes["sw1"].trouble = snmp.Silent("no answer")
        since = self.clock.now
        room.goes_on(5)
        self.assertEqual(len(room.heard), 1)  # A restart needs as long.
        room.goes_on(60)
        self.assertEqual(room.heard[1:], [("urgent", self.SILENT)])
        problem = next(problem for problem in room.book.open_problems() if problem["title"] == self.SILENT)
        self.assertEqual((problem["key"], problem["since"] - since < 60), ("gear.down:sw1", True))
        # Whether the cable is plugged in again, nobody can tell. So that alarm goes on, and nothing looks as if it were well.
        self.assertIn("sw1 포트 Eth1/1 연결 끊김", room.open())
        self.assertEqual((room.found.good, room.found.gone), (set(), set()))
        row = room.row("sw1")
        self.assertEqual((row["reach"], row["level"], row["kind"]), ("silent", "unknown", gear.SWITCH))
        self.assertEqual({one["level"] for one in (*row["ports"].values(), *row["parts"])}, {"unknown"})
        room.boxes["sw1"].trouble = None
        room.boxes["sw1"].change("Eth1/1", state=1)
        room.goes_on(5)
        self.assertEqual((sorted(room.heard[2:]), room.open()), ([("solved", self.SILENT), ("solved", "sw1 포트 Eth1/1 연결 끊김")], []))

    def test_one_answer_that_got_lost_is_nothing(self):
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].trouble = snmp.Silent("no answer")
        room.goes_on(1)
        self.assertEqual(room.row("sw1")["reach"], "ok")  # The last answer is still good.
        room.boxes["sw1"].trouble = None
        room.goes_on(60)
        self.assertEqual((room.heard, room.devices.silent), ([], {}))

    def test_a_ups_that_falls_silent_during_a_power_failure(self):
        room = self.room(ups1=Battery(self.clock))
        room.goes_on(5)
        room.boxes["ups1"].says.update(source=5, minutes=12, charge=60)
        room.goes_on(3)
        room.boxes["ups1"].trouble = snmp.Silent("no answer")
        room.goes_on(10)
        self.assertEqual(room.heard, [("urgent", "ups1 정전, 배터리로 동작 중"), ("urgent", "ups1 UPS 응답 없음")])
        problem = next(problem for problem in room.book.open_problems() if problem["key"] == "gear.down:ups1")
        self.assertIn("마지막으로 봤을 때 정전으로 배터리를 쓰고 있었습니다. · 그때 남은 시간은 약 12분이었습니다.", problem["detail"])
        self.assertEqual(len(room.open()), 2)

    def test_a_device_that_does_not_take_the_account_any_more(self):
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].trouble = snmp.Refused("password")
        room.goes_on(60)
        self.assertEqual(room.heard, [("later", self.REFUSED)])
        self.assertIn("계정을 다시 적으세요", room.book.open_problems()[0]["detail"])
        room.boxes["sw1"].trouble = None
        room.account = snmp.Account(community="another")  # Somebody typed the new one, so it is not waited for five minutes.
        room.goes_on(3)
        self.assertEqual((room.heard[1:], room.open()), ([("solved", self.REFUSED)], []))
        self.assertGreater(room.devices.memories["sw1"].ports["Eth1/1"]["habit"], 0.9)

    def test_one_that_refused_for_days_and_then_starts_again(self):
        """That it says nothing for some minutes has just begun, and not when its password changed."""
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].trouble = snmp.Refused("password")
        room.goes_on(2 * 24 * 60, 5)
        room.boxes["sw1"].trouble = snmp.Silent("no answer")
        off = self.clock.now
        room.goes_on(4)
        self.assertEqual(room.heard, [("later", self.REFUSED)])
        room.goes_on(10)
        self.assertEqual(room.heard[1:], [("urgent", self.SILENT)])
        self.assertGreaterEqual(next(problem for problem in room.book.open_problems() if problem["key"] == "gear.down:sw1")["since"], off)
        room.boxes["sw1"].trouble = None
        room.goes_on(5)
        self.assertEqual((room.heard[2:], room.open()), ([("solved", self.SILENT)], []))  # One word for both, because they were two degrees of one trouble.

    def test_one_that_comes_back_and_does_not_know_the_account_any_more(self):
        """Somebody put it back to how it came from the factory. That it is there again is not the whole truth, so nobody may hear only that."""
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].trouble = snmp.Silent("no answer")
        room.goes_on(60)
        room.boxes["sw1"].trouble = snmp.Refused("no such user")
        room.goes_on(60)
        self.assertEqual((room.heard, room.open()), ([("urgent", self.SILENT), ("later", self.REFUSED), ("solved", self.SILENT)], [self.REFUSED]))

    def test_one_that_refuses_and_says_nothing_by_turns(self):
        """It is there, and nobody can see how it is. People have to hear that, but not at night."""
        for minutes in (1, 5):
            with self.subTest(minutes):
                room = self.room()
                room.goes_on(5)
                for turn in range(24):
                    room.boxes["sw1"].trouble = (snmp.Refused("password"), snmp.Silent("no answer"))[turn % 2]
                    room.goes_on(minutes)
                self.assertEqual((room.heard, room.open()), ([("later", self.REFUSED)], [self.REFUSED]))

    def test_one_that_is_taken_out_of_the_list_while_there_is_an_alarm(self):
        room = self.room(sw1=Switch(self.clock, "Eth1/1", "Eth1/2", "Eth1/3"), sw2=Switch(self.clock, "Eth1/1", "Eth1/2", "Eth1/3"))
        room.goes_on(5)
        room.boxes["sw1"].change("Eth1/1", state=2)
        room.boxes["sw2"].trouble = snmp.Silent("no answer")
        room.goes_on(20)
        self.assertEqual(sorted(room.open()), ["sw1 포트 Eth1/1 연결 끊김", "sw2 스위치 응답 없음"])
        del room.boxes["sw1"], room.boxes["sw2"]
        room.goes_on(5)
        self.assertEqual((sorted(room.heard[2:]), room.open()), ([("dropped", "sw1 포트 Eth1/1 연결 끊김"), ("dropped", "sw2 스위치 응답 없음")], []))
        self.assertEqual((room.devices.rows(), room.devices.as_data()), ([], {"devices": {}}))

    def test_one_that_gets_another_name_while_there_is_an_alarm(self):
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].change("Eth1/1", state=2)
        cut = self.clock.now
        room.goes_on(20)
        room.boxes["sw1"].supplies["PSU 2"] = 1
        room.goes_on(1)
        self.assertTrue(room.book.take("link.down:sw1:port Eth1/1", "olaf", self.clock.now))
        room.devices.rename("sw1", "leaf-1")
        room.book.rename("gear:sw1", "gear:leaf-1")
        room.boxes, room.addresses = {"leaf-1": room.boxes["sw1"]}, {"leaf-1": "192.0.2.1"}
        self.assertEqual(room.row("leaf-1")["reach"], "ok")  # It need not be asked again for that.
        room.goes_on(20)
        self.assertEqual(room.heard, [("urgent", "sw1 포트 Eth1/1 연결 끊김")])  # Nobody is told once more, and whoever takes care of it still does.
        [problem] = room.book.open_problems()
        self.assertEqual((problem["title"], problem["since"], problem["server"], problem["taken"]["by"]), ("leaf-1 포트 Eth1/1 연결 끊김", cut, "gear:leaf-1", "olaf"))
        room.boxes["leaf-1"].change("Eth1/1", state=1)
        room.goes_on(10)
        self.assertEqual(room.heard[1:], [("solved", "leaf-1 포트 Eth1/1 연결 끊김")])
        room.book.rename("gear:leaf-1", "gear:3번 랙")
        self.assertEqual([(row["place"], row["server"]) for row in room.book.past], [("3번 랙:port Eth1/1", "gear:3번 랙")])
        self.assertEqual(list(room.devices.as_data()["devices"]), ["leaf-1"])

    def test_a_name_that_changes_while_the_device_is_asked(self):
        room = self.room()
        room.goes_on(5)
        room.meanwhile("sw1", lambda: room.devices.rename("sw1", "leaf-1"))
        room.boxes, room.addresses = {"leaf-1": room.boxes["sw1"]}, {"leaf-1": "192.0.2.1"}
        room.goes_on(2)
        self.assertEqual((list(room.devices.as_data()["devices"]), room.row("leaf-1")["reach"]), (["leaf-1"], "ok"))
        self.assertGreater(room.devices.memories["leaf-1"].ports["Eth1/1"]["habit"], 0.9)

    def test_one_that_is_taken_out_while_it_is_asked(self):
        """Its answer comes when nobody wants it any more."""
        room = self.room()
        room.goes_on(5)
        room.meanwhile("sw1", lambda: room.devices.look([]))
        self.assertEqual(room.devices.rows(), [])
        room.boxes.clear()
        room.look()
        self.assertEqual((room.devices.rows(), room.devices.as_data(), room.heard), ([], {"devices": {}}, []))

    def test_a_restart_that_gives_the_ports_other_numbers(self):
        """What is usual belongs to the name of a port and not to its number."""
        for first in (3, 2, 1):
            room = self.room("Eth1/1", "Eth1/2", "Eth1/3", "Eth1/4")
            room.goes_on(5)
            habits = {name: usual["habit"] for name, usual in room.devices.memories["sw1"].ports.items()}
            room.boxes["sw1"].trouble = snmp.Silent("no answer")
            room.goes_on(2)
            room.boxes["sw1"].trouble = None
            room.boxes["sw1"].restart(first)
            self.clock.now += 40
            room.goes_on(30)
            self.assertEqual((room.heard, len(room.row("sw1")["restarts"])), ([], 1), first)
            for name, habit in habits.items():
                self.assertAlmostEqual(room.devices.memories["sw1"].ports[name]["habit"], habit, 2, (first, name))
            room.boxes["sw1"].change("Eth1/1", state=2)
            room.goes_on(10)
            self.assertEqual(room.heard, [("urgent", "sw1 포트 Eth1/1 연결 끊김")], first)

    def test_a_switch_that_is_on_for_more_than_497_days(self):
        """The times of its ports have come round by then, and its own clock has not."""
        for days, later in ((400, 0), (600, 0), (1244, 0), (1244, 45)):
            with self.subTest(days=days, later=later):
                room = self.room()
                room.boxes["sw1"].started, room.boxes["sw1"].later = NOW - days * DAY, later
                room.goes_on(5)
                room.boxes["sw1"].change("Eth1/1", state=2)
                cut = self.clock.now
                room.goes_on(10)
                self.assertEqual(room.heard, [("urgent", "sw1 포트 Eth1/1 연결 끊김")])
                self.assertAlmostEqual(room.book.open_problems()[0]["since"], cut, delta=2)
                self.assertEqual(room.row("sw1")["restarts"], [])

    def test_a_question_that_a_device_never_answers_is_asked_only_now_and_then(self):
        """Each costs some seconds, and with a few of them there is no time left for the others."""
        room, deaf = self.room(), f"{gear.STATES}5"
        box = room.boxes["sw1"]
        box.deaf = {deaf}
        room.goes_on(20)
        self.assertEqual((box.questions.count(deaf), room.row("sw1")["reach"]), (1, "ok"))
        room.goes_on(20)
        self.assertEqual(box.questions.count(deaf), 2)  # It may have learned to answer.

    def test_questions_without_an_answer_do_not_use_up_the_time_of_every_look(self):
        """With seven of them nobody would ever hear anything about this switch, but that it says nothing."""
        room = self.room()
        room.boxes["sw1"].deaf = {f"{gear.IF}9", f"{gear.IF}14", f"{gear.IF}20", f"{gear.IFX}7", f"{gear.IFX}11", f"{gear.STATES}2", f"{gear.STATES}5"}
        room.goes_on(120)
        self.assertEqual((room.heard, room.open()), ([], []))
        room.goes_on(5)
        self.assertEqual(room.row("sw1")["reach"], "ok")

    def test_an_answer_that_gets_lost_while_it_is_asked_what_it_is(self):
        """That happens every half hour. What did not come this once must not be missing for the next half hour, and no alarm may end because of it."""
        for lost in (f"{gear.IF}3", f"{gear.IFX}1", f"{gear.IF}8", f"{gear.IF}7", f"{gear.IF}9", f"{gear.IFX}15", f"{gear.IFX}6", f"{gear.LLDP}4.1.1.9", f"{gear.ENTITY}5", f"{gear.ENTITY}7", f"{gear.STATES}3"):
            with self.subTest(lost):
                room = self.room()
                box, begun = room.boxes["sw1"], self.clock.now
                room.goes_on(5)
                box.change("Eth1/1", state=2)
                box.supplies["PSU 2"] = 2
                room.goes_on(25)
                told, alarms, before = list(room.heard), room.open(), room.row("sw1")
                self.assertEqual((sorted(told), self.clock.now - begun), ([("urgent", "sw1 PSU 2 고장"), ("urgent", "sw1 포트 Eth1/1 연결 끊김")], gear.LEARN_AGAIN))
                box.deaf = {lost}
                room.look()
                box.deaf = set()
                self.clock.now += 30
                room.goes_on(10)
                after = room.row("sw1")
                self.assertEqual((room.heard, room.open()), (told, alarms))
                self.assertEqual([(after["kind"], list(after["ports"].values()), after["parts"])], [(before["kind"], list(before["ports"].values()), before["parts"])])

    def test_a_question_that_a_device_does_not_answer_any_more(self):
        """After an update of the device, for example. Then it has to do without the answer, and nobody hears that it says nothing."""
        for deaf in (f"{gear.STATES}3", f"{gear.LLDP}4.1.1.9"):  # One is asked at every look, and one only every half hour.
            with self.subTest(deaf):
                room = self.room()
                room.goes_on(5)
                room.boxes["sw1"].deaf = {deaf}
                room.goes_on(26)  # In that time it was asked anew what it is, and once more half a minute later.
                asked = room.boxes["sw1"].questions.count(deaf)
                room.goes_on(20)
                self.assertEqual((room.boxes["sw1"].questions.count(deaf) - asked, room.row("sw1")["reach"], room.heard), (0, "ok", []))

    def test_a_device_that_only_says_that_it_is_there(self):
        """Its card answers and tells nothing else any more. When it is asked anew what it is, that must not count as well again."""
        socket = {f"{gear.IF}3.1": 6, f"{gear.IFX}1.1": b"eth0", f"{gear.IF}8.1": 1}  # The one of the card itself.
        for name, box, left, silent in (("ups1", Battery(self.clock), {}, "ups1 UPS 응답 없음"), ("ups2", Battery(self.clock), socket, "ups2 UPS 응답 없음"), ("sw1", Switch(self.clock, "Eth1/1", "Eth1/2", "Eth1/3"), {}, self.SILENT)):
            with self.subTest(name):
                room = self.room(**{name: box})
                room.goes_on(5)
                box.values = lambda left=left: left
                room.goes_on(120)
                self.assertEqual((room.heard, room.open(), room.row(name)["reach"]), ([("urgent", silent)], [silent], "silent"))
                del box.values
                room.goes_on(5)
                self.assertEqual((room.heard[1:], room.open()), ([("solved", silent)], []))

    def test_a_small_switch_that_has_a_module_less(self):
        """With two ports it is no switch any more by the count of its ports. But it answers, and that is no trouble."""
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].names.remove("Eth1/3")
        room.boxes["sw1"].supplies.clear()
        room.goes_on(120)
        self.assertEqual((room.heard, room.row("sw1")["reach"], [one["name"] for one in room.row("sw1")["ports"].values()]), ([], "ok", ["Eth1/1", "Eth1/2"]))

    def test_the_traffic_of_a_slow_device_is_the_same_at_every_look(self):
        """Every half hour it is asked for much more, and that takes its time. The graph must not show it."""
        room, found = self.room(), []
        room.boxes["sw1"].slow = 1.0
        for _ in range(80):
            found += [room.row("sw1")["ports"]["1"].get("in")] if room.look() else []
            self.clock.now += 30
        self.assertEqual([value for value in found[1:] if not 900 < value < 1100], [])

    def test_the_times_of_a_slow_device_are_the_same_at_every_look(self):
        """Its clock goes on while it is asked what it is. Else all of its ports would have changed half a minute later, once every half hour."""
        room, since, started = self.room(), [], []
        room.boxes["sw1"].slow = 2.0
        for _ in range(200):
            room.look()
            self.clock.now += 30
            since.append(room.row("sw1")["ports"]["1"]["since"] - LONG_AGO)
            started.append(room.row("sw1")["started"] - room.boxes["sw1"].started)
        self.assertLess(max(max(since) - min(since), max(started) - min(started)), 3, (since, started))

    def test_a_slow_device_gets_a_rest(self):
        room = self.room()
        room.boxes["sw1"].slow = 2.0
        begun = self.clock.now
        room.look()
        needed = self.clock.now - begun
        self.assertGreater(needed, 40)
        self.clock.now = begun + 2 * needed - 1
        self.assertEqual(room.look(), 0)
        self.clock.now += 2
        self.assertEqual(room.look(), 1)

    def test_a_slow_device_is_there_until_its_next_answer(self):
        """It needs a minute for its answers and then gets a rest that is as long. In that time nobody may read that it says nothing."""
        for slow in (0.0, 3.0, 4.0, 5.0):
            with self.subTest(slow):
                room, reach = self.room(), set()
                box = room.boxes["sw1"]
                room.goes_on(5)
                box.slow = slow
                room.goes_on(20)
                begun = self.clock.now
                while not room.look():
                    self.clock.now += 5
                needed, rest = self.clock.now - begun, 0
                self.assertEqual(room.row("sw1")["reach"], "ok")

                def meanwhile():
                    for _ in range(round(needed / 5)):
                        self.clock.now += 5
                        reach.add(room.row("sw1")["reach"])
                    self.clock.now -= needed // 5 * 5

                while room.devices._known["sw1"].due > self.clock.monotonic():
                    self.clock.now += 5
                    reach.add(room.row("sw1")["reach"])
                room.meanwhile("sw1", meanwhile)
                self.assertEqual((reach, room.heard), ({"ok"}, []))
                box.trouble = snmp.Silent("no answer")
                room.goes_on(15)
                self.assertEqual((room.row("sw1")["reach"], room.heard), ("silent", [("urgent", self.SILENT)]))

    def test_a_very_slow_device_that_starts_again(self):
        """What it is and how it is do not fit into the time of one look any more, but into two."""
        for slow in (2.0, 2.5, 3.0, 3.5, 4.0):
            with self.subTest(slow):
                room = self.room()
                room.boxes["sw1"].slow = slow
                room.goes_on(10)
                self.assertEqual(room.row("sw1")["reach"], "ok")
                room.boxes["sw1"].restart(first=2)
                room.goes_on(60)
                self.assertEqual((room.heard, room.row("sw1")["reach"], room.level("sw1", "Eth1/1")), ([], "ok", "ok"))

    def test_a_strange_answer_stops_nobody_and_tells_no_secret(self):
        room = self.room(sw1=Switch(self.clock, "Eth1/1", "Eth1/2", "Eth1/3"), ups1=Battery(self.clock))
        room.boxes["sw1"].trouble = ValueError("made-up")  # The text of an error may hold the community.
        with self.assertLogs("uvicorn.error", "ERROR") as logs:
            room.goes_on(10)
        self.assertEqual((len(logs.output), "made-up" in str(logs.output)), (1, False))
        self.assertEqual((room.row("ups1")["reach"], room.heard), ("ok", [("urgent", "sw1 네트워크 장비 응답 없음")]))

    def test_a_port_that_is_in_the_list_only_with_its_optic(self):
        """Somebody pulls it out, and the switch counts one port less. What it is, it is asked only every half hour, so it has to be seen in the list."""
        room = self.room("Eth1/1", "Eth1/2", "Eth1/3", "Eth1/4")
        box = room.boxes["sw1"]
        room.goes_on(5)
        box.names.remove("Eth1/4")
        room.goes_on(15)
        self.assertEqual(room.heard, [("urgent", "sw1 포트 Eth1/4 연결 끊김")])
        self.assertIn("연결된 장비: gpu04", room.book.open_problems()[0]["detail"])
        box.names.append("Eth1/4")
        room.goes_on(6)
        self.assertEqual((room.heard[1:], room.level("sw1", "Eth1/4")), ([("solved", "sw1 포트 Eth1/4 연결 끊김")], "ok"))

    def test_a_new_port_is_there_at_once(self):
        room = self.room()
        box = room.boxes["sw1"]
        room.goes_on(5)
        box.names.append("Eth1/4")
        box.ports["Eth1/4"] = {**box.ports["Eth1/3"], "peer": "gpu04"}
        room.goes_on(3)
        self.assertEqual([(one["name"], one.get("peer")) for one in room.row("sw1")["ports"].values()][3:], [("Eth1/4", {"name": "gpu04"})])

    def test_a_list_that_changes_all_the_time_costs_little(self):
        """The interfaces of containers and virtual machines come and go in the same list. Nobody plugs anything in there."""
        for name, most in ((b"veth7", 20), (b"unheard-of", 32)):  # What nobody knows may be a new port.
            with self.subTest(name):
                room = self.room()
                room.goes_on(3)
                box, turn = room.boxes["sw1"], [0]
                values, before = box.values, len(box.questions)
                box.values = lambda: {**values(), **{f"{gear.IF}{column}.{900 + turn[0]}": value for column, value in ((2, name), (3, 6), (8, 1))}}
                for turn[0] in range(1, 21):
                    room.goes_on(1)
                self.assertLess((len(box.questions) - before) / 20, most)

    def test_the_first_answer_of_a_new_one_is_kept(self):
        room = self.room()
        with mock.patch.object(snmp, "Session", room.session):
            learned, first = gear.first_look("192.0.2.1", room.account, {"aabbccddeeff": "gpu01"})
        room.devices.take(room.asked()[0], learned, first)
        self.assertEqual((room.row("sw1")["reach"], room.row("sw1")["level"], room.look()), ("ok", "ok", 0))
        self.assertGreater(room.devices.memories["sw1"].ports["Eth1/1"]["habit"], 0.9)

    def test_nothing_new_need_not_be_written_down_each_time(self):
        room = self.room()
        room.boxes["sw1"].slow = 0.013  # No answer needs exactly as long as the one before.
        room.goes_on(5)
        room.devices.as_data()
        self.assertEqual(room.devices.changed, 0.0)
        room.goes_on(10)
        self.assertEqual(room.devices.changed, 0.0)
        room.boxes["sw1"].change("Eth1/1", state=2)
        room.goes_on(1.5)
        self.assertGreater(room.devices.changed, 0.0)

    def test_errors_that_go_on_are_written_down_only_now_and_then(self):
        """A bad cable may be like that for weeks, and the file has all devices in it."""
        room, written = self.room(), 0
        box = room.boxes["sw1"]
        others = box.values
        box.values = lambda: others() | {f"{gear.IF}14.1": round((self.clock.now - NOW) / MINUTE * 50)}
        room.goes_on(10)
        self.assertEqual(room.level("sw1", "Eth1/1"), "warn")
        for _ in range(60):
            room.devices.as_data()
            room.goes_on(1)
            written += room.devices.changed > 0
        self.assertTrue(5 <= written <= 15, written)

    def test_since_when_a_ups_tests_itself_is_written_down(self):
        """If the power is gone and the UPS calls that a test, a restart of D-aquila must not wait for ten minutes once more."""
        room = self.room(ups1=Battery(self.clock))
        room.goes_on(5)
        room.devices.as_data()
        room.boxes["ups1"].says.update(source=5, test=5)
        room.goes_on(1)
        self.assertGreater(room.devices.changed, 0.0)

    def test_a_ups_of_the_standard_that_tests_itself(self):
        """The standard has a number of its own for a test that goes on. Not every UPS sets the alarm for it as well."""
        room = self.room(ups1=Battery(self.clock))
        room.goes_on(5)
        room.boxes["ups1"].says.update(source=5, test=5)
        room.goes_on(9)
        self.assertEqual((room.row("ups1")["source"], room.heard), ("test", []))
        room.boxes["ups1"].says.update(source=3, test=1)
        room.goes_on(5)
        self.assertEqual((room.row("ups1")["source"], room.level("ups1", "자가 진단"), room.heard), ("mains", "ok", []))


class Pace(WithClock):
    def test_a_switch_that_was_busy_for_a_moment_is_soon_asked_as_quickly_as_before(self):
        """A smaller question helped then. But with one row at a time a large switch needs longer than a look may take, and that is an alarm for nothing."""
        class Large(snmp.Session):
            busy = 0  # So many questions stay without an answer.

            def ask(self, kind, oids, rows=0, tries=0):
                self.packets += 1
                if Large.busy:
                    Large.busy -= 1
                    raise snmp.Silent("no answer in time")
                [name] = oids
                last = 0 if name == f"{gear.IF}8" else int(name.rsplit(".", 1)[1])
                return snmp.Answer(snmp.ANSWER, 1, 0, 0, [(f"{gear.IF}8.{row}", 1) for row in range(last + 1, min(last + (rows or 1), 500) + 1)] or [(f"{gear.IF}9.1", 1)])

        def questions():
            with Large("127.0.0.1", snmp.Account(community="made-up")) as session:
                self.assertEqual(len(session.column(f"{gear.IF}8")), 500)
                return session.packets

        with mock.patch.object(snmp, "time", self.clock), mock.patch.dict(snmp.SMALLER, clear=True):
            usual = questions()
            for _ in range(3):
                Large.busy = 1
                questions()
            self.clock.now += DAY
            self.assertEqual(questions(), usual)


class Meant(WithClock):
    """Somebody pulled something out on purpose, and says so."""

    def test_a_cable(self):
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].change("Eth1/1", state=2)
        room.goes_on(10)
        self.assertTrue(room.devices.accept("sw1", "port", "Eth1/1"))
        self.assertEqual((room.level("sw1", "Eth1/1"), room.row("sw1")["level"]), ("free", "ok"))  # The page shows it at once.
        room.goes_on(60)
        self.assertEqual((room.heard, room.open()), ([("urgent", "sw1 포트 Eth1/1 연결 끊김"), ("dropped", "sw1 포트 Eth1/1 연결 끊김")], []))
        self.assertFalse(room.devices.accept("sw1", "port", "Eth1/1"))
        room.boxes["sw1"].change("Eth1/1", state=1)
        room.goes_on(26 * 60, 5)
        room.boxes["sw1"].change("Eth1/1", state=2)
        room.goes_on(10)
        self.assertEqual(room.heard[2:], [("urgent", "sw1 포트 Eth1/1 연결 끊김")])  # Another cable, a day later.

    def test_a_speed(self):
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].change("Eth1/1", speed=10_000)
        room.goes_on(10)
        self.assertEqual(room.heard, [("later", "sw1 포트 Eth1/1 속도가 느려짐")])
        self.assertTrue(room.devices.accept("sw1", "port", "Eth1/1"))
        room.goes_on(60)
        self.assertEqual((room.level("sw1", "Eth1/1"), room.open(), len(room.heard)), ("ok", [], 2))

    def test_a_power_supply(self):
        room = self.room()
        room.goes_on(5)
        del room.boxes["sw1"].supplies["PSU 2"]
        room.goes_on(10)
        self.assertEqual(room.heard, [("urgent", "sw1 PSU 2 빠짐")])
        self.assertTrue(room.devices.accept("sw1", "supply", "PSU 2"))
        self.assertEqual([one["name"] for one in room.row("sw1")["parts"]], ["PSU 1"])
        room.goes_on(60)
        self.assertEqual((room.heard[1:], room.open()), ([("dropped", "sw1 PSU 2 빠짐")], []))

    def test_what_nobody_can_mean(self):
        room = self.room(sw1=Switch(self.clock, "Eth1/1", "Eth1/2", "Eth1/3"), ups1=Battery(self.clock))
        room.goes_on(5)
        room.boxes["ups1"].says.update(source=5)
        room.goes_on(5)
        for name, kind, called in (("ups1", "output", "전원 공급"), ("sw1", "port", "Eth1/1"), ("sw1", "port", "Eth1/9"), ("sw1", "supply", "PSU 1"), ("sw9", "port", "Eth1/1")):
            self.assertFalse(room.devices.accept(name, kind, called), (name, called))
        room.goes_on(5)
        self.assertEqual(room.open(), ["ups1 정전, 배터리로 동작 중"])


# ---------------------------------------------------------------------------
# D-aquila itself starts again
# ---------------------------------------------------------------------------


def stories():
    """What can happen to a device, minute by minute: a report for each minute after NOW."""
    def supplies(minute):
        return switch(port(), parts=[gear.part("supply", "1", "ok"), gear.part("supply", "2", "ok" if minute < 6 else "empty")])

    def moves(minute):
        return switch(port(state="down" if 5 < minute < 25 and minute % 2 else "up", since=LONG_AGO if minute < 5 else None))

    return {
        "a cable": lambda minute: switch(port(state="up" if minute < 5 or minute > 30 else "down", since=LONG_AGO if minute < 5 else NOW + (5 if minute <= 30 else 31) * MINUTE, peer="gpu01" if minute < 5 else "")),
        "a speed": lambda minute: switch(port(speed=(25 if minute < 5 else 10) * GB)),
        "a port that comes and goes": moves,
        "a power supply": supplies,
        "a load": lambda minute: ups(load=(70, 81, 79, 82, 78, 83, 84, 81, 101, 99, 98, 97, 90, 76, 74)[minute % 15]),
        "a phase": lambda minute: pdu(("L1", (12.0, 13.0, 12.5, 13.0, 13.0, 13.0, 13.0, 13.0, 16.1, 15.8, 15.0)[minute % 11])),
        "a test": lambda minute: ups(source="battery" if 5 < minute < 30 else "mains", testing=True),
        "some heat": lambda minute: ups(heat=(39, 41, 39, 38, 50, 48, 46, 37)[minute % 8]),
    }


class AfterARestart(WithClock):
    def told(self, story, restart=None):
        """What is wrong at every minute. restart: the minute at which D-aquila starts again, with nothing but its file."""
        memory, found = gear.Memory(), []
        for minute in range(45):
            if minute == restart:
                memory = gear.Memory(json.loads(json.dumps(memory.as_data())))
            now = NOW + minute * MINUTE
            row = gear.judge({**story(minute), "looked": now}, memory, now)
            found.append([(one["name"], one["level"], one["what"]) for one in (*row["ports"].values(), *row["parts"])])
        return found

    def test_it_judges_like_before(self):
        for name, story in stories().items():
            with self.subTest(name):
                usual = self.told(story)
                self.assertTrue(any(level in gear.TROUBLES for look in usual for _, level, _ in look))
                for minute in range(1, 45):
                    self.assertEqual(self.told(story, minute), usual, minute)

    def test_errors_that_were_counted_before_still_count(self):
        """The minute of the restart itself is missing. But nobody may hear that it is over."""
        def story(minute):
            return switch(port(), counters={"1": (1, 0, 0, 40 * min(max(minute - 4, 0), 14), 0, 100_000 * minute, 0)})

        for minute in range(10, 28):
            self.assertEqual([look[0][1] for look in self.told(story, minute)][8:29], ["warn"] * 21, minute)

    def test_a_cable_that_is_pulled_while_nobody_looks(self):
        room = self.room()
        room.goes_on(5)
        room.restart()
        self.clock.now += 20 * MINUTE
        room.boxes["sw1"].change("Eth1/1", state=2)
        self.clock.now += 10 * MINUTE
        room.goes_on(2)
        self.assertEqual(room.heard, [("urgent", "sw1 포트 Eth1/1 연결 끊김")])

    def test_a_device_that_is_silent_since_before(self):
        room = self.room(sw1=Switch(self.clock, "Eth1/1", "Eth1/2", "Eth1/3"), sw2=Switch(self.clock, "Eth1/1", "Eth1/2", "Eth1/3"))
        room.goes_on(5)
        for box in room.boxes.values():
            box.trouble = snmp.Silent("no answer")
        room.goes_on(20)
        since, heard = room.row("sw1")["since"], list(room.heard)
        self.assertEqual(sorted(heard), [("urgent", "sw1 스위치 응답 없음"), ("urgent", "sw2 스위치 응답 없음")])
        room.restart()
        room.boxes["sw2"].trouble = None
        room.goes_on(20)
        self.assertEqual((room.row("sw1")["since"], room.row("sw1")["kind"]), (since, gear.SWITCH))  # What it is, is known although it said nothing since.
        self.assertEqual(room.heard, [*heard, ("solved", "sw2 스위치 응답 없음")])

    def test_switches_that_start_later_than_this_server(self):
        """After a weekend without power everything is switched on at once. The two days before it do not count."""
        room = self.room()
        room.goes_on(5)
        room.boxes["sw1"].trouble = snmp.Silent("no answer")
        room.goes_on(2)
        room.book.save()
        self.clock.now += 2 * DAY
        room.book = alerts.ProblemBook(room.book.path)
        room.restart()
        room.goes_on(4)
        self.assertEqual((room.heard, room.row("sw1")["reach"]), ([], "silent"))
        room.boxes["sw1"].trouble = None
        room.goes_on(10)
        self.assertEqual((room.heard, room.row("sw1")["reach"]), ([], "ok"))
        room.boxes["sw1"].trouble = snmp.Silent("no answer")
        room.goes_on(10)
        self.assertEqual(room.heard, [("urgent", "sw1 스위치 응답 없음")])

    def test_a_file_that_somebody_damaged(self):
        for data in (
            None, [], "x", {}, {"devices": []}, {"devices": {"sw1": None}}, {"devices": {"sw1": []}}, {"devices": {"sw1": {"ports": [], "parts": None, "high": None, "began": [], "about": None, "restarts": None}}},
            {"devices": {"sw1": {"ports": {"Eth1/1": None, "Eth1/2": {}, "Eth1/3": {"habit": None}}, "began": {"load": "x"}, "restarts": ["x"], "uptime": "x", "silent": "x"}}},
        ):
            room = self.room()
            room.devices.load(data)
            room.goes_on(3)
            self.assertEqual((room.row("sw1")["reach"], room.row("sw1")["level"], room.heard), ("ok", "ok", []), data)


class FromTheSettings(WithClock):
    def test_the_devices_are_asked_in_the_moment_in_which_one_gets_another_name(self):
        """The list has the new name already. What is usual for the old one must not be forgotten then, nor that its cable is missing."""
        from backend import d_aquila

        room, watcher = self.room(), threading.Thread(target=lambda: d_aquila.ask_gear())
        room.goes_on(5)
        room.boxes["sw1"].change("Eth1/1", state=2)
        room.goes_on(10)
        settings = {"gear": [{"name": "sw1", "address": "192.0.2.1", "version": room.account.version, "community": "made-up"}]}

        def save():
            watcher.start()
            watcher.join(0.3)

        nothing = {name: lambda *_, **_more: None for name in ("session_user", "require_permission", "rename_servers", "audit", "forget_shared_racks")}
        with mock.patch.multiple(
            d_aquila, WATCHER=SimpleNamespace(problems=room.book, pauses=mock.Mock()), GEAR=room.devices, GEAR_SAVED={"read": True, "at": 0.0}, RUNTIME_CONFIG=settings, save_runtime_config=save, keep_on_disk=lambda *_: True, rack_layout=lambda: ({}, [], [], {}), **nothing,
        ):
            answer = d_aquila.add_gear(d_aquila.GearRequest(was="sw1", name="leaf-1", address="192.0.2.1"), username="")
            watcher.join(10)
        self.assertEqual(([row["name"] for row in answer["gear"]], list(room.devices.memories)), (["leaf-1"], ["leaf-1"]))
        room.boxes, room.addresses = {"leaf-1": room.boxes["sw1"]}, {"leaf-1": "192.0.2.1"}
        room.goes_on(20)
        self.assertEqual(room.open(), ["leaf-1 포트 Eth1/1 연결 끊김"])


    def test_a_device_that_nobody_can_understand(self):
        """One strange device must not end the search for all the others. What it said may hold a secret, so the log has only its address."""
        from backend import d_aquila

        with mock.patch.object(gear, "first_look", side_effect=ValueError("made-up")), self.assertLogs("uvicorn.error") as said, self.assertRaises(snmp.Broken) as raised:
            d_aquila.meet_gear("192.0.2.1", d_aquila.GearAccount(community="made-up"), snmp.Account(community="made-up"))
        self.assertIn("192.0.2.1", said.output[0])
        self.assertNotIn("made-up", said.output[0])
        self.assertIn("읽지 못했습니다", d_aquila.why_not_gear(raised.exception))
        with mock.patch.object(gear, "first_look", side_effect=snmp.Refused("user")), self.assertRaises(snmp.Refused):
            d_aquila.meet_gear("192.0.2.1", d_aquila.GearAccount(), snmp.Account())


class HeardAlready(unittest.TestCase):
    """d_aquila.look_at_gear() knows of which servers people hear anyway."""

    def test_a_server_that_sleeps_or_is_in_maintenance_has_no_pulled_cable(self):
        """Slurm switches servers off to save power. That is no node.down, and at night every one of their ports would be an alarm."""
        from backend import d_aquila

        row = {"name": "sw1", "reach": "ok", **gear.judge(switch(port()), gear.Memory(), NOW)}
        row["ports"]["1"].update(state="down", level="bad", what="연결 끊김", meant=gear.MEANT["연결 끊김"], peer={"name": "gpu01"}, cut=NOW)
        for quiet, measured, down, told in ((set(), set(), "", 1), ({"gpu01"}, set(), "", 0), (set(), {"gpu01"}, "", 0), (set(), set(), "gpu01", 0), ({"gpu02"}, {"gpu03"}, "gpu04", 1)):
            book = SimpleNamespace(items={"node.down:x": {"kind": "node.down", "server": down}} if down else {})
            with mock.patch.multiple(
                d_aquila, ask_gear=lambda: None, gear_view=lambda: [row], WATCHER=SimpleNamespace(problems=book), LOOKED={**d_aquila.LOOKED, "quiet": quiet}, DEVICES={**d_aquila.DEVICES, "measured": measured},
            ):
                self.assertEqual(len(d_aquila.look_at_gear().bad), told, (quiet, measured, down))


# ---------------------------------------------------------------------------
# Words and numbers for the pages
# ---------------------------------------------------------------------------


class Words(unittest.TestCase):
    def test_titles_that_read_like_a_sentence(self):
        for device, kind, name, level, what, title in (
            (gear.SWITCH, "fan", "팬 2", "bad", "", "팬 2 고장"), (gear.SWITCH, "fan", "팬 2", "bad", "멈춤", "팬 2 멈춤"), (gear.SWITCH, "supply", "PSU 1", "warn", "", "PSU 1 이상 징후"), (gear.PDU, "breaker", "B3", "bad", "차단기가 내려감", "B3 차단기가 내려감"),
            (gear.PDU, "breaker", "차단기 3", "bad", "차단기가 내려감", "차단기 3 내려감"), (gear.SWITCH, "temperature", "온도", "bad", "온도가 높음", "온도가 높음"), (gear.SWITCH, "temperature", "온도 2", "bad", "온도가 높음", "온도 2 높음"),
            (gear.SWITCH, "temperature", "CPU", "warn", "온도가 높음", "CPU 온도가 높음"), (gear.UPS, "output", "전원 공급", "bad", gear.ON_ITS_BATTERY, gear.ON_ITS_BATTERY), (gear.UPS, "load", "부하", "bad", "과부하", "과부하"),
            (gear.UPS, "fan", "팬 1", "bad", "", "팬 1 고장"), (gear.UPS, "fan", "팬", "bad", "팬 고장", "팬 고장"), (gear.PDU, "load", "L2", "bad", "과부하", "L2 과부하"), (gear.ATS, "other", "전환 스위치", "bad", "전환 장치 고장", "전환 장치 고장"),
        ):
            self.assertEqual(gear.in_a_title(device, gear.part(kind, name, level, what)), title)

    def test_the_last_words_of_a_ups(self):
        self.assertIn("그때 남은 시간은 약 12분이었습니다.", gear.last_words({"last": ("battery", 12.4)}))
        self.assertIn("바로 확인하세요", gear.last_words({"last": ("battery", None)}))
        for row in ({}, {"last": (None, None)}, {"last": ("mains", 40)}):
            self.assertIn("전원과 네트워크 연결을 확인하세요", gear.last_words(row))

    def test_the_alarms_use_the_name_that_somebody_gave_the_device(self):
        row = {"name": "sw1", "label": "3번 랙 위쪽", "kind": gear.SWITCH, "maker": "Example", "model": "X-1", "since": NOW, "parts": [], "ports": {}}
        [silent] = gear.findings([{**row, "reach": "silent"}]).bad
        self.assertEqual((silent.key, silent.title, silent.server), ("gear.down:sw1", "3번 랙 위쪽 스위치 응답 없음", "gear:sw1"))
        self.assertIn("스위치 · Example X-1", silent.detail)
        [refused] = gear.findings([{**row, "reach": "refused"}]).bad
        self.assertEqual((refused.key, alerts.is_urgent(refused.key)), ("gear.down:sw1 weak", False))

    def test_what_is_over_and_what_nobody_can_tell(self):
        """bad, good and gone of one look. What is in none of them goes on as it is."""
        row = {"name": "sw1", "kind": gear.SWITCH, "since": None, "reach": "ok", "looked": NOW, "ports": {}, "parts": [gear.part("fan", "1", "ok"), gear.part("fan", "2", "unknown"), gear.part("fan", "3", "warn")]}
        known = {f"gear.failed:sw1:fan:{number}{end}": "gear:sw1" for number in (1, 2, 3, 4) for end in ("", " weak")} | {"gear.down:sw9": "gear:sw9", "node.down:gpu01": "gpu01", "link.down:gpu01:eno1": "gpu01"}
        found = gear.findings([row], open_now=known)
        self.assertEqual([problem.key for problem in found.bad], ["gear.failed:sw1:fan:3 weak"])
        self.assertEqual(found.good & known.keys(), {"gear.failed:sw1:fan:1", "gear.failed:sw1:fan:1 weak", "gear.failed:sw1:fan:3"})
        self.assertEqual(found.gone & known.keys(), {"gear.failed:sw1:fan:4", "gear.failed:sw1:fan:4 weak", "gear.down:sw9"})  # A server is not looked after from here.

    def test_two_devices_whose_names_begin_alike(self):
        rows = [{"name": name, "kind": gear.SWITCH, "since": None, "reach": reach, "looked": NOW, "ports": {}, "parts": []} for name, reach in (("sw1", "ok"), ("sw1:a", "silent"))]
        found = gear.findings(rows, open_now={"gear.failed:sw1:a:fan:1": "gear:sw1:a", "gear.failed:sw1:fan:1": "gear:sw1"})
        self.assertEqual(found.gone, {"gear.failed:sw1:fan:1"})


class Pages(unittest.TestCase):
    def setUp(self):
        night = Night(self, "ups1")
        night.look(ups(load=40, watts=1200, seconds=3, says="Example OS", volts_out=[230], outlets={"on": 1, "off": 1}))
        self.ups = night.row
        night = Night(self)
        parts = [gear.part("fan", "팬 1", "ok"), gear.part("supply", "2", "empty")]
        night.look(switch(port(peer="gpu01"), port("Eth1/2"), port("mgmt0", management=True), parts=parts, counters={str(row): (1, 0, 0, 0, 0, 0, 0) for row in (1, 2, 3)}))
        night.now += MINUTE
        night.look(switch(port(peer="gpu01"), port("Eth1/2", "empty", since=None), port("mgmt0", management=True), parts=parts, counters={"1": (1, 6000, 600, 0, 0, 0, 0), "2": (1, 0, 0, 0, 0, 0, 0), "3": (1, 6000, 6000, 0, 0, 0, 0)}))
        self.switch = night.row

    def test_the_list_has_only_what_somebody_has_to_look_at(self):
        short = json.loads(json.dumps(gear.in_short(self.switch)))
        self.assertEqual(short["ports"][0], {"name": "Eth1/1", "type": "ethernet", "state": "up", "level": "ok", "speed": 25 * GB, "peer": "gpu01"})
        self.assertEqual(([one["name"] for one in short["troubles"]], short["parts"], short["level"]), (["Eth1/2"], 1, "warn"))
        self.assertEqual(gear.INSIDE & short.keys(), set())

    def test_what_never_worked_goes_with_both(self):
        """The list has no parts, but may not say that all is fine either."""
        row = {**self.switch, "parts": [gear.part("fan", "팬 1", "ok"), gear.part("supply", "PSU 2", "note"), gear.part("other", "본체", "note")]}
        for made in (gear.in_short(row), gear.for_the_page(row)):
            self.assertEqual(made["noted"], [{"kind": "supply", "name": "PSU 2"}])

    def test_one_device_has_everything(self):
        whole = json.loads(json.dumps(gear.for_the_page(self.ups)))
        self.assertEqual((whole["says"], whole["looked"], whole["load"], whole["ports"], whole["troubles"]), ("Example OS", NOW, 40, [], []))
        self.assertEqual({"uptime", "counters", "seconds", "last"} & whole.keys(), set())
        self.assertEqual([one["name"] for one in gear.for_the_page(self.switch)["troubles"]], ["Eth1/2"])

    def test_how_it_was_is_not_how_it_is(self):
        old = gear.unknown_now(self.ups)
        self.assertEqual((old["level"], old["last"], old["model"], gear.NOW_ONLY & old.keys()), ("unknown", ("mains", 40), "X-1", set()))
        self.assertEqual({(one["level"], one["value"]) for one in old["parts"]}, {("unknown", None)})
        old = gear.unknown_now(self.switch)["ports"]["1"]
        self.assertEqual((old["name"], old["peer"], old["state"], old["level"], old["in"], old["out"]), ("Eth1/1", {"name": "gpu01"}, "unknown", "unknown", None, None))
        self.assertEqual((self.switch["ports"]["1"]["state"], self.switch["ports"]["1"]["in"]), ("up", 100))  # The answer itself stays as it was.

    def test_numbers_for_the_graphs(self):
        units = {"name": "pdu1", "reach": "ok", "ports": {}, "loads": [{"kind": "phase", "amps": 5.0}, {"kind": "phase", "amps": 4.0}, {"kind": "bank", "amps": 9.0}]}
        self.assertEqual(gear.for_the_graphs([self.ups]), {"gear:ups1:watts": 1200.0, "gear:ups1:load": 40.0, "gear:ups1:charge": 100.0})
        self.assertEqual(gear.for_the_graphs([self.switch]), {"gear:sw1:in": 100.0, "gear:sw1:out": 10.0})  # Without the port for the management.
        self.assertEqual(gear.for_the_graphs([units]), {"gear:pdu1:amps": 9.0})  # The banks have the same current once more.
        self.assertEqual(gear.for_the_graphs([{**units, "watts": 0.0}]), {"gear:pdu1:watts": 0.0})
        self.assertEqual(gear.for_the_graphs([{**self.ups, "reach": "silent"}, {**units, "reach": "new"}]), {})

    def test_how_many_somebody_has_to_look_at(self):
        def rows(*several):
            return [{"reach": reach, "level": level} for reach, level in several]

        def told(*several):
            return {key: value for key, value in gear.counted(rows(*several)).items() if key != "devices"}

        self.assertEqual(told(), {"count": 0, "bad": 0, "warn": 0, "noted": 0, "unknown": False})
        self.assertEqual(told(("ok", "ok"), ("ok", "bad"), ("silent", "unknown"), ("refused", "unknown"), ("ok", "warn"), ("new", "unknown")), {"count": 6, "bad": 2, "warn": 2, "noted": 0, "unknown": False})
        self.assertEqual(told(("new", "unknown"), ("ok", "unknown")), {"count": 2, "bad": 0, "warn": 0, "noted": 0, "unknown": True})
        body, supply = ({"kind": kind, "name": name, "level": "note"} for kind, name in (("other", "본체"), ("supply", "PSU 2")))
        some = [{"reach": reach, "level": "note", "parts": parts} for reach, parts in (("ok", [supply, supply]), ("ok", [body]), ("silent", [supply]))]
        self.assertEqual([gear.counted(some)[key] for key in ("bad", "warn", "noted")], [1, 0, 1])

    def test_what_the_search_can_find(self):
        rows = [{"reach": "ok", "level": "ok", "name": "sw1", "kind": gear.SWITCH, "address": "192.0.2.1", "serial": "AB12", "serials": [], "maker": "", "uptime": 5}]
        self.assertEqual(gear.counted(rows)["devices"], [{"name": "sw1", "kind": gear.SWITCH, "address": "192.0.2.1", "serial": "AB12"}])


class Addresses(unittest.TestCase):
    def test_all_ways_to_write_them(self):
        for text, count, first, last in (
            ("192.0.2.0/24", 254, "192.0.2.1", "192.0.2.254"), ("192.0.2.7/24", 254, "192.0.2.1", "192.0.2.254"), ("192.0.2.10-192.0.2.40", 31, "192.0.2.10", "192.0.2.40"), ("192.0.2.10-40", 31, "192.0.2.10", "192.0.2.40"),
            (" 192.0.2.10 ~ 40 ", 31, "192.0.2.10", "192.0.2.40"), ("192.0.2.10 – 192.0.2.12", 3, "192.0.2.10", "192.0.2.12"), ("192.0.2.5", 1, "192.0.2.5", "192.0.2.5"), ("192.0.2.5/32", 1, "192.0.2.5", "192.0.2.5"),
            ("192.0.2.5, 198.51.100.0/30;192.0.2.5\n192.0.2.6", 4, "192.0.2.5", "192.0.2.6"), ("127.0.0.250-127.0.1.5", 12, "127.0.0.250", "127.0.1.5"),
        ):
            found = gear.addresses_in(text)
            self.assertEqual((len(found), found[0], found[-1]), (count, first, last), text)
        self.assertEqual((gear.addresses_in(""), gear.addresses_in(" , ")), ([], []))

    def test_what_is_no_address_or_too_many(self):
        for text in ("switch-1", "192.0.2", "192.0.2.300", "192.0.2.10-5", "192.0.2.1-300", "192.0.2.0/33", "2001:db8::1", "-", "192.0.2.1-2-3"):
            with self.assertRaises(ValueError, msg=text):
                gear.addresses_in(text)
        for text in ("0.0.0.0/0", "127.0.0.0/21", "192.0.2.0-198.51.100.0", "127.0.0.0/22, 198.51.100.0/24"):
            with self.assertRaisesRegex(ValueError, "too many", msg=text):
                gear.addresses_in(text)


if __name__ == "__main__":
    unittest.main()
