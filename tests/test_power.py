"""Checks of what the servers draw: from the power meter, the processors, and the board management."""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import d_aquila, power  # noqa: E402


class ThisServer(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write(self, **files):
        for name, text in files.items():
            path = self.folder / name.replace("__", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{text}\n", encoding="utf-8")

    def test_the_meter_of_the_server_and_not_of_a_card(self):
        self.write(hwmon0__name="coretemp", hwmon1__name="amdgpu", hwmon1__power1_average=95_000_000)
        self.assertIsNone(power.meter(self.folder))
        self.write(hwmon2__name="power_meter", hwmon2__power1_average=212_000_000)
        self.assertEqual(power.meter(self.folder), 212)

    def test_older_kernels_keep_the_meter_one_folder_deeper(self):
        self.write(hwmon0__device__name="power_meter", hwmon0__device__power1_average=180_500_000)
        self.assertEqual(power.meter(self.folder), 180.5)

    def test_a_server_without_a_meter(self):
        self.assertIsNone(power.meter(self.folder / "missing"))
        self.write(hwmon0__name="power_meter", hwmon0__power1_average=0)
        self.assertIsNone(power.meter(self.folder))

    def test_a_meter_that_knows_nothing(self):
        """0xFFFFFFFF would be four million watts."""
        self.write(hwmon0__name="power_meter", hwmon0__power1_average=4_294_967_295_000)
        self.assertIsNone(power.meter(self.folder))
        for query in (d_aquila.NODE_QUERIES["power"][1], d_aquila.PAST_QUERIES["watts"], d_aquila.PAST_QUERIES["watts_max"]):
            self.assertIn(f"({power.METERS} < 100000)[", query)

    def zone(self, name, kind, energy, most=1_000_000_000):
        for file, value in (("name", kind), ("energy_uj", energy), ("max_energy_range_uj", most)):
            path = self.folder / name / file
            path.parent.mkdir(exist_ok=True)
            path.write_text(f"{value}\n", encoding="utf-8")

    def test_processors_count_what_they_use(self):
        processors = power.Processors()
        self.zone("intel-rapl:0", "package-0", 100_000_000)
        self.zone("intel-rapl:1", "package-1", 990_000_000)
        self.zone("intel-rapl:0:0", "dram", 5_000_000)
        self.assertIsNone(processors.watts(self.folder, 10))
        self.zone("intel-rapl:0", "package-0", 400_000_000)
        self.zone("intel-rapl:1", "package-1", 140_000_000)  # This counter was full and started over.
        self.zone("intel-rapl:0:0", "dram", 900_000_000)
        self.assertEqual(processors.watts(self.folder, 13), (300 + 150) / 3)

    def test_processors_that_do_not_count(self):
        self.assertIsNone(power.Processors().watts(self.folder / "missing", 1))


FILE = """
# The board management of our servers
user      monitor
password  a b#c

node01    10.0.0.11
node02    10.0.0.12   other  its own password
Node03    [fd00::3]
nonsense
node04    -oProxy
node05    10.0.0.15   half
"""


class Boards(unittest.TestCase):
    def test_the_file(self):
        found, wrong = power.boards(FILE)
        self.assertEqual([tuple(board) for board in found], [
            ("node01", "10.0.0.11", "monitor", "a b#c", ""), ("node02", "10.0.0.12", "other", "its own password", ""), ("Node03", "[fd00::3]", "monitor", "a b#c", ""),
        ])
        self.assertEqual(wrong, [9, 10, 11])

    def test_a_server_without_an_account(self):
        self.assertEqual(power.boards("node01 10.0.0.11\nnode02 10.0.0.12 me secret\ncipher 17"), ([power.Board("node02", "10.0.0.12", "me", "secret", "17")], [1]))
        self.assertEqual(power.boards(""), ([], []))

    def test_the_accounts_stand_in_a_file_that_is_there_already(self):
        text = "accounts /etc/site/bmc\nnode01 10.0.0.11\nnode02 10.0.0.12\nnode03 10.0.0.13 me mine\n"
        found, wrong = power.boards(text, lambda path: "# our boards\nnode01  root  a b#c \nnode03 root other\nnode09 root\n" if path == "/etc/site/bmc" else "")
        self.assertEqual([(board.server, board.user, board.password) for board in found], [("node01", "root", "a b#c"), ("node03", "me", "mine")])
        self.assertEqual(wrong, [3])

    def test_no_password_in_the_command(self):
        board = power.Board("node01", "10.0.0.11", "monitor", "secret", "")
        command = power.question(board, "17", power.SENSORS)
        self.assertNotIn("secret", command)
        self.assertEqual(command[-5:], ["-C", "17", "sdr", "elist", "full"])
        self.assertNotIn("-C", power.question(board, "", power.SENSORS))

    def test_the_whole_server(self):
        text = """
    Instantaneous power reading:                   220 Watts
    Minimum during sampling period:                 43 Watts
    Maximum during sampling period:                458 Watts
    Average power reading over sample period:      215 Watts
    IPMI timestamp:                           Thu Dec 24 00:41:19 2026
    Sampling period:                          00000001 Seconds.
    Power reading state is:                   activated
"""
        self.assertEqual(power.of_the_whole(text), 220)
        self.assertIsNone(power.of_the_whole(text.replace("220", "0")))
        self.assertIsNone(power.of_the_whole("DCMI request failed because: Invalid command (c1)"))

    def test_sensors_of_several_makers(self):
        for lines, watts in (
            (("Inlet Temp       | 04h | ok  |  7.1 | 22 degrees C", "Pwr Consumption  | 77h | ok  |  7.1 | 182 Watts"), 182),
            (("Total_Power      | 07h | ok  | 21.0 | 412 Watts", "CPU_Power        | 08h | ok  | 21.0 | 120 Watts", "PSU1_PIN | 0Ah | ok | 10.1 | 230 Watts"), 412),
            (("PSU1 Power In    | 0Ah | ok  | 10.1 | 110 Watts", "PSU2 Power In    | 0Bh | ok  | 10.2 | 96 Watts", "PSU1 Power Out   | 0Ch | ok  | 10.1 | 100 Watts", "GPU1 Power | 0Dh | ok | 11.1 | 70 Watts"), 206),
            (("PS1 Input Power  | 54h | ok  | 10.1 | 144 Watts", "PS2 Input Power  | 55h | ns  | 10.2 | No Reading"), 144),
            (("CPU_Power        | 08h | ok  | 21.0 | 120 Watts", "Fan1 | 30h | ok | 29.1 | 5000 RPM", ""), None),
            # What ipmitool itself has to say comes along: a file that is not there, a sensor that did not answer, and a board that is away.
            (("IANA PEN registry open failed: No such file or directory", "Pwr Consumption  | 77h | ok  |  7.1 | 182 Watts", "", "Get SDR 0041 command failed"), 182),
            (("Error: Unable to establish IPMI v2 / RMCP+ session",), None),
        ):
            self.assertEqual(power.of_the_sensors("\n".join(lines)), watts, lines[0])


    def test_sensors_that_prometheus_brings(self):
        """The sum on the page: the same watts stand there two or three times."""
        reading = lambda instance, name, watts: {"instance": instance, "name": name, "value": watts}
        whole = [reading("a:9290", name, watts) for name, watts in (("Total_Power", 512), ("PSU0_PIN", 262), ("PSU1_PIN", 250), ("CPU_Power", 270), ("FAN_Power", 36))]
        self.assertEqual(d_aquila.sum_of_sensors(whole), 512)
        self.assertEqual(d_aquila.sum_of_sensors([*whole, reading("b:9290", "PSU0_PIN", 100), reading("b:9290", "PSU1_PIN", 90), reading("c:9290", "CPU_Power", 70)]), 702)


OUTSIDE = "Error: Unable to establish IPMI v2 / RMCP+ session\n"


class Questions(unittest.TestCase):
    """What the boards are asked, and how often."""

    def setUp(self):
        self.asked, self.says, self.now = [], {}, 1000.0
        self.readings = power.Readings(self.ask)
        patch = mock.patch.object(power.time, "monotonic", side_effect=lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)

    def ask(self, command, password):
        address, cipher = command[command.index("-H") + 1], command[command.index("-C") + 1] if "-C" in command else ""
        self.asked.append((address, cipher, command[-1]))
        said = self.says[address]
        return said(cipher, command[-1], password) if callable(said) else said

    def look(self, *addresses, password="right", later=0):
        self.now, self.asked = self.now + later, []
        self.readings.look([power.Board(f"n{address}", address, "monitor", password, "") for address in addresses])
        return self.asked

    def test_one_question_is_enough(self):
        self.says = {"1": "Instantaneous power reading: 220 Watts", "2": "Instantaneous power reading: 310 Watts"}
        self.assertEqual(len(self.look("1", "2")), 2)
        self.assertEqual(self.readings.watts(), {"n1": 220, "n2": 310})
        self.assertEqual(self.readings.trouble(), {"silent": [], "refused": [], "without": []})

    def test_a_wrong_password_is_not_tried_again_and_again(self):
        self.says = {"1": lambda cipher, word, password: "Instantaneous power reading: 220 Watts" if password == "right" else f"> RAKP 2 HMAC is invalid\n{OUTSIDE}"}
        self.assertEqual(self.look("1", password="wrong"), [("1", "", "reading")])
        self.assertEqual(self.readings.trouble()["refused"], ["n1"])
        self.assertEqual(self.look("1", password="wrong", later=600), [])
        self.assertEqual(len(self.look("1", password="right", later=1)), 1)  # Somebody corrected the file.
        self.assertEqual((self.readings.watts(), self.readings.trouble()["refused"]), ({"n1": 220}, []))

    def test_an_older_board_needs_another_cipher(self):
        self.says = {"1": lambda cipher, word, password: "Instantaneous power reading: 220 Watts" if cipher == "3" else f"Error in open session response message : no matching cipher suite\n{OUTSIDE}"}
        self.assertEqual([cipher for _, cipher, _ in self.look("1")], ["", "17", "3"])
        self.assertEqual([cipher for _, cipher, _ in self.look("1", later=30)], ["3"])

    def test_a_board_that_knows_only_its_sensors(self):
        self.says = {"1": lambda cipher, word, password: "Pwr Consumption  | 77h | ok  |  7.1 | 182 Watts" if word == "full" else "DCMI request failed because: Invalid command (c1)"}
        self.assertEqual([word for _, _, word in self.look("1")], ["reading", "full"])
        self.assertEqual([word for _, _, word in self.look("1", later=30)], ["full"])
        self.assertEqual(self.readings.watts(), {"n1": 182})

    def test_a_board_without_any_number(self):
        self.says = {"1": lambda cipher, word, password: "Inlet Temp | 04h | ok | 7.1 | 22 degrees C" if word == "full" else "DCMI request failed because: Invalid command (c1)"}
        self.look("1")
        self.assertEqual(self.readings.trouble(), {"silent": [], "refused": [], "without": ["n1"]})
        self.assertEqual(self.look("1", later=600), [])

    def test_nobody_there(self):
        self.says = {"1": f"Error issuing Get Channel Authentication Capabilities request\n{OUTSIDE}", "2": ""}
        self.assertEqual(len(self.look("1", "2")), 2)
        self.assertEqual(self.readings.trouble()["silent"], ["n1", "n2"])

    def test_a_missed_question_does_not_make_the_sum_jump(self):
        self.says = {"1": "Instantaneous power reading: 220 Watts"}
        self.look("1")
        self.says = {"1": ""}
        self.look("1", later=30)
        self.assertEqual((self.readings.watts(), self.readings.trouble()["silent"]), ({"n1": 220}, []))
        self.look("1", later=170)
        self.assertEqual((self.readings.watts(), self.readings.trouble()["silent"]), ({}, ["n1"]))

    def test_a_server_that_left_the_file(self):
        self.says = {"1": "Instantaneous power reading: 220 Watts", "2": ""}
        self.look("1", "2")
        self.look()
        self.assertEqual((self.readings.watts(), self.readings.trouble()["silent"]), ({}, []))


class Sensors(unittest.TestCase):
    def test_every_sensor_says_whose_it_is(self):
        """The exporter for the boards is known by an address or by a name of the board. People know the server."""
        rows = [
            {"metric": {"__name__": "ipmi_temperature_celsius", "instance": place, "name": name}, "value": value}
            for place, name, value in (("10.0.0.1:9290", "01-Inlet Ambient", 21.0), ("gpu02-bmc", "Inlet Temp", 24.0), ("gpu02-bmc", "CPU1 Temp", 60.0), ("10.0.0.1:9290", "Inlet Temp 2", None))
        ] + [{"metric": {"__name__": "ipmi_power_watts", "instance": "10.0.0.1:9290", "name": f"PSU{number}"}, "value": value} for number, value in ((1, 200.0), (2, 300.0))]
        with mock.patch.object(d_aquila, "targets", return_value={"targets": []}), mock.patch.object(d_aquila, "prom_series_value", return_value=rows), mock.patch.object(
            d_aquila, "hardware_names", return_value={"10.0.0.1": "gpu01"}), mock.patch.object(d_aquila, "server_watts", return_value={}), mock.patch.object(d_aquila, "boards_view", return_value={}):
            said = d_aquila.ipmi_details()
        self.assertEqual([(row["server"], row["value"]) for row in said["inlet_temperatures"]], [("gpu02", 24.0), ("gpu01", 21.0)])
        self.assertEqual([(row["server"], row["name"]) for row in said["power_readings"]], [("gpu01", "PSU2"), ("gpu01", "PSU1")])
        self.assertEqual((said["summary"]["inlets"], said["summary"]["meters"], said["summary"]["inlet_max"]), (2, 2, 24.0))


class TheFile(unittest.TestCase):
    """It is read from the server, and only when nobody else can read it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.write("/usr/bin/ipmitool", "", 0o755)
        self.commands = []
        for where, name, value in (
            (d_aquila, "IS_WINDOWS", False), (d_aquila, "BOARDS_AT", {"servers": {}}), (d_aquila.accounts, "host_root", lambda: folder.name), (d_aquila, "READINGS", power.Readings(d_aquila.ask_board)),
            (d_aquila.accounts, "on_server", self.on_server), (d_aquila, "BOARDS", d_aquila.InTime(lambda: d_aquila.read_boards(), d_aquila.NO_BOARDS)), (d_aquila, "WATCHER", mock.Mock(problems=mock.Mock(seen=set()))),
        ):
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        # What a test began to read does not go on without the replacements above.
        self.addCleanup(lambda: [thread.join(5) for thread in threading.enumerate() if thread.name == "in-time"])

    def write(self, path, text, mode=0o600):
        file = Path(f"{self.root}{path}")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        file.chmod(mode)

    def on_server(self, command, request=b"", timeout=5, secrets=None):
        self.commands.append((command, secrets))
        return mock.Mock(stdout=b"    Instantaneous power reading:                   358 Watts\n", stderr=b"")

    def test_reading_it(self):
        self.write(power.BMC_FILE, "user monitor\npassword secret\nmds01.example.org 10.0.0.1\nnonsense\n")
        self.assertEqual({key: value for key, value in d_aquila.read_boards().items() if key != "file"}, {"state": "ok", "count": 1, "wrong": [4]})
        (command, secrets), = self.commands
        self.assertEqual(d_aquila.server_of({"instance": "10.0.0.1:9290"}, {}), "mds01")
        self.assertEqual((secrets, "secret" in " ".join(command)), ({"IPMI_PASSWORD": "secret"}, False))
        with mock.patch.object(power, "meter", return_value=None):
            self.assertEqual(d_aquila.server_watts(None), {"mds01": 358})
            with mock.patch.object(d_aquila, "hardware_names", return_value=None), mock.patch.object(d_aquila, "STARTED", time.monotonic() - 100):
                self.assertEqual(d_aquila.power_numbers(), {"watts:mds01": 358, "power": 358})
                d_aquila.STARTED += 90  # Other servers may not have been asked yet.
                self.assertEqual(d_aquila.power_numbers(), {"watts:mds01": 358})
        self.assertEqual(d_aquila.boards_view()["answered"], 1)
        self.assertNotIn("secret", repr(d_aquila.boards_view()))

    def test_more_servers_than_are_written_down(self):
        """The sum is of all of them, and the screen says that not every one has a line."""
        watts = {f"node{number:03d}": 100.0 for number in range(405)}
        with mock.patch.object(d_aquila, "server_watts", return_value=watts), mock.patch.object(d_aquila, "hardware_names", return_value=None), mock.patch.object(d_aquila, "STARTED", time.monotonic() - 100):
            kept = d_aquila.power_numbers()
        self.assertEqual((kept.pop("power"), len([key for key in kept if key.startswith("watts:")])), (40500.0, 400))
        lines = {key.removeprefix("watts:"): [100.0] for key in kept if key.startswith("watts:")}
        self.assertEqual((d_aquila.cut_short("power", lines), d_aquila.cut_short("cpu", lines)), ({"of": 405}, {}))
        # Prometheus may know all of them, and a small cluster loses nobody.
        self.assertEqual(d_aquila.cut_short("power", watts), {})
        with mock.patch.dict(d_aquila.METERED, count=30):
            self.assertEqual(d_aquila.cut_short("power", {}), {})

    def test_a_file_that_others_can_read_is_not_used(self):
        self.write(power.BMC_FILE, "user monitor\npassword secret\nmds01 10.0.0.1\n", 0o644)
        self.assertEqual((d_aquila.read_boards()["state"], self.commands), ("open", []))

    def test_the_other_file(self):
        self.write(power.BMC_FILE, "accounts /etc/site/bmc\nmds01 10.0.0.1\n")
        seen = d_aquila.read_boards()
        self.assertEqual((seen["state"], seen["file"]), ("lost", "/etc/site/bmc"))
        self.write("/etc/site/bmc", "mds01 root secret\n", 0o640)
        seen = d_aquila.read_boards()
        self.assertEqual((seen["state"], seen["file"], self.commands), ("open", "/etc/site/bmc", []))
        self.write("/etc/site/bmc", "mds01 root secret\n")
        seen = d_aquila.read_boards()
        self.assertEqual((seen["state"], seen["file"], len(self.commands)), ("ok", power.BMC_FILE, 1))

    def test_without_the_file_or_the_program(self):
        self.assertEqual(d_aquila.read_boards(), d_aquila.NO_BOARDS)
        self.write(power.BMC_FILE, "user monitor\npassword secret\nmds01 10.0.0.1\n")
        (self.root / "usr/bin/ipmitool").unlink()
        seen = d_aquila.read_boards()
        self.assertEqual((seen["state"], seen["count"], self.commands), ("tool", 1, []))


if __name__ == "__main__":
    unittest.main()
