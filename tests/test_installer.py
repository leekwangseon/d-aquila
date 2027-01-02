"""What the installer decides and whom it serves. The commands it uses are replaced, so no server is needed."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
COCKPIT = "<!DOCTYPE html><title>Loading...</title>"
FIREWALL = "public {}\n  target: default\n  interfaces: {}\n  sources: \n  services: ssh\n  ports: {}\n  masquerade: no\n  forward-ports: \n  rich rules: "
PROMETHEUS = '{"status":"success","data":{"resultType":"scalar","result":[1,"1"]}}'
# Two network cards, and what else has an address on a server. It goes out with the second card.
ADDRESSES = """ip() { case "$*" in
  "-4 route show default") echo "default via 10.0.0.254 dev eth0 proto static metric 100" ;;
  "-4 -o addr show") printf '%s\n' "1: lo    inet 127.0.0.1/8 scope host lo" "2: eth1    inet 192.168.7.9/24 brd 192.168.7.255 scope global eth1" \\
    "3: eth0    inet ${OUTER:-10.0.0.5}/16 brd 10.0.255.255 scope global eth0" "4: docker0    inet 172.17.0.1/16 scope global docker0" "5: idrac    inet 169.254.1.2/24 scope link idrac" ;;
esac; }
"""


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class Parts(unittest.TestCase):
    def run_part(
        self, commands: str, answers: dict[str, str] | None = None, ports: tuple[int, ...] = (), typed: str | None = None, before: str = "", fails: bool = False,
        **settings: str,
    ) -> str:
        """Run a part of the installer on a server where these addresses answer and these ports are taken.

        "typed" is what somebody at a terminal answers, "before" is what the previous install wrote down.
        """
        web = "".join(f"*'{address}/'*) echo '{answer}' ;; " for address, answer in (answers or {}).items())
        taken = "|".join(f"*':{port}'" for port in ports) or "nothing"
        program = (SCRIPTS / "install.sh").read_text(encoding="utf-8").replace('\nmain "$@"\n', "\n")
        script = f'{program}\ncurl() {{ case "$*" in {web}*) return 7 ;; esac; }}\nss() {{ case "$*" in {taken}) echo LISTEN ;; esac; }}\nsysctl() {{ echo "${{FORWARDS:-0}}"; }}\n{commands}'
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as beside:
            part = Path(folder) / "part.sh"
            part.write_text(script, encoding="utf-8")
            if before:
                (Path(folder) / ".env").write_text(before, encoding="utf-8")
            keyboard, terminal = os.openpty() if typed is not None else (None, subprocess.DEVNULL)
            if typed is not None:
                os.write(keyboard, typed.encode())
            try:
                done = subprocess.run(
                    ["bash", str(part)], stdin=terminal, capture_output=True, encoding="utf-8", timeout=30,
                    env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "D_AQUILA_INSTALL_DIR": folder, "D_AQUILA_ROOT_DIR": f"{beside}/root", **settings},
                )
            finally:
                if typed is not None:
                    os.close(keyboard)
                    os.close(terminal)
        if fails:
            self.assertEqual(done.returncode, 1, done.stdout)
            return done.stdout + done.stderr
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return done.stdout


class Installer(Parts):
    def prometheus(self, first: str = "", **situation) -> tuple[str, str, str]:
        """What is decided: (start the bundled one, address, port). OWN is what Docker knows about a Prometheus of an earlier installation."""
        commands = f'docker() {{ [ -n "${{OWN:-}}" ] && echo "$OWN"; }}; sleep() {{ :; }}; {first} detect_prometheus; tell_notes; echo "$BUNDLED_PROMETHEUS $PROMETHEUS_URL $(prometheus_port)"'
        return tuple(self.run_part(commands, **situation).splitlines()[-1].split())

    def test_a_running_prometheus_is_used(self):
        self.assertEqual(self.prometheus(answers={"localhost:9090": PROMETHEUS}, ports=(9090,)), ("false", "http://localhost:9090", "9090"))

    def test_an_empty_server_gets_the_bundled_one(self):
        self.assertEqual(self.prometheus(), ("true", "http://localhost:9090", "9090"))

    def test_cockpit_is_not_taken_for_prometheus(self):
        self.assertEqual(self.prometheus(answers={"localhost:9090": COCKPIT, "127.0.0.1:9090": COCKPIT}, ports=(9090,)), ("true", "http://localhost:9091", "9091"))

    def test_the_next_free_port_is_taken(self):
        self.assertEqual(self.prometheus(ports=(9090, 9091, 9092)), ("true", "http://localhost:9093", "9093"))

    def test_an_update_finds_the_one_on_the_other_port(self):
        found = self.prometheus(
            answers={"localhost:9090": COCKPIT, "localhost:9091": PROMETHEUS}, ports=(9090, 9091), D_AQUILA_PROMETHEUS_URL="http://localhost:9091"
        )
        self.assertEqual(found, ("false", "http://localhost:9091", "9091"))

    def test_an_update_right_after_a_restart_keeps_the_port(self):
        """The bundled one has its port already, but does not answer yet. It is no other program, and no other one takes its place."""
        own = {"D_AQUILA_PROMETHEUS_URL": "http://localhost:9091", "D_AQUILA_BUNDLED_PROMETHEUS": "true", "OWN": "true --web.listen-address=127.0.0.1:9091"}
        for others in ({}, {"localhost:9090": COCKPIT}, {"localhost:9090": PROMETHEUS}):
            self.assertEqual(self.prometheus(answers=others, ports=(9090, 9091), **own), ("true", "http://localhost:9091", "9091"))
        soon = f"sleep() {{ curl() {{ echo '{PROMETHEUS}'; }}; }}; MODE=monitor; COLLECT=true;"
        self.assertEqual(self.prometheus(soon, ports=(9090, 9091), **own), ("true", "http://localhost:9091", "9091"))
        stopped = {**own, "OWN": own["OWN"].replace("true", "false")}
        self.assertEqual(self.prometheus(ports=(9090, 9091), **stopped), ("true", "http://localhost:9092", "9092"))  # Then the port belongs to somebody else.

    def test_the_first_bundled_one_is_known_as_well(self):
        """It was started without an address, and every computer reached it. An update has to replace it, not to leave it as somebody else's."""
        first = "true --config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/prometheus --web.enable-lifecycle"
        full = "MODE=full; COLLECT=true;"
        self.assertEqual(self.prometheus(full, answers={"localhost:9090": PROMETHEUS}, ports=(9090,), OWN=first), ("true", "http://localhost:9090", "9090"))
        there = f'docker() {{ echo "{first}"; }}; MODE=full; PROMETHEUS_URL=http://localhost:9090'
        self.assertIn("Prometheus에는 로그인이 없어서", self.run_part(f"{there}; tell_closed_prometheus; tell_notes"))
        self.assertEqual(self.run_part(f"{there}; PROMETHEUS_BIND=0.0.0.0; tell_closed_prometheus; tell_notes").strip(), "")
        self.assertNotIn("known", self.run_part(f"{there}; PROMETHEUS_URL=http://localhost:9091; own_prometheus && echo known; true"))  # It never had another port.
        self.assertNotIn("known", self.run_part(f'docker() {{ echo "{first.replace("true", "false", 1)}"; }}; own_prometheus && echo known; true'))

    def test_an_own_port_can_be_chosen(self):
        self.assertEqual(self.prometheus(D_AQUILA_PROMETHEUS_URL="http://localhost:19090/"), ("true", "http://localhost:19090", "19090"))

    def test_a_prometheus_on_another_server_stays_chosen_while_it_is_away(self):
        away = {"D_AQUILA_PROMETHEUS_URL": "http://monitor.example.org:9090"}
        self.assertEqual(self.prometheus(**away)[:2], ("false", "http://monitor.example.org:9090"))
        self.assertEqual(self.prometheus(**away, D_AQUILA_BUNDLED_PROMETHEUS="true")[:2], ("true", "http://localhost:9090"))

    def test_switching_the_bundled_one_off_is_respected(self):
        self.assertEqual(self.prometheus(D_AQUILA_BUNDLED_PROMETHEUS="false")[:2], ("false", "http://localhost:9090"))

    def networks(self, routes: str, peers: str = "") -> tuple[int, str]:
        """What the installer says about these routes and connections, and whether it goes on."""
        commands = f'''ip() {{ printf '%s\\n' "$ROUTES"; }}
ss() {{ printf '%s\\n' "$PEERS"; }}
set +e; (set -e; check_docker_networks; tell_notes) 2>&1; echo "code $?"'''
        *said, code = self.run_part(commands, ROUTES=routes, PEERS=peers).splitlines()
        return int(code.split()[1]), "\n".join(said)

    def test_docker_may_start_where_nothing_overlaps(self):
        plain = "default via 10.0.2.2 dev eth0\n10.0.0.0/16 dev eth0 proto kernel scope link src 10.0.0.1\n192.168.7.0/24 dev ib0 scope link"
        self.assertEqual(self.networks(plain, "0 0 10.0.0.1:22 192.0.2.44:51234"), (0, ""))

    def test_an_own_network_among_the_ranges_of_docker_is_only_mentioned(self):
        code, said = self.networks("default via 10.0.2.2 dev eth0\n172.20.0.0/16 dev eth1 proto kernel scope link src 172.20.0.1")
        self.assertEqual(code, 0)
        self.assertIn("172.20.0.0/16", said)
        self.assertIn('"default-address-pools": [{"base": "10.213.0.0/16", "size": 24}]', said)
        self.assertEqual((said.count("NOTE:"), said.count("참고:")), (1, 1))

    def test_docker_is_stopped_from_covering_a_network_behind_a_router(self):
        code, said = self.networks("default via 10.0.2.2 dev eth0\n172.16.0.0/12 via 10.0.0.254 dev eth1 proto static metric 100\n10.0.0.0/8 via 10.0.0.254 dev eth1")
        self.assertEqual(code, 1)
        self.assertIn("could then no longer reach: 172.16.0.0/12.", said)
        self.assertIn("192.168.208.0/20", said)  # All of 10.x is in use here.

    def test_docker_is_stopped_from_cutting_off_the_administrator(self):
        code, said = self.networks("default via 10.0.2.2 dev eth0", "0 0 10.0.2.15:22 172.17.9.80:51234")
        self.assertEqual(code, 1)
        self.assertIn("172.17.9.80", said)

    def test_docker_steps_aside_for_a_network_it_can_see(self):
        connected = "default via 10.0.2.2 dev eth0\n172.17.0.0/16 dev eth1 proto kernel scope link src 172.17.0.9"
        self.assertEqual(self.networks(connected, "0 0 172.17.0.9:22 172.17.9.80:51234")[0], 0)
        self.assertEqual(self.networks(connected, "0 0 10.0.2.15:22 172.18.9.80:51234")[0], 1)

    def test_a_split_default_route_is_no_network(self):
        self.assertEqual(self.networks("0.0.0.0/1 via 10.8.0.1 dev tun0\n128.0.0.0/1 via 10.8.0.1 dev tun0\ndefault via 10.0.2.2 dev eth0"), (0, ""))

    def test_other_kinds_of_routes_do_no_harm(self):
        self.assertEqual(self.networks("default via 10.0.2.2 dev eth0\nblackhole 172.17.4.0/24 proto bird\n172.18.0.0/16 dev docker0 scope link"), (0, ""))

    def firewall(self, now: str, saved: str, zones: str = "block public trusted", **settings: str) -> tuple[int, str]:
        """What the installer says before Docker starts, with this firewall and packets forwarded for others."""
        commands = '''firewall-cmd() { case "$*" in
  --state) echo running ;; "--permanent --get-zones") echo "$ZONES" ;;
  --list-all-zones) echo "$NOW" ;; "--permanent --list-all-zones") echo "$SAVED" ;; *) return 2 ;; esac; }
saved_kernel_settings() { echo "${KERNEL:-}"; }
set +e; (set -e; check_firewall_saved; check_forwarding; tell_notes) 2>&1; echo "code $?"'''
        *said, code = self.run_part(commands, NOW=now, SAVED=saved, ZONES=zones, **settings).splitlines()
        return int(code.split()[1]), "\n".join(said)

    def test_what_the_firewall_would_forget_is_saved_first(self):
        code, said = self.firewall(FIREWALL.format("(default, active)", "eth0", "443/tcp 6817/tcp"), FIREWALL.format("(default)", "", "443/tcp"))
        self.assertEqual(code, 1)
        self.assertIn("would be gone: public: port 6817/tcp. Save them", said)
        self.assertIn("sudo firewall-cmd --runtime-to-permanent", said)
        self.assertIn("Nothing was changed.", said)

    def test_rules_and_masquerading_count_too(self):
        now = FIREWALL.format("(active)", "eth0", "443/tcp").replace("masquerade: no", "masquerade: yes") + '\n\trule family="ipv4" source address="192.0.2.0/24" accept\n\trule family="ipv4" source address="198.51.100.7" reject'
        code, said = self.firewall(now, FIREWALL.format("", "", "443/tcp"))
        self.assertEqual(code, 1)
        self.assertIn('gone: public: masquerade; public: rule family="ipv4" source address="192.0.2.0/24" accept. Save', said)  # The banned address is no loss.

    def test_a_saved_firewall_is_no_obstacle(self):
        saved = FIREWALL.format("(default)", "", "443/tcp")
        self.assertEqual(self.firewall(FIREWALL.format("(default, active)", "eth0 eth1", "443/tcp"), saved), (0, ""))
        # Docker has been here before. The firewall does not read its files again.
        self.assertEqual(self.firewall(FIREWALL.format("(active)", "eth0", "443/tcp 6817/tcp"), saved, "docker public"), (0, ""))

    def test_a_gateway_keeps_forwarding_after_a_restart(self):
        saved = FIREWALL.format("(default)", "", "443/tcp")
        code, said = self.firewall(saved, saved, FORWARDS="1")
        self.assertEqual((code, said.count("NOTE:"), said.count("참고:")), (0, 1, 1))
        self.assertIn("/etc/sysctl.d/90-forward.conf", said)
        for kept in ("net.ipv4.ip_forward = 1", "net/ipv4/ip_forward=1", "-net.ipv4.conf.all.forwarding=1"):
            self.assertEqual(self.firewall(saved, saved, FORWARDS="1", KERNEL=f"# a comment\n{kept}"), (0, ""))
        self.assertIn("NOTE:", self.firewall(saved, saved, FORWARDS="1", KERNEL="#net.ipv4.ip_forward=1\nnet.ipv4.ip_forward = 0")[1])
        gateway = saved.replace("masquerade: no", "masquerade: yes")
        self.assertEqual(self.firewall(gateway, gateway, FORWARDS="1"), (0, ""))
        self.assertEqual(self.firewall(saved, saved), (0, ""))

    def docker(self, have: str, routes: str = "default via 10.0.2.2 dev eth0", version: str = "Docker version 29", runs: str = "", modules: str = "there", compose: str = "true") -> tuple[int, list[str], str]:
        """The exit code, the steps and the words of install_docker on a server that has these commands."""
        script = f'''STEPS="$D_AQUILA_INSTALL_DIR/steps"; echo "{runs}" > "$STEPS"
step() {{ echo "$*" >> "$STEPS"; }}
command() {{ [[ " {have} " == *" $2 "* ]]; }}
ip() {{ printf '%s\\n' "$ROUTES"; }}
apt-get() {{ step "apt-get $1"; }}
dnf() {{ [[ "$*" == *modules* ]] && step "dnf $1 $3" || step "dnf $1"; [ "{modules}" != gone ] || [[ "$*" != *modules* ]]; }}
uname() {{ echo 6.12.0-1; }}
rpm() {{ [ "$2" = kernel-core-6.12.0-1 ] && [ "{modules}" != foreign ]; }}
modinfo() {{ [ "{modules}" = there ]; }}
curl() {{ echo "echo get.docker.com >> '$STEPS'"; }}
systemctl() {{ step "systemctl $*"; }}
docker() {{ case "$1" in --version) echo "{version}" ;; info) grep -qE '^(systemctl|runs)' "$STEPS" ;; compose) {compose} ;; esac; }}
set +e; (set -e; install_docker; tell_notes) 2>&1; echo "code $?"; cat "$STEPS"'''
        said, steps = self.run_part(script, ROUTES=routes).split("code ")
        code, *steps = steps.split("\n")
        return int(code), [step for step in steps if step], said

    def test_docker_is_installed_and_started(self):
        self.assertEqual(self.docker("dnf")[:2], (0, ["dnf install", "get.docker.com", "systemctl enable --now docker"]))
        self.assertEqual(self.docker("apt-get")[:2], (0, ["apt-get update", "apt-get install", "get.docker.com", "systemctl enable --now docker"]))
        self.assertEqual(self.docker("docker dnf")[:2], (0, ["systemctl enable --now docker"]))

    def test_modules_for_the_running_kernel_come_first(self):
        there = ["dnf install", "get.docker.com", "systemctl enable --now docker"]
        self.assertEqual(self.docker("dnf", modules="missing")[:2], (0, ["dnf install kernel-modules-extra-6.12.0-1", *there]))
        self.assertEqual(self.docker("dnf", modules="foreign")[:2], (0, there))
        code, steps, said = self.docker("dnf", modules="gone")
        self.assertEqual((code, steps), (1, ["dnf install kernel-modules-extra-6.12.0-1"]))
        self.assertIn("sudo reboot", said)

    def test_nothing_is_changed_where_docker_would_cut_something_off(self):
        behind_a_router = "default via 10.0.2.2 dev eth0\n172.17.0.0/16 via 10.0.0.254 dev eth1"
        for have in ("dnf", "docker dnf"):
            code, steps, said = self.docker(have, behind_a_router)
            self.assertEqual((code, steps), (1, []))
            self.assertIn("Nothing was changed.", said)
        self.assertEqual(self.docker("docker dnf", behind_a_router, runs="runs"), (0, ["runs"], ""))  # What it covers is covered already.

    def test_docker_without_compose_is_told_before_anything_is_changed(self):
        """The Docker of Ubuntu comes without it."""
        code, steps, said = self.docker("docker apt-get", runs="runs", compose="false")
        self.assertEqual((code, steps), (1, ["runs"]))
        self.assertIn("docker-compose-v2", said)
        self.assertEqual(self.docker("docker docker-compose apt-get", runs="runs", compose="false")[0], 0)

    def test_podman_is_not_taken_for_docker(self):
        code, steps, said = self.docker("docker dnf", version="podman version 6.1.4", runs="runs")
        self.assertEqual((code, steps), (1, ["runs"]))
        self.assertIn("remove podman-docker", said)


class Disks(Parts):
    @unittest.skipUnless(Path("/run/systemd/system").is_dir(), "needs systemd")
    def test_whoever_did_not_want_them_watched_is_remembered(self):
        off = "D_AQUILA_WATCH_DISKS='false'\n"
        for before, settings, asked in (("A=1\n", {}, True), (off, {}, False), ("A=1\n", {"D_AQUILA_WATCH_DISKS": "false"}, False), (off, {"D_AQUILA_WATCH_DISKS": "true"}, True)):
            self.assertEqual("asked" in self.disks(before=before, **settings), asked, (before, settings))
        for word, wanted in (("yes", "true"), ("1", "true"), ("True", "true"), ("on", "true"), ("no", "false"), ("0", "false"), ("FALSE", "false")):  # As with the other switches.
            self.assertEqual(self.disks(timer="there", D_AQUILA_WATCH_DISKS=word).split(), ["asked:", wanted], word)

    def disks(self, timer: str = "", before: str = "A=1\n", python: str = "yes", **situation) -> str:
        """What is done and said about the disks of this server. A timer that is there comes from an earlier run."""
        commands = f'''OLD_ENV="$(cat "$INSTALL_DIR/.env")"; DISK_TIMER="$INSTALL_DIR/d-aquila-disks.timer"; {timer and ': > "$DISK_TIMER";'}
bash() {{ echo "asked: $D_AQUILA_WATCH_DISKS" >&3; [ -z "{python}" ] || : > "$DISK_TIMER"; }}; exec 3>&1; watch_own_disks; tell_notes'''
        return self.run_part(commands, before=before, **situation)

    @unittest.skipUnless(Path("/run/systemd/system").is_dir(), "needs systemd")
    def test_the_timer_is_no_secret(self):
        """Whoever chose to only watch reads that something was added, once, and how to do without it."""
        self.assertIn("d-aquila-disks.timer", self.disks())
        self.assertIn("sudo D_AQUILA_WATCH_DISKS=false bash scripts/install.sh", self.disks())
        self.assertEqual(self.disks(timer="there").split(), ["asked:", "true"])
        self.assertEqual(self.disks(timer="there", D_AQUILA_WATCH_DISKS="false").split(), ["asked:", "false"])
        self.assertEqual(self.disks(D_AQUILA_WATCH_DISKS="false").strip(), "")
        # The script is content where there is no Python 3, but nobody may read of a timer that is not there.
        said = self.disks(python="")
        self.assertIn("The disks of this server are not watched. To see why:", said)
        self.assertNotIn("d-aquila-disks.timer", said)

    def on_a_server(self, *steps: str) -> list[str]:
        """Run the part that goes to the nodes, with folders of its own in place of those of the system."""
        script = (SCRIPTS / "setup-exporters.sh").read_text(encoding="utf-8")
        part = re.search(r"^disks_part\(\) \{\n.*?(?=^write_generated_scripts\(\) \{)", script, re.S | re.M)[0]
        with tempfile.TemporaryDirectory() as folder:
            for path in ("units", "lib", "programs"):
                (Path(folder) / path).mkdir()
            for was, now in (("/etc/systemd/system", "units"), ("/var/lib/d-aquila", "lib"), ("/opt/d-aquila-exporters", "programs")):
                self.assertIn(was, part)
                part = part.replace(was, f"{folder}/{now}")
            stubs = f'SCRIPT_DIR="{SCRIPTS}"\nFOLDER="{folder}"\n{part}\nsource <(disks_part)\nset -e\nsystemctl() {{ echo "$*" >> "$FOLDER/calls"; }}\n'
            done = subprocess.run(["bash", "-c", stubs + "\n".join(steps)], capture_output=True, encoding="utf-8", timeout=30, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return done.stdout.replace(folder, "").splitlines()

    @unittest.skipIf(os.name == "nt", "needs bash")
    def test_a_timer_that_nobody_wants_any_more_leaves_no_old_news(self):
        """D-aquila would call the disks silent for a week, and send people to look whether the server is on."""
        there = 'watch_disks "$FOLDER/lib/metrics"; : > "$FOLDER/lib/metrics/d-aquila-disks.prom"; : > "$FOLDER/lib/metrics/d-aquila-states.prom"; : > "$FOLDER/lib/metrics/d-aquila-fabric.prom"; : > "$FOLDER/lib/metrics/other.prom"; rm "$FOLDER/calls"'
        said = self.on_a_server(there, "export D_AQUILA_WATCH_DISKS=false", 'watch_disks ""', 'cat "$FOLDER/calls"', 'ls "$FOLDER/lib/metrics"')
        self.assertEqual(said, [
            "The disks of this server are not watched any more, and neither are its services and folders.",
            "disable --now d-aquila-disks.timer", "stop d-aquila-look.service", "stop d-aquila-disks.service", "stop d-aquila-states.service", "stop d-aquila-fabric.service", "other.prom",
        ])

    @unittest.skipIf(os.name == "nt", "needs bash")
    def test_one_timer_starts_programs_that_do_not_wait_for_each_other(self):
        """A disk that hangs must not silence what the other one tells, and the other way round. A timer does not fire while the service that it starts still runs, so that one has to end at once."""
        units = 'cd "$FOLDER/units"; grep -H -e ^Wants -e ^ExecStart -e ^After -e ^Type -e ^Unit= -e ^TimeoutStartSec *.service *.timer; ls'
        python = shutil.which("python3", path="/usr/bin:/bin")
        self.assertEqual(self.on_a_server('watch_disks "$FOLDER/lib/metrics"', units, 'ls "$FOLDER/programs"'), [
            "d-aquila-disks.service:Type=oneshot",
            f'd-aquila-disks.service:ExecStart={python} -I /programs/disk-states.py --out "/lib/metrics/d-aquila-disks.prom" --memory /lib/disks.json', "d-aquila-disks.service:TimeoutStartSec=120",
            "d-aquila-fabric.service:Type=oneshot", f'd-aquila-fabric.service:ExecStart={python} -I /programs/fabric-links.py --out "/lib/metrics/d-aquila-fabric.prom"', "d-aquila-fabric.service:TimeoutStartSec=90",
            "d-aquila-look.service:Wants=d-aquila-disks.service d-aquila-states.service d-aquila-fabric.service", "d-aquila-look.service:Type=oneshot", "d-aquila-look.service:ExecStart=/bin/true",
            "d-aquila-states.service:Type=oneshot", f'd-aquila-states.service:ExecStart={python} -I /programs/server-states.py --out "/lib/metrics/d-aquila-states.prom" --memory /run/d-aquila-states.json',
            "d-aquila-states.service:TimeoutStartSec=60", "d-aquila-disks.timer:Unit=d-aquila-look.service",
            "d-aquila-disks.service", "d-aquila-disks.timer", "d-aquila-fabric.service", "d-aquila-look.service", "d-aquila-states.service", "disk-states.py", "fabric-links.py", "server-states.py",
        ])
        # The question about the cables goes through the whole network. Of all servers only the one with D-aquila always asks it.
        own = self.on_a_server('D_AQUILA_OWN_SERVER=true', 'watch_disks "$FOLDER/lib/metrics"', 'grep ^ExecStart "$FOLDER/units/d-aquila-fabric.service"')
        self.assertTrue(own[0].endswith(" --always"), own)
        # Also after somebody installed the programs on it as on any other server.
        again = self.on_a_server('D_AQUILA_OWN_SERVER=true', 'watch_disks "$FOLDER/lib/metrics"', 'unset D_AQUILA_OWN_SERVER', 'watch_disks "$FOLDER/lib/metrics"', 'grep ^ExecStart "$FOLDER/units/d-aquila-fabric.service"',
                                 ': > "$FOLDER/lib/metrics/d-aquila-fabric.prom"', 'export D_AQUILA_WATCH_DISKS=false', 'watch_disks "" > /dev/null', 'ls "$FOLDER/lib/metrics"')
        self.assertEqual((again[0].endswith(" --always"), again[1:]), (True, []), again)

    @unittest.skipIf(os.name == "nt", "needs bash")
    def test_a_server_without_the_timer_is_left_alone(self):
        self.assertEqual(self.on_a_server("export D_AQUILA_WATCH_DISKS=false", 'watch_disks "$FOLDER/lib/metrics"', 'ls "$FOLDER/lib"'), [])


class Modes(Parts):
    """Only watching or everything, who may open it, and with which address. All of it is asked before anything is changed."""

    RUNNING = {"localhost:9090": PROMETHEUS}
    QUESTIONS = 'check_settings; choose_mode; choose_access; choose_encryption; check_admin; choose_collecting; choose_exporter_mode "$WAY"'
    STATE = 'echo; echo "$MODE bind=$BIND login=$LOGIN collect=$COLLECT way=$EXPORTER_MODE"'
    FULL = "D_AQUILA_PROMETHEUS_URL=http://localhost:9090\nD_AQUILA_ENABLE_SUBMIT=true\nD_AQUILA_HOME_DIR=/data/home\nD_AQUILA_SITE_NAME='Seoul, Korea'\n"

    def choose(self, own: str = "", way: str = "", groups: str = "hana", **situation) -> tuple[str, str]:
        """What is decided, and all that was said. "own" is what Docker knows about a Prometheus of an earlier installation."""
        stubs = f'''{ADDRESSES}docker() {{ [ -n "{own}" ] && echo "{own}"; }}
id() {{ echo "{groups}"; }}
REPO_ROOT="{SCRIPTS.parent}"; WAY="{way}"
'''
        said = self.run_part(f"{stubs}{self.QUESTIONS}; tell_notes; {self.STATE}", **{"answers": self.RUNNING, **situation})
        return said.splitlines()[-1], said

    def test_a_new_server_is_only_watched(self):
        chosen, said = self.choose()
        self.assertEqual(chosen, "monitor bind=0.0.0.0 login=admins collect=false way=")
        self.assertIn("D_AQUILA_MODE=full", said)

    def test_whoever_had_everything_keeps_it(self):
        chosen, said = self.choose(before=self.FULL)
        self.assertEqual(chosen, "full bind=0.0.0.0 login= collect=true way=plan")
        self.assertNotIn("NOTE", said)

    def test_asking_for_jobs_asks_for_everything(self):
        self.assertEqual(self.choose(D_AQUILA_ENABLE_SUBMIT="true")[0], "full bind=0.0.0.0 login= collect=true way=plan")
        chosen, said = self.choose(before="D_AQUILA_MODE=monitor\n", D_AQUILA_ENABLE_SUBMIT="true")
        self.assertEqual(chosen.split()[0], "monitor")
        self.assertIn("sudo D_AQUILA_MODE=full D_AQUILA_ENABLE_SUBMIT=true bash scripts/install.sh", said)
        self.assertNotIn("NOTE", self.choose(before="D_AQUILA_MODE=monitor\nD_AQUILA_ENABLE_SUBMIT=true\n")[1])  # Left from before, for later.

    def test_an_update_keeps_the_answers(self):
        before = "D_AQUILA_MODE=monitor\nD_AQUILA_BIND=10.0.0.5\nD_AQUILA_LOGIN=everyone\nD_AQUILA_COLLECT=true\n"
        self.assertEqual(self.choose(before=before)[0], "monitor bind=10.0.0.5 login=everyone collect=true way=plan")
        self.assertEqual(self.choose(before=before, D_AQUILA_LOGIN="admins", D_AQUILA_COLLECT="false")[0], "monitor bind=10.0.0.5 login=admins collect=false way=")

    def test_another_mode_starts_anew_at_the_same_address(self):
        chosen, said = self.choose(before=f"{self.FULL}D_AQUILA_BIND=10.0.0.5\n", D_AQUILA_MODE="monitor")
        self.assertEqual(chosen, "monitor bind=10.0.0.5 login=admins collect=false way=")
        self.assertEqual(self.choose(before=self.FULL, D_AQUILA_MODE="monitor")[0], "monitor bind=0.0.0.0 login=admins collect=false way=")
        self.assertIn("sudo D_AQUILA_MODE=full bash scripts/install.sh", said)
        self.assertEqual((said.count("NOTE:"), said.count("참고:")), (1, 1))
        back = "D_AQUILA_MODE=monitor\nD_AQUILA_BIND=127.0.0.1\nD_AQUILA_LOGIN=admins\nD_AQUILA_COLLECT=false\n"
        self.assertEqual(self.choose(before=back, D_AQUILA_MODE="full")[0], "full bind=127.0.0.1 login= collect=true way=plan")

    def test_the_questions(self):
        for typed, chosen in (
            ("\n\n\n", "monitor bind=0.0.0.0 login=admins collect=false way="),
            ("1\n2\n2\n", "monitor bind=10.0.0.5 login=everyone collect=false way="),
            ("monitor\n192.168.7.9\neveryone\n", "monitor bind=192.168.7.9 login=everyone collect=false way="),
            ("\n10.0.0.6\ntunnel\n\n", "monitor bind=127.0.0.1 login=admins collect=false way="),
            ("maybe\n2\n\n3\n", "full bind=0.0.0.0 login= collect=true way=deploy"),
            ("2\n3\n\n", "full bind=192.168.7.9 login= collect=true way=plan"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(self.choose(typed=typed)[0], chosen)

    def test_whoever_names_the_address_is_not_asked(self):
        for address, bind in (("10.0.0.5", "10.0.0.5"), ("all", "0.0.0.0"), ("tunnel", "127.0.0.1"), ("0.0.0.0", "0.0.0.0"), ("2001:db8::5", "2001:db8::5")):
            chosen, said = self.choose(typed="", D_AQUILA_MODE="monitor", D_AQUILA_BIND=address)
            self.assertEqual(chosen, f"monitor bind={bind} login=admins collect=false way=")
            self.assertNotIn("Select", said)

    def test_only_addresses_that_others_can_reach_are_offered(self):
        said = self.choose(typed="1\n\n\n")[1]
        lines = [line.split() for line in said[said.index("With which address"):].splitlines()[1:6]]
        self.assertEqual([line[:2] for line in lines if line], [["1)", "all"], ["2)", "10.0.0.5"], ["3)", "192.168.7.9"], ["4)", "tunnel"]])
        self.assertIn("(eth1)", said)

    def test_a_server_that_moved_is_asked_again(self):
        before = "D_AQUILA_MODE=monitor\nD_AQUILA_BIND=10.9.9.9\nD_AQUILA_LOGIN=everyone\nD_AQUILA_COLLECT=false\n"
        chosen, said = self.choose(before=before, typed="2\n")
        self.assertEqual(chosen, "monitor bind=10.0.0.5 login=everyone collect=false way=")
        self.assertIn("no longer has the address 10.9.9.9", said)
        self.assertEqual(self.choose(before=before, D_AQUILA_BIND="all")[0], "monitor bind=0.0.0.0 login=everyone collect=false way=")
        # Nobody is there to choose, and opening every address is no guess to make.
        said = self.choose(before=before, fails=True)[1]
        self.assertIn("sudo D_AQUILA_BIND=192.168.7.9 bash scripts/install.sh", said)
        self.assertIn("Nothing was changed.", said)

    def test_what_was_closed_stays_closed(self):
        self.assertEqual(self.choose(before="D_AQUILA_MODE=monitor\nD_AQUILA_BIND=127.0.0.1\n")[0], "monitor bind=127.0.0.1 login=admins collect=false way=")
        self.assertEqual(self.choose(before="D_AQUILA_MODE=monitor\n")[0], "monitor bind=127.0.0.1 login=admins collect=false way=")

    def test_a_server_without_prometheus_is_offered_one(self):
        self.assertEqual(self.choose(typed="\n\n\n\n\n", answers={})[0], "monitor bind=0.0.0.0 login=admins collect=true way=plan")
        self.assertEqual(self.choose(typed="\n\n\nno\n", answers={})[0], "monitor bind=0.0.0.0 login=admins collect=false way=")
        self.assertEqual(self.choose(answers={})[0], "monitor bind=0.0.0.0 login=admins collect=false way=")  # Nobody was there to say yes.

    def test_the_prometheus_of_an_earlier_installation_is_looked_after(self):
        listening = "true --config.file=/etc/prometheus/prometheus.yml --web.listen-address=0.0.0.0:{} --web.enable-lifecycle"
        for own, collects in ((listening.format(9090), "true"), (listening.format(9091), "false"), (listening.format(9090).replace("true", "false", 1), "false")):
            with self.subTest(own=own):
                self.assertIn(f"collect={collects}", self.choose(own=own)[0])

    def test_it_listens_where_the_mode_wants_it(self):
        """It goes through Docker Compose, which starts it again only where something changed. One of another program is left alone."""
        def bundled(before: str, **settings: str) -> str:
            own = "true --web.listen-address=0.0.0.0:9090"
            commands = f'{ADDRESSES}docker() {{ echo "{own}"; }}; id() {{ echo wheel; }}; REPO_ROOT="{SCRIPTS.parent}"; WAY=""; {self.QUESTIONS}; detect_prometheus > /dev/null; NOTES=(); echo "$BUNDLED_PROMETHEUS"'
            return self.run_part(commands, answers=self.RUNNING, before=before, **settings).splitlines()[-1]

        self.assertEqual(bundled(self.FULL), "true")
        self.assertEqual(bundled(self.FULL, D_AQUILA_BUNDLED_PROMETHEUS="false"), "false")
        self.assertEqual(bundled(self.FULL, D_AQUILA_MODE="monitor"), "true")
        self.assertEqual(bundled("D_AQUILA_MODE=monitor\nD_AQUILA_COLLECT=true\n"), "true")
        self.assertEqual(bundled("D_AQUILA_MODE=monitor\nD_AQUILA_COLLECT=true\n", D_AQUILA_MODE="full"), "true")

    def test_what_makes_no_sense_stops_it_before_anything_is_changed(self):
        for settings, reason in (
            ({"D_AQUILA_MODE": "both"}, "must be monitor or full, not both"),
            ({"D_AQUILA_LOGIN": "nobody"}, "must be admins or everyone, not nobody"),
            ({"D_AQUILA_BIND": "hub.example.org"}, "an IP address of this server (10.0.0.5, 192.168.7.9), not hub.example.org"),
            ({"D_AQUILA_BIND": "10.0.0.6"}, "an IP address of this server (10.0.0.5, 192.168.7.9), not 10.0.0.6"),
            ({"D_AQUILA_OPEN_FIREWALL": "maybe"}, "must be true or false"),
            ({"D_AQUILA_BIND": "0.0.0.0", "D_AQUILA_AUTH_MODE": "disabled"}, "may only listen on 127.0.0.1"),
            ({"way": "deploy"}, "installs nothing on the nodes (deploy)"),
            ({"way": "everything"}, "Unknown way to set up the exporters"),
            ({"typed": "\x04"}, "Nothing was changed."),
            ({"D_AQUILA_BUNDLED_PROMETHEUS": "maybe"}, "must be true, false, or auto"),
        ):
            with self.subTest(settings=settings):
                self.assertIn(reason, self.choose(fails=True, **settings)[1])

    def test_without_a_login_nobody_is_asked_who_may_come(self):
        self.assertEqual(self.choose(typed="1\n", D_AQUILA_AUTH_MODE="disabled")[0], "monitor bind=127.0.0.1 login=admins collect=false way=")

    def test_whoever_installs_it_can_sign_in(self):
        ask = f'{ADDRESSES}id() {{ echo "$GROUPS_OF_HANA"; }}; REPO_ROOT="{SCRIPTS.parent}"; choose_mode; choose_access; check_admin; tell_notes; echo "admins=$D_AQUILA_ADMIN_USERS"'

        def admins(groups: str, **settings: str) -> str:
            return self.run_part(ask, **{"SUDO_USER": "hana", "GROUPS_OF_HANA": groups, "D_AQUILA_ADMIN_USERS": "", **settings}).splitlines()[-1]

        self.assertEqual(admins("hana users"), "admins=hana")
        for groups in ("hana wheel", "hana sudo", "root"):
            self.assertEqual(admins(groups), "admins=")
        self.assertEqual(admins("hana users", D_AQUILA_ADMIN_USERS="bora"), "admins=bora")
        self.assertEqual(admins("hana users", before="D_AQUILA_MODE=monitor\nD_AQUILA_ADMIN_USERS='bora'\n"), "admins=")
        self.assertEqual(admins("hana sudo", D_AQUILA_ADMIN_GROUPS="hpc,ops"), "admins=hana")
        self.assertEqual(admins("hana ops", D_AQUILA_ADMIN_GROUPS="hpc,ops"), "admins=")
        self.assertEqual(admins("hana users", D_AQUILA_LOGIN="everyone"), "admins=")
        self.assertEqual(admins("hana users", SUDO_USER="root"), "admins=")

    def written(self, before: str = "", counts: bool = False, **settings: str) -> dict[str, str]:
        """The settings file that comes out, on a server that counts wrong passwords or does not."""
        commands = f'''{ADDRESSES}docker() {{ return 1; }}; id() {{ echo wheel; }}; findmnt() {{ echo shared; }}; is_there() {{ return 1; }}
grep() {{ if [[ "$*" == *pam_faillock* ]]; then {"true" if counts else "false"}; else command grep "$@"; fi; }}
REPO_ROOT="{SCRIPTS.parent}"; WAY=""; {self.QUESTIONS}; detect_prometheus; write_env > /dev/null; echo ----; cat "$INSTALL_DIR/.env"; echo ----'''
        text = self.run_part(commands, answers=self.RUNNING, before=before, **settings).split("----\n")[1]
        lines = [line.split("=", 1) for line in text.splitlines()]
        self.assertEqual(len(lines), len(dict(lines)), text)
        return dict(lines)

    def test_the_settings_file_of_monitoring(self):
        written = self.written(D_AQUILA_ONDEMAND_URL="https://ondemand.example.org", D_AQUILA_NODE_EXPORTER_PORT="9200")
        self.assertEqual(written, {
            "COMPOSE_FILE": "docker-compose.monitor.yml", "D_AQUILA_MODE": "monitor", "D_AQUILA_BIND": "0.0.0.0", "D_AQUILA_LOGIN": "admins",
            "D_AQUILA_COLLECT": "false", "D_AQUILA_PROMETHEUS_URL": "http://localhost:9090", "D_AQUILA_PROMETHEUS_PORT": "9090", "D_AQUILA_PROMETHEUS_BIND": "127.0.0.1",
            "D_AQUILA_BUNDLED_PROMETHEUS": "false", "D_AQUILA_COMMAND_TIMEOUT": "10", "D_AQUILA_AUTH_MODE": "pam", "D_AQUILA_AUTH_SESSION_SECONDS": "28800",
            "D_AQUILA_COOKIE_SECURE": "false", "D_AQUILA_ONDEMAND_URL": "'https://ondemand.example.org'", "D_AQUILA_NODE_EXPORTER_PORT": "'9200'",
            "D_AQUILA_TLS": "self", "D_AQUILA_TLS_PORT": "8443", "D_AQUILA_TLS_CERT": "''", "D_AQUILA_TLS_KEY": "''",
        })

    def test_servers_that_count_wrong_passwords(self):
        self.assertEqual(self.written(counts=True)["COMPOSE_FILE"], "docker-compose.monitor.yml:docker-compose.faillock.yml")
        self.assertEqual(self.written(counts=True, D_AQUILA_AUTH_MODE="disabled")["COMPOSE_FILE"], "docker-compose.monitor.yml")
        self.assertNotIn("COMPOSE_FILE", self.written(counts=True, D_AQUILA_MODE="full"))

    def test_the_way_there_and_back_loses_nothing(self):
        def text(settings: dict[str, str]) -> str:
            return "".join(f"{name}={value}\n" for name, value in settings.items())

        full = self.written(before=self.FULL)
        self.assertEqual((full["D_AQUILA_MODE"], full["D_AQUILA_HOME_DIR"], full["D_AQUILA_ENABLE_SUBMIT"], full["D_AQUILA_BIND"]), ("full", "/data/home", "true", "0.0.0.0"))
        self.assertFalse({"COMPOSE_FILE", "D_AQUILA_LOGIN", "D_AQUILA_COLLECT", "D_AQUILA_PROMETHEUS_BIND"} & set(full))
        monitor = self.written(before=text(full), D_AQUILA_MODE="monitor")
        self.assertEqual((monitor["D_AQUILA_MODE"], monitor["D_AQUILA_BIND"], monitor["D_AQUILA_HOME_DIR"]), ("monitor", "0.0.0.0", "/data/home"))
        self.assertEqual(self.written(before=text(monitor)), monitor)
        self.assertEqual(self.written(before=text(monitor), D_AQUILA_MODE="full"), full)

    def encrypted(self, before: str = "", fails: bool = False, told: bool = False, answers: dict[str, str] | None = None, first: str = "", **settings) -> dict[str, str] | str:
        """The lines about the encryption, or what was said. The two files are there when their names begin with "/there"."""
        text = self.run_part(
            f'{ADDRESSES}docker() {{ return 1; }}; {first} id() {{ return 1; }}; findmnt() {{ echo shared; }}\nREPO_ROOT="{SCRIPTS.parent}"; WAY=""; F="$INSTALL_DIR"; : > "$F/a.crt"; : > "$F/b key"\n'
            '[ "${D_AQUILA_TLS_CERT:-}" != there ] || D_AQUILA_TLS_CERT="$F/a.crt" D_AQUILA_TLS_KEY="$F/b key"; OLD_ENV="${OLD_ENV//there/$F}"\n'
            f'{self.QUESTIONS}; detect_prometheus; write_env > /dev/null; tell_notes; echo ----; sed "s#$F#there#" "$F/.env"; echo ----',
            answers=self.RUNNING | (answers or {}), before=before, fails=fails, **settings)
        if fails or told:
            return text
        rows = [line.split("=", 1) for line in text.split("----\n")[1].splitlines() if line.startswith("D_AQUILA_TLS")]
        self.assertEqual(len(rows), len(dict(rows)), text)
        return {name.removeprefix("D_AQUILA_TLS").strip("_"): value for name, value in rows}

    # What it looks like on an installation that was open to every computer before.
    OPEN = "D_AQUILA_MODE=monitor\nD_AQUILA_BIND=0.0.0.0\n"
    NOTHING = {"CERT": "''", "KEY": "''"}
    SELF = {"": "self", "PORT": "8443", **NOTHING}

    def after(self, settings: dict[str, str]) -> str:
        return self.OPEN + "".join(f"D_AQUILA_TLS{name and '_' + name}={value}\n" for name, value in settings.items())

    def test_the_encryption_is_written_down_and_kept(self):
        own, text = self.SELF, self.after
        self.assertEqual(self.encrypted(D_AQUILA_TLS="self"), own)
        self.assertEqual(self.encrypted(before=text(own)), own)
        self.assertEqual(self.encrypted(before=text(own), D_AQUILA_TLS_PORT="443"), {**own, "PORT": "443"})
        theirs = self.encrypted(before=text(own), D_AQUILA_TLS_CERT="there")
        self.assertEqual(theirs, {"": "own", "PORT": "8443", "CERT": "'there/a.crt'", "KEY": "'there/b key'"})
        self.assertEqual(self.encrypted(before=text(theirs)), theirs)
        gone = {**theirs, "CERT": "'/no/where'"}
        self.assertEqual(self.encrypted(before=text(gone)), gone)  # D-aquila has a copy. This is no reason to stop an update.
        # Whoever names one way leaves the other one, and off stays off.
        self.assertEqual(self.encrypted(before=text(theirs), D_AQUILA_TLS="self"), own)
        off = self.encrypted(before=text(theirs), D_AQUILA_TLS="off")
        self.assertEqual(off, {**own, "": "off"})
        self.assertEqual(self.encrypted(before=text(off)), off)

    def test_a_login_that_opens_to_others_is_encrypted(self):
        """Nobody has to know about it. But where people use the address without encryption already, an update leaves it to them."""
        self.assertEqual(self.encrypted(), self.SELF)
        for settings in ({"D_AQUILA_BIND": "10.0.0.5"}, {"D_AQUILA_MODE": "full"}, {"D_AQUILA_LOGIN": "everyone"}, {"D_AQUILA_COOKIE_SECURE": "false"}):
            self.assertEqual(self.encrypted(**settings), self.SELF, settings)
        # A tunnel or the program in front of it encrypts the way, or there is no password.
        without = [{"D_AQUILA_BIND": "tunnel"}, {"D_AQUILA_BIND": "::1"}, *({"D_AQUILA_COOKIE_SECURE": word} for word in ("true", "1", "Yes", "ON")), {"D_AQUILA_MODE": "full", "D_AQUILA_AUTH_MODE": "disabled"}]
        for settings in without:
            self.assertEqual(self.encrypted(**settings), {}, settings)
        self.assertEqual(self.encrypted(D_AQUILA_TLS="off"), {**self.SELF, "": "off"})

        self.assertEqual(self.encrypted(before=self.OPEN), {})
        self.assertEqual(self.encrypted(before=self.FULL), {})
        self.assertEqual(self.encrypted(before=self.OPEN, D_AQUILA_BIND="10.0.0.5", D_AQUILA_LOGIN="everyone"), {})
        # Now it opens for the first time.
        tunnel = "D_AQUILA_MODE=monitor\nD_AQUILA_BIND=127.0.0.1\n"
        self.assertEqual(self.encrypted(before=tunnel), {})
        self.assertEqual(self.encrypted(before=tunnel, D_AQUILA_BIND="all"), self.SELF)
        self.assertEqual(self.encrypted(before="D_AQUILA_MODE=monitor\n", D_AQUILA_BIND="all"), self.SELF)
        self.assertEqual(self.encrypted(before=f"{self.OPEN}D_AQUILA_COOKIE_SECURE=true\n", D_AQUILA_COOKIE_SECURE="false"), self.SELF)
        self.assertEqual(self.encrypted(before=f"{self.FULL}D_AQUILA_AUTH_MODE=disabled\n", D_AQUILA_AUTH_MODE="pam"), self.SELF)
        off = {**self.SELF, "": "off"}
        self.assertEqual(self.encrypted(before=self.after(off).replace("0.0.0.0", "127.0.0.1"), D_AQUILA_BIND="all"), off)
        # An older installer wrote the settings and got no further, so nobody ever opened D-aquila. Where it runs, only an update was cut off.
        cut_off = 'mkdir -p "$INSTALL_DIR/generated"; : > "$INSTALL_DIR/generated/new-address";'
        self.assertEqual(self.encrypted(before=self.OPEN, first=cut_off), self.SELF)
        self.assertEqual(self.encrypted(before=self.OPEN, first=f'{cut_off} docker() {{ [ "$*" = "inspect d-aquila" ]; }};'), {})
        self.assertEqual(self.encrypted(before=f"{self.after(self.SELF)}D_AQUILA_COOKIE_SECURE=true\n", first=cut_off), self.SELF)  # Somebody named both.

    def test_a_program_that_is_put_in_front_later_encrypts_instead(self):
        """It asks at the usual port. D-aquila would send it away from there."""
        before, proxy = self.after(self.SELF), {"D_AQUILA_COOKIE_SECURE": "true"}
        self.assertEqual(self.encrypted(before=before, **proxy), {**self.SELF, "": ""})
        self.assertIn("sudo D_AQUILA_BIND=127.0.0.1 bash scripts/install.sh", self.encrypted(before=before, told=True, **proxy))
        self.assertNotIn("NOTE", self.encrypted(before=before, told=True, D_AQUILA_BIND="127.0.0.1", **proxy))
        self.assertEqual(self.encrypted(before=before, D_AQUILA_TLS="self", **proxy), self.SELF)  # Somebody wants both, and that stays.
        self.assertEqual(self.encrypted(before=f"{before}D_AQUILA_COOKIE_SECURE=true\n"), self.SELF)
        gone = f"{self.after({**self.SELF, '': '', 'PORT': '9443'})}D_AQUILA_COOKIE_SECURE=true\n"
        self.assertEqual(self.encrypted(before=gone), {**self.SELF, "": "", "PORT": "9443"})
        self.assertEqual(self.encrypted(before=gone, D_AQUILA_COOKIE_SECURE="false"), {**self.SELF, "PORT": "9443"})  # Where people know it.
        theirs = self.after({"": "own", "PORT": "443", "CERT": "'/etc/ssl/a.crt'", "KEY": "'/etc/ssl/a.key'"})
        self.assertEqual(self.encrypted(before=theirs, **proxy), {**self.SELF, "": "", "PORT": "443"})
        self.assertIn("D_AQUILA_COOKIE_SECURE=false D_AQUILA_TLS_CERT=/etc/ssl/a.crt D_AQUILA_TLS_KEY=/etc/ssl/a.key bash", self.encrypted(before=theirs, told=True, D_AQUILA_BIND="127.0.0.1", **proxy))

    def test_a_port_that_another_program_has(self):
        self.assertEqual(self.encrypted(ports=(8443, 8444)), {**self.SELF, "PORT": "8445"})
        self.assertIn("Port 8443 belongs to another program, so HTTPS uses port 8445.", self.encrypted(ports=(8443, 8444), told=True))
        self.assertEqual(self.encrypted(ports=(8443,), D_AQUILA_TLS_PORT="8443"), self.SELF)  # Whoever names it knows why.
        self.assertEqual(self.encrypted(ports=(8443,), before=self.after(self.SELF)), self.SELF)  # D-aquila itself.
        self.assertEqual(self.encrypted(ports=(8443,), before=self.after({**self.SELF, "": "off"}), D_AQUILA_TLS="self"), {**self.SELF, "PORT": "8444"})
        self.assertIn("Choose one for HTTPS", self.encrypted(ports=tuple(range(8443, 8450)), fails=True))

    def test_the_port_of_a_d_aquila_whose_folder_is_gone(self):
        """It still runs, and people know its address."""
        def port(bind: str, number: int, answer: str = '{"ok":true,"prometheus_url":"http://localhost:9090"}') -> str:
            first = f'docker() {{ [[ "$*" == "inspect -f "*" d-aquila" ]] && printf "D_AQUILA_BIND={bind}\\nD_AQUILA_TLS=self\\nD_AQUILA_TLS_PORT={number}\\nPATH=/bin\\n"; }};'
            address = "localhost" if bind == "0.0.0.0" else bind
            return self.encrypted(ports=(8443, number), answers={f"https://{address}:{number}": answer}, first=first)["PORT"]

        self.assertEqual([port("0.0.0.0", 8443), port("0.0.0.0", 8444), port("10.0.0.5", 8443), port("10.0.0.5", 9443)], ["8443", "8444", "8443", "9443"])
        self.assertEqual(port("0.0.0.0", 8443, COCKPIT), "8444")  # It has none, because another program was there first.

    def test_an_encryption_that_cannot_work_stops_it_before_anything_is_changed(self):
        for settings, words in (
            ({"D_AQUILA_TLS": "maybe"}, "must be self or off, not maybe"), ({"D_AQUILA_TLS": "self", "D_AQUILA_TLS_PORT": "8000"}, "a port other than 8000"),
            ({"D_AQUILA_TLS": "self", "D_AQUILA_TLS_PORT": "99999"}, "not 99999"), ({"D_AQUILA_TLS_CERT": "/no/where"}, "there is no file /no/where"),
            ({"D_AQUILA_TLS": "own"}, "D_AQUILA_TLS_CERT must be the whole path"), ({"D_AQUILA_TLS_CERT": "/a'b"}, "without single quotes"),
            ({"D_AQUILA_TLS_CERT": "/dev/null/../null"}, "there is no file"),
        ):
            self.assertIn(words, self.encrypted(fails=True, **settings), settings)

    def test_the_encrypted_port_has_to_answer(self):
        def told(answers: dict[str, str], log: str = "", ports: tuple[int, ...] = ()) -> str:
            return self.run_part(f'docker() {{ echo "{log}" >&2; }}; BIND=0.0.0.0 TLS=self; check_encryption; echo "TLS=$TLS"; tell_notes', answers=answers, ports=ports)

        self.assertEqual(told({"https://localhost:8443": '{"ok":true,"prometheus_url":"http://localhost:9090"}'}), "TLS=self\n")
        self.assertIn("TLS=\n", told({"https://localhost:8443": COCKPIT}))  # Somebody else has the port.
        said = told({}, "ERROR:    HTTPS is off: This certificate has ended already.")
        self.assertIn("TLS=\n", said)
        self.assertIn("passwords can be read on the way. This certificate has ended already. Correct it, then start D-aquila again:", said)
        self.assertIn("sudo docker restart d-aquila", said)
        self.assertIn("docker logs --tail 50 d-aquila", told({}))

    def test_a_port_that_was_lost_to_another_program(self):
        """Starting D-aquila again would not help, and nobody has to look for a free port."""
        def told(*ports: int) -> str:
            return self.run_part('docker() { echo "HTTPS is off: Another program uses port 8443." >&2; }; BIND=0.0.0.0 TLS=self; check_encryption; echo "TLS=$TLS $TLS_FAILED"; tell_notes', ports=ports)

        said = told(8443, 8444)
        self.assertIn("TLS= port\n", said)
        self.assertIn("another program has port 8443", said)
        self.assertIn("sudo D_AQUILA_TLS_PORT=8445 bash scripts/install.sh", said)
        self.assertNotIn("docker restart", said)
        self.assertIn("sudo D_AQUILA_TLS_PORT=<port> bash scripts/install.sh", told(*range(8443, 8450)))
        self.assertIn("docker restart", told())  # It has gone since then.

    def test_what_did_not_work_is_not_advised_again(self):
        for failed in ("self", "own", "port"):
            said = self.run_part(f"{ADDRESSES}BIND=0.0.0.0 TLS_FAILED={failed}; say_how_to_open; check_public_address; tell_notes", OUTER="203.0.113.5")
            self.assertIn("Open http://192.168.7.9:8000", said)
            self.assertIn("a public address: 203.0.113.5. If", said)
            self.assertNotIn("D_AQUILA_TLS", said)

    def test_pages_that_stayed_open(self):
        def told(page: str) -> str:
            return self.run_part(f"{page}; tell_open_pages; tell_notes")

        self.assertIn("Load them again with F5", told('echo \'<html lang="ko">\' > "$INSTALL_DIR/index.html"'))
        self.assertNotIn("F5", told('echo \'<html lang="ko" data-page="">\' > "$INSTALL_DIR/index.html"'))  # It knows how to load itself again.
        self.assertNotIn("F5", told(":"))

    def test_docker_gets_what_was_written_down(self):
        """Docker Compose looks at the environment first, and there may be a word where .env has an address."""
        def started(bundled: str, **settings: str) -> list[str]:
            return self.run_part(
                'compose_cmd() { echo compose; }; compose() { echo "${COMPOSE_PROFILES:-no} $*: ${D_AQUILA_BIND-.env} ${COMPOSE_FILE-.env} ${D_AQUILA_SITE_NAME-.env}"; }\n'
                f'BUNDLED_PROMETHEUS={bundled}; start_app; echo "$D_AQUILA_BIND"', before="# by hand\nUID=7\nCOMPOSE_FILE=a.yml\nD_AQUILA_BIND=0.0.0.0\n", **settings,
            ).splitlines()[1:]

        self.assertEqual(started("true", D_AQUILA_BIND="all", COMPOSE_FILE="b.yml"), ["bundled-prometheus up -d --build: .env .env .env", "all"])
        self.assertEqual(started("false", D_AQUILA_BIND="tunnel", D_AQUILA_SITE_NAME="Lab"), ["no up -d --build d-aquila: .env .env Lab", "tunnel"])

    def test_an_older_prometheus_gets_a_file_that_it_knows(self):
        """docker-compose.override.yml may name another image. Version 2 does not start with a setting that it does not know."""
        def lines(image: str) -> int:
            return int(self.run_part(
                f'compose_cmd() {{ echo compose; }}; compose() {{ [ "$1" != config ] || printf "services:\n  prometheus:\n    image: {image}\n"; }}\n'
                f'mkdir "$INSTALL_DIR/prometheus"; cp "{SCRIPTS.parent}/prometheus/prometheus.yml" "$INSTALL_DIR/prometheus/"; BUNDLED_PROMETHEUS=true; start_app\n'
                'grep -c fallback_scrape_protocol "$INSTALL_DIR/prometheus/prometheus.yml" || true', before="D_AQUILA_MODE=full\n",
            ).splitlines()[-1])

        self.assertEqual([lines(image) for image in ("prom/prometheus:v3.17.0", "own.example/prometheus:latest")], [3, 3])
        self.assertEqual([lines(image) for image in ("prom/prometheus:v2.55.1", "own.example:5000/prom/prometheus:2.53.0")], [0, 0])

    def test_a_prometheus_that_does_not_come_up_is_told(self):
        said = self.run_part("sleep() { :; }; BUNDLED_PROMETHEUS=true; check_prometheus; tell_notes; echo complete")
        self.assertIn("sudo docker logs --tail 50 d-aquila-prometheus", said)
        self.assertIn("complete", said)
        for situation in ("BUNDLED_PROMETHEUS=false", 'BUNDLED_PROMETHEUS=true PROMETHEUS_URL="http://localhost:9090"'):
            self.assertNotIn("does not answer", self.run_part(f"{situation}; check_prometheus; tell_notes", answers=self.RUNNING if "true" in situation else {}))

    def test_a_prometheus_that_was_open_is_closed_and_said(self):
        def said(address: str, **settings: str) -> str:
            commands = f'docker() {{ echo "true --web.listen-address={address}:9090"; }}; MODE=full; COLLECT=true; detect_prometheus; tell_notes'
            return self.run_part(commands, answers=self.RUNNING, **settings)

        self.assertIn("sudo D_AQUILA_PROMETHEUS_BIND=0.0.0.0 bash scripts/install.sh", said("0.0.0.0"))
        self.assertNotIn("D_AQUILA_PROMETHEUS_BIND", said("127.0.0.1"))
        self.assertNotIn("D_AQUILA_PROMETHEUS_BIND", said("0.0.0.0", D_AQUILA_PROMETHEUS_BIND="0.0.0.0"))

    def test_the_settings_file_is_whole_after_a_power_failure(self):
        cut = 'printf "D_AQUILA_MODE=mon" > "$INSTALL_DIR/.env"; printf "D_AQUILA_MODE=full\nD_AQUILA_BIND=10.0.0.5\n" > "$INSTALL_DIR/.env.whole"; load_previous_settings; echo "$(previous D_AQUILA_BIND)"; ls -A "$INSTALL_DIR"'
        said = self.run_part(cut)
        self.assertIn("10.0.0.5", said)
        self.assertNotIn(".env.whole", said)

    def test_it_is_not_complete_before_it_answers(self):
        said = self.run_part("sleep() { :; }; check_answers; echo complete", fails=True)
        self.assertIn("docker logs --tail 50 d-aquila", said)
        self.assertIn("ERROR: D-aquila does not answer at http://localhost:8000.", said)
        self.assertNotIn("complete", said)

    def test_a_missing_prometheus_is_told_and_not_replaced(self):
        said = self.run_part('docker() { return 1; }; MODE=monitor COLLECT=false; detect_prometheus; tell_notes; echo "$BUNDLED_PROMETHEUS $PROMETHEUS_URL"')
        self.assertEqual(said.splitlines()[-1], "false http://localhost:9090")
        self.assertIn("sudo D_AQUILA_COLLECT=true bash scripts/install.sh", said)

    def test_how_to_open_it(self):
        def words(bind: str) -> str:
            return self.run_part(f'{ADDRESSES}BIND="{bind}"; say_how_to_open')

        self.assertIn("ssh -L 8000:127.0.0.1:8000 <account>@<this server>", words("127.0.0.1"))
        self.assertIn("ssh -L 8000:[::1]:8000", words("::1"))
        # An installation from the time when this was the only way learns how it opens on every address.
        self.assertIn("sudo D_AQUILA_BIND=all bash scripts/install.sh", words("127.0.0.1"))
        self.assertNotIn("D_AQUILA_BIND=all", self.run_part("BIND=127.0.0.1 D_AQUILA_AUTH_MODE=disabled; say_how_to_open"))
        self.assertNotIn("D_AQUILA_BIND=all", words("0.0.0.0"))
        self.assertRegex(words("0.0.0.0"), r"Open http://10\.0\.0\.5:8000 \(eth0\)\n.*Open http://192\.168\.7\.9:8000 \(eth1\)\n(.*\n)+.*gets another address")
        self.assertNotIn("172.17", words("0.0.0.0"))
        self.assertIn("Open http://192.168.7.9:8000 (eth1)", words("192.168.7.9"))
        self.assertNotIn("10.0.0.5", words("192.168.7.9"))
        self.assertIn("Open http://10.8.0.1:8000", words("10.8.0.1"))
        self.assertIn("Open http://[2001:db8::5]:8000", words("2001:db8::5"))

    def test_how_to_open_it_encrypted(self):
        def words(settings: str) -> str:
            return self.run_part(f'{ADDRESSES}{settings}; say_how_to_open')

        said = words("BIND=0.0.0.0 TLS=self")
        self.assertRegex(said, r"Open https://10\.0\.0\.5:8443 \(eth0\)\n.*Open https://192\.168\.7\.9:8443 \(eth1\)\n.*The browser warns, because(.*\n)+.*gets another address")
        # Only whoever had it before knows the other port.
        self.assertNotIn(":8000", said)
        self.assertIn("Whoever opens http://...:8000 is sent to the https address.", words("BIND=0.0.0.0 TLS=self OLD_ENV=x"))
        self.assertNotIn("Clusters", words("BIND=127.0.0.1 TLS=self OLD_ENV=x"))  # Nothing reaches the port any more.
        self.assertNotIn("The browser warns", words("BIND=0.0.0.0 TLS=own"))
        self.assertIn("Open https://[2001:db8::5]:9443", words("BIND=2001:db8::5 TLS=own TLS_PORT=9443"))
        # SSH encrypts by itself, so a tunnel leads to the usual port as ever, and there is no certificate to warn of.
        self.assertEqual(words("BIND=127.0.0.1 TLS=self"), words("BIND=127.0.0.1"))
        self.assertIn("sudo D_AQUILA_TLS=self bash scripts/install.sh", words("BIND=0.0.0.0"))
        for settings in ("BIND=0.0.0.0 TLS=self", "BIND=0.0.0.0 D_AQUILA_COOKIE_SECURE=true", "BIND=0.0.0.0 D_AQUILA_AUTH_MODE=disabled", "BIND=127.0.0.1"):
            self.assertNotIn("D_AQUILA_TLS=self", words(settings), settings)

    def test_how_to_open_it_behind_another_program(self):
        for bind in ("127.0.0.1", "0.0.0.0", "10.0.0.5"):
            said = self.run_part(f"{ADDRESSES}BIND={bind} D_AQUILA_COOKIE_SECURE=true; say_how_to_open")
            self.assertIn("with the https:// address of the program in front of it", said)
            for wrong in ("ssh -L", "Open http://", "D_AQUILA_BIND=all", "gets another address"):
                self.assertNotIn(wrong, said, bind)
        self.assertIn("Open https://10.0.0.5:8443", self.run_part(f"{ADDRESSES}BIND=0.0.0.0 TLS=self D_AQUILA_COOKIE_SECURE=true; say_how_to_open"))

    def test_who_may_sign_in(self):
        def words(settings: str) -> str:
            return self.run_part(f"BIND=127.0.0.1 LOGIN=admins {settings}; say_how_to_open").splitlines()[-2]

        self.assertTrue(words("MODE=monitor").endswith(": root, group wheel, group sudo"))
        self.assertTrue(words("MODE=monitor D_AQUILA_ADMIN_GROUPS=hpc,ops D_AQUILA_ADMIN_USERS=hana").endswith(": root, group wheel, group hpc, group ops, hana"))
        self.assertTrue(words("MODE=full").endswith(": root, group wheel"))


# The network card eth0 is in the zone "public" and eth1 in "trusted", which lets everything in.
FIREWALLD = """firewall-cmd() { case "$*" in
  --state) echo running ;; --get-default-zone) echo public ;; --get-zone-of-interface=eth0) echo public ;; --get-zone-of-interface=eth1) echo trusted ;;
  "--permanent --zone=trusted --get-target") echo ACCEPT ;; "--permanent --zone="*" --get-target") echo default ;;
  --list-all-zones) printf '%s\n' "$RULES" ;; *add-port*) echo "$*" >> "$STEPS"; [ -z "$REFUSES" ] ;; *) return 2 ;; esac; }
"""
TWO_ZONES = FIREWALLD.replace("--get-zone-of-interface=eth1) echo trusted", "--get-zone-of-interface=eth1) echo inside")
UFW = """ufw() { case "$1" in status) printf 'Status: active\n\nTo         Action      From\n--         ------      ----\n%s\n' "$RULES" ;; *) echo "$*" >> "$STEPS" ;; esac; }
"""
OWN_RULES = """nft() { printf '%s\n' "table inet filter {" " chain input {" "  type filter hook input priority filter; policy drop;" "  tcp dport { 22, 443$RULES } accept" " }" "}"; }
"""


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class Firewalls(Parts):
    """Whether other computers get through to D-aquila. The commands are replaced, so the firewall of this computer is left alone."""

    def reach(self, firewall: str = "", rules: str = "", failed: str = "", **settings: str) -> tuple[list[str], str]:
        """What was changed in the firewall, and all that was said. "failed" is why HTTPS could not be switched on."""
        absent = "".join(f"{name}() {{ return 1; }}; " for name in ("firewall-cmd", "ufw", "nft", "iptables"))
        commands = f'''{absent}
{ADDRESSES}{firewall}
STEPS="$D_AQUILA_INSTALL_DIR/steps"; : > "$STEPS"; choose_mode > /dev/null; choose_access; choose_encryption; [ -z "{failed}" ] || TLS_FAILED="{failed}" TLS=""; open_firewall; check_public_address; tell_notes; echo ----; cat "$STEPS"'''
        said, steps = self.run_part(commands, RULES=rules, **{"REFUSES": "", "D_AQUILA_MODE": "monitor", **settings}).split("----\n")
        return steps.splitlines(), said

    # The usual port, and the one for HTTPS, which a new installation switches on by itself.
    USUAL = ["--permanent --zone=public --add-port=8000/tcp", "--zone=public --add-port=8000/tcp"]
    HTTPS = ["--permanent --zone=public --add-port=8443/tcp", "--zone=public --add-port=8443/tcp"]
    BEFORE = "D_AQUILA_MODE=monitor\nD_AQUILA_BIND=0.0.0.0\n"

    def test_a_new_installation_opens_the_ports(self):
        steps, said = self.reach(FIREWALLD, FIREWALL.format("(default, active)", "eth0", "443/tcp"))
        self.assertEqual(steps, self.USUAL + self.HTTPS)
        self.assertIn("opened port 8000 and port 8443 in the firewall of this server (firewalld, zone public), so that other computers", said)
        self.assertIn("(firewalld, zone public)에서 8000, 8443 포트를 열었습니다.", said)
        for port in ("8000", "8443"):
            self.assertIn(f"sudo firewall-cmd --permanent --zone=public --remove-port={port}/tcp && sudo firewall-cmd --zone=public --remove-port={port}/tcp", said)
        self.assertEqual((said.count("NOTE:"), said.count("참고:")), (1, 1))
        steps, said = self.reach(UFW, "22/tcp     ALLOW       Anywhere")
        self.assertEqual(steps, ["allow 8000/tcp", "allow 8443/tcp"])
        self.assertIn("the firewall of this server (ufw), so", said)
        self.assertIn("sudo ufw delete allow 8000/tcp", said)
        steps, said = self.reach(FIREWALLD, D_AQUILA_TLS="off")
        self.assertEqual(steps, self.USUAL)
        self.assertIn("opened port 8000 in the firewall", said)

    def test_only_what_is_needed_is_opened(self):
        nothing = ([], "")
        self.assertEqual(self.reach(), nothing)
        self.assertEqual(self.reach(FIREWALLD, D_AQUILA_BIND="192.168.7.9"), nothing)  # Its zone lets everything in.
        self.assertEqual(self.reach(FIREWALLD, D_AQUILA_BIND="10.0.0.5")[0], self.USUAL + self.HTTPS)
        for firewall in (FIREWALLD, UFW, OWN_RULES):
            self.assertEqual(self.reach(firewall, D_AQUILA_BIND="tunnel"), nothing)
            self.assertEqual(self.reach(firewall, D_AQUILA_COOKIE_SECURE="true"), nothing)  # A proxy is in front of it.
        self.assertEqual(self.reach(FIREWALLD, FIREWALL.format("(active)", "eth0", "443/tcp 8000/tcp 8443/tcp")), nothing)
        self.assertEqual(self.reach(FIREWALLD, FIREWALL.format("(active)", "eth0", "8000-8010/tcp"))[0], self.HTTPS)
        self.assertEqual(self.reach(UFW, "8000/tcp   ALLOW IN    Anywhere\n8000/tcp (v6)   ALLOW IN    Anywhere (v6)")[0], ["allow 8443/tcp"])
        self.assertEqual(self.reach(FIREWALLD, FIREWALL.format("(active)", "eth0", "18000/tcp 80/tcp"))[0], self.USUAL + self.HTTPS)

    def test_a_port_that_only_some_computers_reach(self):
        """Nobody else gets in, neither there nor at the port for HTTPS."""
        only_some = FIREWALL.format("(active)", "eth0", "") + '\n\trule family="ipv4" source address="192.0.2.0/24" port port="8000" protocol="tcp" accept'
        for firewall, rules, open_it, steps in (
            (FIREWALLD, only_some, "sudo firewall-cmd --permanent --zone=public --add-port=8443/tcp", self.HTTPS),
            (UFW, "8000/tcp   ALLOW       192.0.2.0/24", "sudo ufw allow 8443/tcp", ["allow 8443/tcp"]),
            (UFW, "8000/tcp   DENY        Anywhere", "sudo ufw allow 8443/tcp", ["allow 8443/tcp"]),
        ):
            self.assertEqual(self.reach(firewall, rules, D_AQUILA_TLS="off"), ([], ""))
            changed, said = self.reach(firewall, rules)
            self.assertEqual(changed, [])
            self.assertIn("keeps other computers away from port 8443.", said)
            self.assertIn(open_it, said)
            self.assertIn("give port 8443 the same rule instead.", said)
            self.assertIn("8443 포트에도 같은 규칙을 만드세요.", said)
            self.assertIn("the same rule", self.reach(firewall, rules, before=f"{self.BEFORE}D_AQUILA_TLS=self\nD_AQUILA_TLS_PORT=8443\n")[1])
            changed, said = self.reach(firewall, rules, D_AQUILA_OPEN_FIREWALL="true")
            self.assertEqual(changed, steps)
            self.assertNotIn("the same rule", said)

    def test_a_port_that_is_open_on_one_side_only(self):
        """On a server with an inner and an outer network. ufw writes the network card or the address behind the port or before it."""
        for rule in ("8000/tcp on eth1           ALLOW       Anywhere", "192.168.7.9 8000/tcp       ALLOW       Anywhere", "8000/tcp                   DENY        203.0.113.0/24\n8000/tcp                   ALLOW       Anywhere"):
            changed, said = self.reach(UFW, rule)
            self.assertEqual(changed, [], rule)
            self.assertIn("give port 8443 the same rule instead.", said)
        both = "\n\n".join((FIREWALL.format("(active)", "eth0", ""), FIREWALL.format("(active)", "eth1", "8000/tcp").replace("public", "inside", 1)))
        inside = [step.replace("public", "inside") for step in self.HTTPS]
        # Switched on where people use D-aquila already: only there where they come in.
        changed, said = self.reach(TWO_ZONES, both, before=self.BEFORE, D_AQUILA_TLS="self")
        self.assertEqual(changed, inside)
        self.assertIn("(firewalld, zone public) keeps other computers away from port 8000 and port 8443.", said)
        self.assertNotIn("the same rule", said)
        self.assertEqual(self.reach(UFW, "22/tcp     ALLOW       Anywhere", before=self.BEFORE, D_AQUILA_TLS="self")[0], [])
        # Now it opens to others for the first time.
        self.assertEqual(self.reach(TWO_ZONES, both)[0], self.USUAL + inside + self.HTTPS)

    def test_an_update_opens_nothing_and_says_how(self):
        for firewall, command in ((FIREWALLD, "sudo firewall-cmd --permanent --zone=public --add-port=8000/tcp"), (UFW, "sudo ufw allow 8000/tcp")):
            steps, said = self.reach(firewall, before=self.BEFORE)
            self.assertEqual(steps, [])
            self.assertIn(command, said)
            self.assertIn("keeps other computers away", said)
            self.assertEqual(self.reach(firewall, before=self.BEFORE, D_AQUILA_OPEN_FIREWALL="true")[0], self.USUAL if firewall == FIREWALLD else ["allow 8000/tcp"])
        # The installation before this one was cut off, for example because an image could not be loaded.
        cut_off = 'mkdir -p "$INSTALL_DIR/generated"; : > "$INSTALL_DIR/generated/new-address"'
        self.assertEqual(self.reach(f"{FIREWALLD}{cut_off}", before=self.BEFORE)[0], self.USUAL)
        # From now on with an address. That was chosen in this run.
        self.assertEqual(self.reach(FIREWALLD, before="D_AQUILA_MODE=monitor\nD_AQUILA_BIND=127.0.0.1\n", D_AQUILA_BIND="all")[0], self.USUAL + self.HTTPS)

    def test_the_second_port_for_the_encryption(self):
        self.assertEqual(self.reach(UFW, D_AQUILA_TLS="self", D_AQUILA_TLS_PORT="443")[0], ["allow 8000/tcp", "allow 443/tcp"])
        self.assertIn("open TCP port 8443 where", self.reach(OWN_RULES, ", 8000", D_AQUILA_TLS="self")[1])
        # Switched on later: only its own port. An update after that opens nothing.
        rules = FIREWALL.format("(active)", "eth0", "8000/tcp")
        self.assertEqual(self.reach(FIREWALLD, rules, before=self.BEFORE, D_AQUILA_TLS="self")[0], self.HTTPS)
        self.assertEqual(self.reach(FIREWALLD, rules, before=self.BEFORE + "D_AQUILA_TLS=off\nD_AQUILA_TLS_PORT=8443\n", D_AQUILA_TLS="self")[0], self.HTTPS)
        before = self.BEFORE + "D_AQUILA_TLS=self\nD_AQUILA_TLS_PORT=8443\n"
        steps, said = self.reach(FIREWALLD, rules, before=before)
        self.assertEqual(steps, [])
        self.assertIn("away from port 8443", said)
        self.assertNotIn("the same rule", said)
        self.assertEqual(self.reach(FIREWALLD, rules, before=before, D_AQUILA_TLS_PORT="443")[0], [step.replace("8443", "443") for step in self.HTTPS])
        self.assertEqual(self.reach(FIREWALLD, rules, D_AQUILA_TLS="self", D_AQUILA_BIND="tunnel"), ([], ""))

    def test_an_encryption_that_comes_on_later(self):
        """As soon as the certificate is right, everybody is sent to the port for HTTPS. But that of another program is none of our business."""
        for failed in ("self", "own"):
            self.assertEqual(self.reach(FIREWALLD, failed=failed)[0], self.USUAL + self.HTTPS)
        steps, said = self.reach(FIREWALLD, failed="port")
        self.assertEqual(steps, self.USUAL)
        self.assertNotIn("8443", said)

    def test_somebody_else_looks_after_the_firewall(self):
        steps, said = self.reach(FIREWALLD, D_AQUILA_OPEN_FIREWALL="false")
        self.assertEqual(steps, [])
        self.assertIn("keeps other computers away from port 8000 and port 8443.", said)
        self.assertIn("sudo firewall-cmd --permanent --zone=public --add-port=8000/tcp", said)
        steps, said = self.reach(OWN_RULES)
        self.assertEqual(steps, [])
        self.assertIn("open TCP port 8000 and port 8443 where", said)
        self.assertEqual(self.reach(OWN_RULES, ", 8000, 8443"), ([], ""))

    def test_without_a_login_the_port_stays_closed(self):
        steps, said = self.reach(FIREWALLD, D_AQUILA_MODE="full", D_AQUILA_AUTH_MODE="disabled")
        self.assertEqual(steps, [])
        self.assertIn("keeps other computers away", said)

    def test_a_firewall_that_refuses_is_told(self):
        said = self.reach(FIREWALLD, REFUSES="yes")[1]
        self.assertIn("keeps other computers away", said)
        self.assertNotIn("was opened", said)

    def test_an_address_on_the_internet_is_pointed_out_once(self):
        said = self.reach(OUTER="203.0.113.5")[1]
        self.assertIn("a public address: 203.0.113.5. If", said)
        self.assertNotIn("without encryption", said)
        self.assertNotIn("D_AQUILA_TLS", said)
        said = self.reach(OUTER="203.0.113.5", D_AQUILA_TLS="off")[1]
        self.assertIn("passwords travel without encryption", said)
        self.assertIn("sudo D_AQUILA_TLS=self", said)
        self.assertEqual(self.reach(OUTER="203.0.113.5", D_AQUILA_BIND="192.168.7.9")[1], "")
        self.assertEqual(self.reach(OUTER="203.0.113.5", before=self.BEFORE)[1], "")


# ssh passes on whatever it can read. The first question to a server is really asked, with the commands of NODE.
SSH = r"""#!/bin/bash
here="$(dirname "$0")"
cat >/dev/null
for word in "$@"; do case "$word" in root@*) node="${word#root@}" ;; esac; done
command="${*: -1}"
echo "$node ${command//$'\n'/ }" >> "$here/reached"
if [ -d "$here/busy" ]; then touch "$here/busy/$node"; ls "$here/busy" | wc -l >> "$here/at_once"; sleep 0.3; rm "$here/busy/$node"; fi
case "$command" in
  *"uname -m"*)
    [[ " $LOCKED " != *" $node "* ]] || { echo "Permission denied (publickey)." >&2; exit 255; }
    [ "$node" != "$HANGS" ] || exec sleep 1000
    NODE="$node" PATH="$here/node:$PATH" sh -c "$command" ;;
  *"bash -s") [[ " $BROKEN " != *" $node "* ]] || { echo "no systemd here"; exit 3; } ;;
esac
"""
NODE = {
    "uname": '[ "$1" = -m ] && echo "$MACHINE"', "findmnt": '[ "$NODE" = n2 ] && echo overlay || echo xfs', "nvidia-smi": '[ "$NODE" = own-gpu ] && echo "GPU 0: made up"',
}
# What answers on the nodes, and GitHub.
CURL = r"""#!/bin/bash
echo "$*" >> "$(dirname "$0")/asked"
case "$*" in
  *github.com*) [ -z "$NO_INTERNET" ] || exit 28; while [ "$1" != -o ]; do shift; done; echo archive > "$2" ;;
  *"//$CLOSED:"*) exit "${CLOSED_HOW:-7}" ;;
  *"//$SLOW:"*) [ "$(grep -c "//$SLOW:" "$(dirname "$0")/asked")" -gt 9 ] || exit 7 ;;
esac
"""
SCONTROL = r"""#!/bin/bash
echo "NodeName=n1 Gres=(null) CfgTRES=cpu=4"
echo "NodeName=n2 Gres=(null) CfgTRES=cpu=4"
echo "NodeName=gpu1 Gres=gpu:h100:8 CfgTRES=cpu=4,gres/gpu=8"
"""


class Package(Parts):
    """What goes to a server without internet, and what becomes of it there."""

    # Docker and GitHub are played. SUMS spoils what one of the files should be.
    PLAYED = r"""
REPO_ROOT="$INSTALL_DIR/repo"; mkdir -p "$REPO_ROOT/scripts" "$REPO_ROOT/generated" "$INSTALL_DIR/there"
printf 'NODE_EXPORTER_VERSION="${D_AQUILA_NODE_EXPORTER_VERSION:-9.8.7}"\n' > "$REPO_ROOT/scripts/setup-exporters.sh"
echo '    image: prom/prometheus:made-up' > "$REPO_ROOT/docker-compose.yml"
docker() { case "$1" in save) echo images ;; esac; }
curl() {
  local from="" to=""
  while [ $# -gt 0 ]; do case "$1" in https:*) from="$1" ;; -o) to="$2"; shift ;; esac; shift; done
  case "$from" in
    */v9.8.7/sha256sums.txt) (cd "$(dirname "$to")" && sha256sum *.tar.gz | sed "s/^./${SUMS:-&}/"; echo "0000  node_exporter-9.8.7.darwin-amd64.tar.gz") > "$to" ;;
    */v9.8.7/*) echo "program ${from##*/}" > "$to" ;;
    *) return 22 ;;
  esac
}
cd "$INSTALL_DIR"
"""

    def test_the_program_that_measures_comes_along(self):
        said = self.run_part(self.PLAYED + r"""
pack "$INSTALL_DIR/package.tar" >/dev/null; tar -xf package.tar -C there; (cd there/d-aquila && ls exporters && ls | xargs)
REPO_ROOT="$INSTALL_DIR/there/d-aquila"; OFFLINE=yes; load_images; stat -c %a "$ROOT_ONLY"; cat "$ROOT_ONLY"/exporters/downloads/*
""")
        names = [f"node_exporter-9.8.7.linux-{arch}.tar.gz" for arch in ("amd64", "arm64")]
        self.assertEqual(said.splitlines()[:3], [*names, "VERSION docker-compose.yml exporters images.tar.gz scripts"], said)
        self.assertEqual(said.splitlines()[-3:], ["700", *(f"program {name}" for name in names)])

    def test_a_damaged_one_is_not_packed(self):
        said = self.run_part(self.PLAYED + 'pack "$INSTALL_DIR/package.tar"', fails=True, SUMS="x")
        self.assertIn("arrived damaged", said)
        self.assertNotIn("Ready", said)

    def test_it_is_the_version_that_would_be_installed(self):
        said = self.run_part(self.PLAYED.replace('printf \'NODE_EXPORTER_VERSION="${D_AQUILA_NODE_EXPORTER_VERSION:-9.8.7}"\\n\' >', f"cat {SCRIPTS / 'setup-exporters.sh'} >") + "curl() { echo \"$*\"; return 1; }; pack_exporters \"$INSTALL_DIR/x\" || true")
        self.assertRegex(said, r"download/v\d+\.\d+\.\d+/node_exporter-\d")


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class Exporters(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.reports = self.folder / "generated" / "exporters"
        self.kept = self.folder / "root" / "exporters"  # Where D-aquila itself cannot write.
        self.install("scontrol", SCONTROL)
        self.install("ssh", SSH)
        (self.folder / "node").mkdir()
        for name, program in NODE.items():
            self.install(f"node/{name}", f"#!/bin/bash\n{program}\n")
        self.install("curl", CURL)
        self.install("getent", '#!/bin/bash\n[ "$2" != "$NAMELESS" ]\n')

    def install(self, name: str, program: str) -> None:
        (self.folder / name).write_text(program, encoding="utf-8")
        (self.folder / name).chmod(0o755)

    def run_mode(self, *words: str, fails: bool = False, **settings: str) -> str:
        done = subprocess.run(
            ["bash", str(SCRIPTS / "setup-exporters.sh"), *words], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=30,
            env={"PATH": f"{self.folder}:/usr/bin:/bin", "D_AQUILA_GENERATED_DIR": str(self.folder / "generated"), "D_AQUILA_ROOT_DIR": str(self.folder / "root"), "D_AQUILA_EXPORTER_PAUSE": "0", **settings},
        )
        self.assertEqual(done.returncode, int(fails), done.stdout + done.stderr)
        self.assertEqual("" if fails else done.stderr, "")
        return done.stdout + done.stderr

    def results(self) -> list[str]:
        return (self.reports / "deploy-results.txt").read_text(encoding="utf-8").splitlines()

    def lines(self, name: str) -> list[str]:
        return (self.folder / name).read_text(encoding="utf-8").splitlines()

    def test_what_the_installer_was_told_about_the_disks_counts_for_every_server(self):
        installed = self.folder / "installed"
        installed.mkdir()
        off = "D_AQUILA_MODE=full\nD_AQUILA_WATCH_DISKS='false'\n"
        for written, said, passed in (("D_AQUILA_MODE=full\n", {}, "true"), (off, {}, "false"), (off, {"D_AQUILA_WATCH_DISKS": "yes"}, "true"), (off.replace("false", "on"), {}, "true"), ("", {"D_AQUILA_WATCH_DISKS": "no"}, "false")):
            (installed / ".env").write_text(written, encoding="utf-8")
            (self.folder / "reached").unlink(missing_ok=True)
            self.run_mode("deploy", "oss1", D_AQUILA_INSTALL_DIR=str(installed), MACHINE="x86_64", **said)
            self.assertEqual(set(re.findall(r"D_AQUILA_WATCH_DISKS='(\w*)'", "\n".join(self.lines("reached")))), {passed}, (written, said))

    def test_a_closed_way_to_the_internet_is_tried_once(self):
        """Where a firewall swallows the question it takes a while until curl gives up, and there can be hundreds of nodes."""
        self.run_mode("deploy", NO_INTERNET="yes", MACHINE="x86_64")
        asked = [line for line in self.lines("asked") if "github.com" in line]
        self.assertEqual(len(asked), 1, asked)
        self.assertIn("--connect-timeout 10 --max-time 300", asked[0])

    @unittest.skipIf(os.name == "nt", "needs the modes of Linux")
    def test_prometheus_can_read_the_lists_wherever_new_files_are_private(self):
        before = os.umask(0o077)
        try:
            self.run_mode("plan")
        finally:
            os.umask(before)
        lists = self.folder / "generated" / "prometheus" / "file_sd"
        self.assertEqual({path.name: oct(path.stat().st_mode & 0o777) for path in [lists, *lists.iterdir()]}, {
            "file_sd": "0o755", "node-exporter.json": "0o644", "dcgm-exporter.json": "0o644", "ipmi-exporter.json": "0o644",
        })

    def test_every_node_is_served(self):
        said = self.run_mode("deploy")
        self.assertEqual(self.results(), ["node-exporter gpu1 OK", "node-exporter n1 OK", "node-exporter n2 OK", "dcgm-exporter gpu1 OK"])
        self.assertIn("forget the exporter at their next start: n2.", said)
        self.assertIn("inside the image", said)

    def test_another_port_is_said_once(self):
        """An update asked every node on the usual port again. Nobody answers there, and all graphs of the nodes end."""
        lists, installed = self.folder / "generated" / "prometheus" / "file_sd", {"D_AQUILA_INSTALL_DIR": str(self.folder)}

        def ports(**settings):
            self.run_mode("plan", **installed, **settings)
            return [set(re.findall(r":(\d+)\"", (lists / f"{job}.json").read_text(encoding="utf-8"))) for job in ("node-exporter", "dcgm-exporter")]

        self.assertEqual(ports(), [{"9100"}, {"9400"}])
        self.assertEqual(ports(D_AQUILA_NODE_EXPORTER_PORT="9200", D_AQUILA_DCGM_EXPORTER_PORT="9500"), [{"9200"}, {"9500"}])
        self.assertEqual(ports(), [{"9200"}, {"9500"}])  # An older version did not write it into the settings.
        self.run_mode("deploy", "oss1", **installed)
        self.assertIn("NODE_EXPORTER_PORT='9200'", "\n".join(self.lines("reached")))
        # Servers that somebody added with another port say nothing about the nodes.
        (lists / "node-exporter.json").write_text(json.dumps([{"labels": {"job": "node-exporter"}, "targets": ["n1:9100", "nas1:9200", "nas2:9200"]}], indent=2), encoding="utf-8")
        self.assertEqual(ports(), [{"9100"}, {"9500"}])
        # And the nodes keep theirs, however many others there are, and also where the list holds an address for a node.
        by_address = {"labels": {"job": "node-exporter", "instance": "N1:9200"}, "targets": ["10.0.0.1:9200"]}
        (lists / "node-exporter.json").write_text(json.dumps([{"labels": {"job": "node-exporter"}, "targets": ["gpu1:9200", "gpun1:9100", "nas1:9100", "nas2:9100", "nas3:9100"]}, by_address], indent=2), encoding="utf-8")
        self.assertEqual(ports(), [{"9200"}, {"9500"}])
        (self.folder / ".env").write_text("D_AQUILA_NODE_EXPORTER_PORT='9300'\n", encoding="utf-8")
        self.assertEqual(ports(), [{"9300"}, {"9500"}])
        self.assertEqual(ports(D_AQUILA_NODE_EXPORTER_PORT="9100"), [{"9100"}, {"9500"}])

    def test_an_update_while_slurm_is_away(self):
        """Only this server was left on the list then, and no disk and no temperature of a node was watched until Slurm answered again."""
        lists = self.folder / "generated" / "prometheus" / "file_sd"
        listed = lambda: [re.findall(r"\"([^\"]+):\d+\"", (lists / f"{job}.json").read_text(encoding="utf-8")) for job in ("node-exporter", "dcgm-exporter")]
        self.install("scontrol", "#!/bin/bash\nexit 1\n")
        self.run_mode("plan")
        self.assertEqual(listed(), [["localhost"], []])  # Nobody knows the nodes yet.
        self.install("scontrol", SCONTROL)
        self.run_mode("plan")
        self.assertEqual(listed(), [["gpu1", "n1", "n2"], ["gpu1"]])
        self.install("scontrol", "#!/bin/bash\nexit 1\n")
        self.assertIn("stay on the lists", self.run_mode("plan"))
        self.assertEqual(listed(), [["gpu1", "n1", "n2"], ["gpu1"]])

    def test_only_the_servers_that_were_named(self):
        self.run_mode("plan")
        lists = sorted((self.folder / "generated" / "prometheus" / "file_sd").iterdir())
        for path in lists:
            path.write_text("[]", encoding="utf-8")
        said = self.run_mode("deploy", "oss1", "n1", "own-gpu", "oss1")
        self.assertEqual(self.results(), ["node-exporter n1 OK", "node-exporter oss1 OK", "node-exporter own-gpu OK", "dcgm-exporter own-gpu OK"])
        self.assertEqual({line.split()[0] for line in self.lines("reached")}, {"n1", "oss1", "own-gpu"})
        self.assertEqual([path.read_text(encoding="utf-8") for path in lists], ["[]"] * 3)
        self.assertIn("the values of these servers arrive within a minute: n1 oss1 own-gpu.", said)

    def test_what_d_aquila_asks_already_needs_no_hint(self):
        self.run_mode("plan")
        self.assertNotIn("NOTE", self.run_mode("deploy", "N1"))

    def test_another_prometheus_has_to_know_the_new_server(self):
        self.assertIn("Prometheus that you use: oss1:9100", self.run_mode("deploy", "oss1"))

    def test_what_did_not_work_is_told(self):
        said = self.run_mode("deploy", "oss1", "oss2", fails=True, LOCKED="oss1", CLOSED="oss2")
        self.assertEqual(self.results(), ["ssh oss1 FAILED", "node-exporter oss2 UNREACHABLE"])
        self.assertIn("ssh-copy-id root@oss1", said)
        self.assertRegex(said, r"\[[12]/2\] oss1 FAILED: Permission denied \(publickey\)\.")  # Both go side by side, and either may be first.
        self.assertNotIn("/etc/hosts", said)
        self.assertIn("gets no answer from: oss2:9100.", said)
        self.assertRegex(said, r"\[1/1\] oss2 UNREACHABLE\n")  # All went well on it. What it said last is no reason.
        said = self.run_mode("deploy", "oss1", fails=True, LOCKED="oss1", NAMELESS="oss1")
        self.assertIn("does not know the address of: oss1. Write it into /etc/hosts", said)
        self.assertNotIn("ssh-copy-id", said)
        # The installer goes on without the nodes that are switched off.
        self.run_mode("deploy", LOCKED="n1", CLOSED="n2")
        self.assertEqual(self.results(), ["node-exporter gpu1 OK", "ssh n1 FAILED", "node-exporter n2 UNREACHABLE", "dcgm-exporter gpu1 OK"])

    def test_a_slow_server_gets_the_time_to_start_the_exporter(self):
        self.run_mode("deploy", "oss1", SLOW="oss1")
        self.assertEqual(self.results(), ["node-exporter oss1 OK"])
        for how, tries in (("7", 12), ("28", 6)):  # Refused at once, or swallowed for three seconds each time.
            (self.folder / "asked").unlink()
            self.run_mode("deploy", "oss1", fails=True, CLOSED="oss1", CLOSED_HOW=how)
            self.assertEqual(sum("//oss1:" in line for line in self.lines("asked")), tries, how)

    def test_only_names_are_accepted(self):
        for words, reason in (
            (("deploy", "oss1;reboot"), "no name of a server"), (("deploy", "-oProxyCommand=x"), "no name of a server"), (("plan", "oss1"), "Only \"deploy\""), (("deploy", "gpu[1-x]"), "no name of a server"),
            (("deploy", "gpu[5-2]"), "no range of servers"), (("deploy", "gpu[1-5000]"), "too many servers"), (("deploy", "r[1-999]n[1-999]"), "too many servers"), (("deploy", "a,,b"), "no name of a server"), (("deploy", "--again"), "no list of the last time"),
        ):
            self.assertIn(reason, self.run_mode(*words, fails=True), words)
        self.assertFalse((self.folder / "reached").exists())

    def test_many_servers_in_one_word(self):
        said = self.run_mode("deploy", "gpu[08-10,12]", "nas1,r[1-2]n[1-2].lab")
        self.assertEqual([line.split()[1] for line in self.results()], ["gpu08", "gpu09", "gpu10", "gpu12", "nas1", "r1n1.lab", "r1n2.lab", "r2n1.lab", "r2n2.lab"])
        self.assertIn("node-exporter OK, 9: gpu[08-10,12] nas1 r1n[1-2].lab r2n[1-2].lab\n", said)

    def test_a_server_that_hangs_holds_up_nobody(self):
        """A login that waited for a storage that was away waited for ever, and all servers after it had no exporter."""
        said = self.run_mode("deploy", "n1", "n2", "oss1", fails=True, HANGS="n1", D_AQUILA_EXPORTER_LOGIN_SECONDS="2")
        self.assertEqual(self.results(), ["ssh n1 TIMEOUT", "node-exporter n2 OK", "node-exporter oss1 OK"])
        self.assertIn("did not finish in time and were left alone: n1.", said)
        self.assertNotIn("ssh-copy-id", said)

    def test_a_name_server_that_is_away_holds_up_nobody(self):
        """The addresses of all that did not answer were looked for one after the other, for minutes, before the first installation began."""
        self.install("getent", "#!/bin/bash\nexec sleep 1000\n")
        said = self.run_mode("deploy", "n[1-4]", "oss1", fails=True, LOCKED="n1 n2 n3 n4")
        self.assertEqual(self.results(), [*(f"ssh n{number} NAMELESS" for number in range(1, 5)), "node-exporter oss1 OK"])
        self.assertIn("does not know the address of: n[1-4].", said)

    def quick_waits(self, more: str = "") -> str:
        """The script waits a hundredth of a second where it would wait a second, and does something else before."""
        (self.folder / "played.sh").write_text(f"""read() {{
  if [[ "$*" == "-r -t 1 "* ]]; then {more or ":"}; shift 3; builtin read -r -t 0.01 "$@"; else builtin read "$@"; fi
}}
""", encoding="utf-8")
        return str(self.folder / "played.sh")

    def test_a_clock_that_is_put_right_loses_nobody(self):
        """An hour more on the clock, as a new server gets it, and all that were still at work counted as failed."""
        patience = {f"D_AQUILA_EXPORTER_{name}": "2500" for name in ("LOGIN_SECONDS", "SECONDS")}
        said = self.run_mode("deploy", "n[1-3]", BASH_ENV=self.quick_waits("SECONDS=$((SECONDS + 3600))"), **patience)
        self.assertEqual(self.results(), [f"node-exporter n{number} OK" for number in range(1, 4)], said)

    def test_an_answer_that_comes_in_two_pieces_is_whole(self):
        """Somebody waited for it a second at a time, and lost what had come of the line when a second was over. The server counted as failed."""
        slow = self.quick_waits()
        with open(slow, "a", encoding="utf-8") as stream:
            stream.write('echo() { if [[ "$*" == n1?OK ]]; then printf %s "${1:0:3}"; sleep 0.3; printf "%s\\n" "${1:3}"; else builtin echo "$@"; fi; }\n')
        patience = {f"D_AQUILA_EXPORTER_{name}": "2500" for name in ("LOGIN_SECONDS", "SECONDS")}
        self.run_mode("deploy", "n1", BASH_ENV=slow, **patience)
        self.assertEqual(self.results(), ["node-exporter n1 OK"])

    def test_one_that_never_tells_is_given_up(self):
        self.install("timeout", "#!/bin/bash\nkill -9 $PPID\n")
        self.run_mode("deploy", "n[1-3]", fails=True, BASH_ENV=self.quick_waits(), D_AQUILA_EXPORTER_LOGIN_SECONDS="1")
        self.assertEqual(self.results(), [f"ssh n{number} FAILED" for number in range(1, 4)])

    def test_so_many_at_once_and_never_more(self):
        (self.folder / "busy").mkdir()
        self.run_mode("deploy", "n[1-12]", D_AQUILA_EXPORTER_AT_ONCE="4")
        at_once = [int(line) for line in self.lines("at_once")]
        self.assertLessEqual(max(at_once), 4)
        self.assertGreater(max(at_once), 1)
        self.assertEqual(self.results(), sorted(f"node-exporter n{number} OK" for number in range(1, 13)))

    def test_a_result_that_comes_while_the_second_is_over_is_read_whole(self):
        """Bash reads a pipe letter by letter. A server that went well was then listed as one that had failed."""
        function = re.search(r"^one_is_done\(\) \{\n.*?^\}\n", (SCRIPTS / "setup-exporters.sh").read_text(encoding="utf-8"), re.S | re.M)[0]
        for first, rest in (("n", "1=OK"), ("n1=", "OK"), ("n1", "=OK")):
            done = subprocess.run(["bash", "-euo", "pipefail"], input=function + f"""
                log() {{ :; }}
                mkfifo {self.folder}/bell
                exec {{BELL}}<>{self.folder}/bell
                rm {self.folder}/bell
                declare -A went=()
                step=look seconds=5 total=1 running=1 over=0
                {{ printf '{first}' >&"$BELL"; sleep 1.5; printf '{rest}\\n' >&"$BELL"; }} &
                one_is_done
                echo "${{!went[@]}}: ${{went[@]}}, $running"
                """, capture_output=True, encoding="utf-8", timeout=30)
            self.assertEqual((done.stdout, done.stderr), ("look n1: OK, 0\n", ""))

    def test_once_more_only_where_it_did_not_work(self):
        said = self.run_mode("deploy", "n[1-9]", "oss1", fails=True, LOCKED="n2 n3", BROKEN="n5", CLOSED="oss1")
        self.assertIn("node-exporter FAILED, 1: n5\n", said)
        self.assertIn("n5 FAILED: no systemd here", said)
        self.assertIn("sudo bash scripts/setup-exporters.sh deploy --again", said)
        self.assertIn("no systemd here", (self.reports / "deploy-logs" / "n5.log").read_text(encoding="utf-8"))
        (self.folder / "reached").unlink()
        self.run_mode("deploy", "--again", fails=True, LOCKED="n2")
        self.assertEqual({line.split()[0] for line in self.lines("reached")}, {"n2", "n3", "n5", "oss1"})
        self.assertEqual([line for line in self.results() if not line.endswith(" OK")], ["ssh n2 FAILED"])
        self.run_mode("deploy", "--again")
        self.assertIn("everything worked", self.run_mode("deploy", "--again"))

    def test_trying_one_by_name_does_not_forget_the_others(self):
        """It then said that all was well, and two servers had never been served."""
        self.run_mode("deploy", "n[1-9]", "own-gpu", fails=True, LOCKED="n2 n3", CLOSED="own-gpu")
        said = self.run_mode("deploy", "n2", "nas1")  # It worked on these, so nothing is wrong with this run.
        self.assertNotIn("n3", said)
        self.assertEqual(self.results(), [
            "node-exporter n1 OK", "node-exporter n2 OK", "ssh n3 FAILED", *(f"node-exporter n{number} OK" for number in range(4, 10)), "node-exporter nas1 OK",
            "node-exporter own-gpu UNREACHABLE", "dcgm-exporter own-gpu UNREACHABLE",
        ])
        (self.folder / "reached").unlink()
        self.run_mode("deploy", "--again")
        self.assertEqual({line.split()[0] for line in self.lines("reached")}, {"n3", "own-gpu"})
        self.assertIn("everything worked", self.run_mode("deploy", "--again"))
        self.run_mode("deploy")  # All nodes: the list begins anew.
        self.assertEqual(self.results(), ["node-exporter gpu1 OK", "node-exporter n1 OK", "node-exporter n2 OK", "dcgm-exporter gpu1 OK"])

    def test_a_question_that_nobody_sees_is_never_asked(self):
        """Also not where somebody has options of his own."""
        self.install("ssh", SSH.replace("cat >/dev/null\n", 'cat >/dev/null\necho "$*" | head -n 1 >> "$here/options"\n', 1))
        self.run_mode("deploy", "oss1", D_AQUILA_EXPORTER_SSH_OPTS="-o BatchMode=no -p 2222")
        self.assertTrue(all(line.startswith("-o BatchMode=yes -o BatchMode=no -p 2222 -o ServerAliveInterval=5") for line in self.lines("options") if "root@" in line), self.lines("options"))

    def test_whoever_stops_it_leaves_nothing_behind(self):
        started = subprocess.Popen(
            ["bash", str(SCRIPTS / "setup-exporters.sh"), "deploy", "n1", "n2"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
            env={"PATH": f"{self.folder}:/usr/bin:/bin", "D_AQUILA_GENERATED_DIR": str(self.folder / "generated"), "D_AQUILA_ROOT_DIR": str(self.folder / "root"), "D_AQUILA_EXPORTER_PAUSE": "0", "HANGS": "n1", "TMPDIR": str(self.folder)},
        )
        try:
            while "n1 " not in "".join(self.lines("reached") if (self.folder / "reached").exists() else ""):
                self.assertIsNone(started.poll())
                time.sleep(0.05)
            started.send_signal(signal.SIGTERM)
            said = started.communicate(timeout=20)[0]
        finally:
            started.kill()
        self.assertEqual(started.returncode, 130, said)
        self.assertIn("deploy --again", said)
        self.assertEqual(self.results()[0], "ssh n1 STOPPED")
        self.assertEqual(list(self.folder.glob("tmp.*")), [])

    def test_the_nodes_need_no_internet(self):
        self.run_mode("deploy", "n1", "n2", MACHINE="x86_64")
        archive = self.kept / "downloads" / "node_exporter-1.8.2.linux-amd64.tar.gz"
        self.assertEqual(archive.read_text(encoding="utf-8"), "archive\n")
        self.assertEqual(len([line for line in self.lines("asked") if "github.com" in line]), 1)
        self.assertEqual(sorted(line.split()[0] for line in self.lines("reached") if "cat > /opt/d-aquila-exporters/node-exporter/archive.part" in line), ["n1", "n2"])

    def open_port(self, script: str, connection: str = "10.1.0.1 50000 10.1.0.31 22", **answers: str) -> list[str]:
        """Run the part of a script for the nodes that opens the firewall. Returns what it changed, and what it said."""
        self.run_mode("generate-scripts")
        self.install("ip", '#!/bin/bash\necho "2: ib0    inet 10.1.0.31/16 brd 10.1.255.255 scope global ib0"\n')
        self.install("firewall-cmd", """#!/bin/bash
case "$*" in
  --state) [ -n "$FIREWALLD" ] ;;
  "--get-zone-of-interface=ib0") echo internal ;;
  *--get-target*) echo "${TARGET:-default}" ;;
  *--query-port=*) [ -n "$OPEN" ] ;;
  *--query-rich-rule=*) false ;;
  *) echo "firewall-cmd $*" >> "$(dirname "$0")/changed" ;;
esac
""")
        self.install("ufw", """#!/bin/bash
[ "$1" = status ] && { echo "Status: ${UFW:-inactive}"; exit; }
echo "ufw $*" >> "$(dirname "$0")/changed"
""")
        (self.folder / "changed").write_text("", encoding="utf-8")
        text = (self.kept / "scripts" / script).read_text(encoding="utf-8")
        function = text[text.index("open_port() {"):]
        done = subprocess.run(
            ["bash", "-c", "set -euo pipefail\nPORT=9100\n" + function[:function.index("\n}\n") + 3] + "open_port"], capture_output=True, encoding="utf-8", timeout=30,
            env={"PATH": f"{self.folder}:/usr/bin:/bin", "SSH_CONNECTION": connection, "D_AQUILA_OPEN_FIREWALL": "true", **answers},
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return self.lines("changed") + done.stdout.splitlines()

    def test_a_firewall_on_a_node_lets_only_this_server_in(self):
        rule = '--zone=internal --add-rich-rule=rule family="ipv4" source address="10.1.0.1" port port="9100" protocol="tcp" accept'
        for script in ("install-node-exporter-remote.sh", "install-dcgm-exporter-remote.sh"):
            with self.subTest(script):
                self.assertEqual(self.open_port(script, FIREWALLD="1"), [
                    f"firewall-cmd --permanent {rule}", f"firewall-cmd {rule}", "The firewall (firewalld, zone internal) lets 10.1.0.1 in on port 9100 now.",
                ])
                self.assertEqual(self.open_port(script, UFW="active"), ["ufw allow proto tcp from 10.1.0.1 to any port 9100", "The firewall (ufw) lets 10.1.0.1 in on port 9100 now."])
                for unchanged in ({}, {"FIREWALLD": "1", "OPEN": "1"}, {"FIREWALLD": "1", "TARGET": "ACCEPT"}, {"FIREWALLD": "1", "D_AQUILA_OPEN_FIREWALL": ""}, {"FIREWALLD": "1", "connection": ""}):
                    self.assertEqual(self.open_port(script, **unchanged), [], unchanged)

    def test_the_disks_are_watched_as_well(self):
        self.run_mode("generate-scripts")
        script = self.kept / "scripts" / "install-node-exporter-remote.sh"
        text = script.read_text(encoding="utf-8")
        for program in ("disk-states.py", "server-states.py", "fabric-links.py"):
            self.assertEqual(text.count((SCRIPTS / program).read_text(encoding="utf-8")), 1, program)
        self.assertEqual(subprocess.run(["bash", "-n", str(script)], capture_output=True, timeout=30).returncode, 0)
        self.assertIn("--collector.textfile.directory=$METRICS", text)
        # A node_exporter of somebody else has a folder of its own for this, or none.
        nowhere = {"", "/var/lib/prometheus/node-exporter"}
        for words, folders in (("--web.listen-address=:9100 --collector.textfile.directory=/srv/numbers", {"/srv/numbers"}), ("--web.listen-address=:9100", nowhere)):
            self.install("tr", f"#!/bin/bash\ncat > /dev/null\nprintf '%s\\n' {words}\n")
            self.assertIn(self.textfile_folder("self"), folders)

    def textfile_folder(self, *processes: object) -> str:
        """Where the part for the nodes would write, where these processes bear the name of a node_exporter."""
        if not (self.kept / "scripts").exists():
            self.run_mode("generate-scripts")
        text = (self.kept / "scripts" / "install-node-exporter-remote.sh").read_text(encoding="utf-8")
        functions = text[text.index("of_the_server() {"):text.index("# An earlier run may have added the timer.")]
        self.install("pgrep", f"#!/bin/bash\nprintf '%s\\n' {' '.join(map(str, processes))}\n")
        done = subprocess.run(["bash", "-c", f"set -euo pipefail\n{functions}\ntextfile_folder"], capture_output=True, encoding="utf-8", timeout=30, env={"PATH": f"{self.folder}:/usr/bin:/bin"})
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.strip()

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "needs root, to run something as somebody else")
    def test_root_writes_only_where_the_server_itself_says(self):
        """Everybody can start a program of their own with this name, and name any folder of the server."""
        nowhere = {"", "/var/lib/prometheus/node-exporter"}
        program = self.folder / "node_exporter"
        self.folder.chmod(0o755)
        self.install("node_exporter", "#!/bin/bash\nread\n")

        def running(folder: str, **how) -> int:
            process = subprocess.Popen([str(program), f"--collector.textfile.directory={folder}"], stdin=subprocess.PIPE, **how)
            self.addCleanup(lambda: (process.stdin.close(), process.wait(timeout=20)))
            until = time.monotonic() + 20
            while b"textfile" not in Path(f"/proc/{process.pid}/cmdline").read_bytes() and time.monotonic() < until:
                time.sleep(0.02)
            return process.pid

        somebody, server, nobody = running("/etc/cron.d", user=1500), running("/srv/numbers", user=120), running("/srv/other", user=65534)
        # One that lends its user the rights of root, as "su" does while it waits for the password.
        lent = running("/etc/profile.d", preexec_fn=lambda: os.setresuid(1500, 0, 0))
        self.assertIn(self.textfile_folder(somebody), nowhere)
        self.assertIn(self.textfile_folder(lent), nowhere)
        self.assertEqual(self.textfile_folder(somebody, lent, server), "/srv/numbers")
        self.assertEqual(self.textfile_folder(nobody), "/srv/other")
        self.assertIn(self.textfile_folder(999999999), nowhere)  # It has ended meanwhile.
        for odd in ('/srv/a b', '/srv/a"\nExecStartPre=/bin/x', "relative", "/srv/../etc", "/srv/%h", "/srv/$HOME", "/"):
            self.assertIn(self.textfile_folder(running(odd)), nowhere, odd)

    def test_planning_logs_in_nowhere(self):
        self.assertNotIn("NOTE", self.run_mode("plan"))
        self.assertFalse((self.folder / "reached").exists())
        self.assertFalse(self.kept.exists())
        self.assertIn("Total: 3", (self.reports / "install-report.txt").read_text(encoding="utf-8"))

    def test_warewulf_gets_the_exporter_into_its_image(self):
        for word, answer in (("image", "exit 0"), ("container", '[ "$1" != image ]')):
            with self.subTest(word):
                self.install("wwctl", f"#!/bin/bash\n{answer}\n")
                command = f"sudo wwctl {word} exec --bind {self.kept}/scripts:/mnt IMAGE /bin/bash /mnt/install-node-exporter-remote.sh"
                self.assertIn(command, self.run_mode("plan"))
                self.assertIn(command, (self.reports / "install-report.txt").read_text(encoding="utf-8"))
                self.assertTrue((self.kept / "scripts" / "install-node-exporter-remote.sh").exists())

    def test_a_name_out_of_a_file_is_looked_at_like_one_that_was_typed(self):
        """D-aquila can write into the list of the last time, and the names in it become a part of commands."""
        self.reports.mkdir(parents=True)
        for name in ("-oProxyCommand=touch${IFS}here", "n1;reboot", "$(reboot)", "a@b", "\x1b[2Jn1", "ü1"):
            (self.reports / "deploy-results.txt").write_text(f"node-exporter n9 OK\nssh {name} FAILED\n", encoding="utf-8")
            said = self.run_mode("deploy", "--again", fails=True)
            self.assertIn("This is no name of a server", said, name)
            self.assertNotIn("\x1b", said)
        self.assertFalse((self.folder / "reached").exists())

    def test_what_people_write_in_slurm_names_no_server(self):
        self.install("scontrol", "#!/bin/bash\n" + "\n".join(f"echo '{line}'" for line in (
            "NodeName=n1 Gres=(null) CfgTRES=cpu=4 Reason=NodeName=oss7 is next", "NodeName=-oProxyCommand=x Gres=(null) CfgTRES=cpu=4",
        )) + "\n")
        said = self.run_mode("deploy")
        self.assertEqual(self.results(), ["node-exporter n1 OK"])
        self.assertIn("left out: -oProxyCommand=x", said)

    @unittest.skipIf(os.name == "nt", "needs the modes of Linux")
    def test_what_goes_to_other_servers_lies_where_only_root_writes(self):
        """D-aquila can write in generated/. Whoever got into it could have exchanged there what root runs on every node."""
        old = self.reports / "downloads" / "node_exporter-1.8.2.linux-amd64.tar.gz"
        old.parent.mkdir(parents=True)
        old.write_text("planted", encoding="utf-8")
        self.install("ssh", SSH.replace("cat >/dev/null\n", 'cat >> "$here/read"\n', 1))
        self.run_mode("deploy", "n1", MACHINE="x86_64")
        read = (self.folder / "read").read_text(encoding="utf-8")
        self.assertIn("archive\n", read)
        self.assertIn("open_port() {", read)
        self.assertNotIn("planted", read)
        self.assertEqual([path.name for path in (self.folder / "generated").rglob("*") if path.suffix in (".sh", ".gz")], [old.name])
        self.assertEqual((self.folder / "root").stat().st_mode & 0o777, 0o700)

    @unittest.skipIf(os.name == "nt", "needs the links of Linux")
    def test_root_writes_through_no_link(self):
        """Whoever gets into D-aquila could leave links in generated/, and wait for the next update."""
        lists, other = self.folder / "generated" / "prometheus" / "file_sd", self.folder / "other"
        other.mkdir(mode=0o700)
        for place in (self.reports, lists):
            place.mkdir(parents=True)
        aims = {}
        for number, path in enumerate([self.reports / name for name in ("all-nodes.txt", "scontrol-nodes.txt", "install-report.txt", "exporter-plan.json", "deploy-results.txt", "deploy-results.txt.part", ".all-nodes.txt.new")]
                                      + [lists / name for name in ("node-exporter.json", "ipmi-exporter.json", "more.json")]):
            aims[path] = other / str(number)
            aims[path].write_text("secret", encoding="utf-8")
            aims[path].chmod(0o600)
            path.symlink_to(aims[path])
        self.run_mode("deploy")
        self.run_mode("deploy", "oss1")
        self.assertEqual({(aim.read_text(encoding="utf-8"), aim.stat().st_mode & 0o777) for aim in aims.values()}, {("secret", 0o600)})
        self.assertIn("node-exporter oss1 OK", self.results())
        # Not in a folder that is a link, either.
        shutil.rmtree(self.reports)
        self.reports.symlink_to(other)
        there = sorted(path.name for path in other.iterdir())
        self.assertIn("leads to another place", self.run_mode("plan", fails=True))
        self.assertEqual(sorted(path.name for path in other.iterdir()), there)

    def test_what_a_server_says_moves_no_cursor(self):
        self.install("ssh", SSH.replace("no systemd here", "no \x1b]0;x\x07systemd here"))
        said = self.run_mode("deploy", "n1", fails=True, BROKEN="n1")
        self.assertIn("no ]0;xsystemd here", said)
        self.assertNotIn("\x1b", said)


@unittest.skipUnless(shutil.which("git"), "needs git")
class WayBack(Parts):
    """An update that fails ends with what ran before it. Docker is played: what runs is written into files."""

    # new: the image that the update builds. "works" says which image answers.
    DOCKER = r'''
S="$INSTALL_DIR/../docker$$"; mkdir -p "$S"; trap 'leaving; rm -rf "$S"' EXIT
echo old > "$S/running"; echo old > "$S/tag"
docker() { case "$*" in
  "inspect d-aquila") [ -f "$S/running" ] ;;
  "inspect -f {{.Image}} d-aquila") cat "$S/running" 2>/dev/null ;;
  "inspect -f {{.ImageManifestDescriptor.Digest}} d-aquila") echo "program of $(cat "$S/running")" | sed "s/ again//; s/ /-/g" ;;
  "create --pull never d-aquila:before") [ -f "$S/before" ] && echo before ;;
  "create --pull never d-aquila:0.1") echo tag ;;
  "inspect -f {{.ImageManifestDescriptor.Digest}} {{.Image}} "*) echo "program-of-$(sed "s/-again//" "$S/$4") $(cat "$S/$4")" ;;
  "rm before"|"rm tag") echo "$2" >> "$S/probes" ;;
  "inspect -f {{.State.Running}} d-aquila-prometheus") echo false ;;
  "image inspect -f {{.Id}} d-aquila:before") [ -f "$S/before" ] && cat "$S/before" ;;
  "image inspect d-aquila:before") [ -f "$S/before" ] ;;
  "image inspect "*) [[ " ${FORGOTTEN:-} " != *" $3 "* ]] ;;
  "tag d-aquila:before d-aquila:0.1") cp "$S/before" "$S/tag" ;;
  "tag "*" d-aquila:before") echo "$2" > "$S/before" ;;
  "logs "*) echo "the new one said why" ;;
  "rmi "*) echo "removed $2" > "$S/removed" ;;
esac; }
compose_cmd() { echo compose; }
compose() { echo "compose $* in $(pwd -P | sed 's/.*tmp.*/there/') TLS=${D_AQUILA_TLS-}"; case "$*" in *--build*) [ -z "${BUILD_FAILS:-}" ] || return 1; echo new > "$S/tag" ;; esac; cp "$S/tag" "$S/running"; }
curl() { [[ " $WORKS " == *" $(sed "s/-again//" "$S/running") "* ]] && echo '{"prometheus_url":"http://localhost:9090"}'; }
sleep() { :; }
mkdir -p "$INSTALL_DIR/generated" "$INSTALL_DIR/backend"
echo 'image: old' > "$INSTALL_DIR/docker-compose.yml"; echo old > "$INSTALL_DIR/backend/a.py"; echo '2026-01-02 aaaaaaa1 1767300000' > "$INSTALL_DIR/VERSION"
printf 'D_AQUILA_MODE=full\nD_AQUILA_BIND=0.0.0.0\n' > "$INSTALL_DIR/.env"
echo '{"a": 1}' > "$INSTALL_DIR/generated/d-aquila-config.json"
OLD_BIND=0.0.0.0
update() { keep_running; echo 'image: new' > "$INSTALL_DIR/docker-compose.yml"; echo new > "$INSTALL_DIR/backend/a.py"; echo unknown > "$INSTALL_DIR/VERSION"; echo D_AQUILA_BIND=127.0.0.1 > "$INSTALL_DIR/.env"
  BIND=127.0.0.1; start_app; echo '{"a": 2}' > "$INSTALL_DIR/generated/d-aquila-config.json"; check_answers; update_worked; }
show() { cat "$S/removed" 2>/dev/null; echo "NOW $(cat "$S/running") $(cat "$INSTALL_DIR/backend/a.py") $(tail -n 1 "$INSTALL_DIR/.env") $(cat "$INSTALL_DIR/generated/d-aquila-config.json")"; }
'''
    BEFORE = 'NOW old old D_AQUILA_BIND=0.0.0.0 {"a": 1}'

    def played(self, commands: str, fails: bool = False, **settings: str) -> str:
        return self.run_part(f"{self.DOCKER}\ntrap 'leaving; show; ls \"$INSTALL_DIR/generated\"; rm -rf \"$S\"' EXIT\n{commands}", fails=fails, **settings)

    def test_one_that_works(self):
        said = self.played('echo older > "$S/before"; update', WORKS="old new")
        self.assertIn('NOW new new D_AQUILA_BIND=127.0.0.1 {"a": 2}', said)
        self.assertIn("removed older", said)
        self.assertNotIn("Going back", said)

    def test_one_that_does_not_answer(self):
        said = self.played("update", fails=True, WORKS="old")
        self.assertIn(self.BEFORE, said)
        self.assertIn("the D-aquila from before runs again (2026-01-02 · aaaaaaa1)", said)
        self.assertIn("전에 쓰던 D-aquila가 다시 돌고 있습니다", said)
        self.assertIn("update-failed.log", said.split("NOW")[1])

    def test_what_this_run_asked_for_does_not_reach_the_one_from_before(self):
        said = self.played("update", fails=True, WORKS="old", D_AQUILA_TLS="self")
        self.assertIn("compose up -d --build d-aquila in there TLS=self\n", said)
        self.assertIn("compose up -d --no-build d-aquila in there TLS=\n", said)
        self.assertIn(self.BEFORE, said)

    def test_one_that_cannot_be_built(self):
        said = self.played("update", fails=True, WORKS="old", BUILD_FAILS="yes")
        self.assertIn(self.BEFORE, said)
        self.assertNotIn("update-failed.log", said.split("NOW")[1])

    def test_one_that_was_cut_off_is_no_way_back(self):
        """The power failed after the files were exchanged. The next update must not keep the mixture."""
        cut = 'keep_running; UPDATING=""; echo half > "$INSTALL_DIR/backend/a.py"; '
        self.assertIn(self.BEFORE, self.played(f"{cut} update", fails=True, WORKS="old"))

    def test_what_did_not_answer_before_is_not_brought_back(self):
        said = self.played("update", fails=True, WORKS="nothing")
        self.assertIn("NOW new new", said)
        self.assertNotIn("Going back", said)

    def test_one_that_has_only_just_started_gets_its_time(self):
        """Right after the server itself was started. One that starts again and again does not."""
        slow = r'''eval "played_$(declare -f docker)"; eval "played_$(declare -f curl)"
docker() { case "$*" in "inspect -f {{if and .State.Running (eq .RestartCount 0)}}{{.State.StartedAt}}{{end}} d-aquila") echo "$STARTED" ;; *) played_docker "$@" ;; esac; }
curl() { echo asked >> "$S/asked"; [ "$(wc -l < "$S/asked")" -gt 20 ] && played_curl "$@"; }
'''
        for started, comes_back in ((datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z"), True), ("2026-01-02T03:04:05.123456789Z", False), ("", False)):
            said = self.played(f"{slow} update", fails=True, WORKS="old", STARTED=started)
            self.assertEqual((self.BEFORE in said, "has only just been started" in said), (comes_back, comes_back), started)

    def test_neither_of_them(self):
        said = self.played('update() { keep_running; WORKS=""; start_app; check_answers; }; update', fails=True, WORKS="old")
        self.assertIn("could not be started either", said)
        self.assertIn("sudo bash scripts/install.sh --back", said)

    def test_back_by_hand(self):
        said = self.played("update; go_back; go_back", WORKS="old new")
        self.assertIn('NOW old old D_AQUILA_BIND=0.0.0.0 {"a": 2}', said)  # What was set meanwhile stays.
        self.assertIn("runs again", said)
        self.assertIn("There is nothing to go back to", self.played("go_back", fails=True, WORKS="old"))

    def test_what_is_shown_of_this_server_goes_the_same_way(self):
        """From a version that did not know of it, there and back, and forward again. Its service is off during the last one."""
        said = self.played(f'''is_there() {{ [ "$1" = "$THERE" ]; }}; THERE=/run/nslcd; REAL="{SCRIPTS.parent}/docker-compose.server.yml"
update() {{ OLD_ENV="$(cat "$INSTALL_DIR/.env")"; keep_running; echo 'image: new' > "$INSTALL_DIR/docker-compose.yml"; cp "$REAL" "$INSTALL_DIR/"; D_AQUILA_RUN_DIRS="$(run_dirs)"
  printf "D_AQUILA_BIND=127.0.0.1\\nD_AQUILA_RUN_DIRS='%s'\\n" "$D_AQUILA_RUN_DIRS" > "$INSTALL_DIR/.env"; see_server; D_AQUILA_RUN_DIRS=""; BIND=127.0.0.1; start_app; check_answers; update_worked; }}
now() {{ echo "$1: $(cat "$INSTALL_DIR/docker-compose.yml"), $(grep RUN_DIRS "$INSTALL_DIR/.env" || echo nothing), $(grep -c 'on this server$' "$INSTALL_DIR/docker-compose.server.yml") of them"; }}
update; now updated; go_back > /dev/null; now back; update; THERE=""; update; now again; sed -i '/on this server$/d' "$INSTALL_DIR/docker-compose.server.yml"; go_back > /dev/null; now "back once more"''', WORKS="old new")
        ours = "image: new, D_AQUILA_RUN_DIRS='/run/nslcd', 1 of them\n"
        self.assertIn(f"updated: {ours}", said)
        self.assertIn("back: image: old, nothing, ", said)
        self.assertIn(f"again: {ours}", said)
        self.assertIn(f"back once more: {ours}", said)

    def test_back_to_one_without_encryption(self):
        def said(settings: str, before: str = "D_AQUILA_BIND=0.0.0.0") -> str:
            return self.played(f'echo {before} >> "$INSTALL_DIR/.env"; update; printf "{settings}" >> "$INSTALL_DIR/.env"; OLD_ENV="$(cat "$INSTALL_DIR/.env")"; go_back', WORKS="old new")

        self.assertNotIn("HTTPS", said("D_AQUILA_TLS=off\\n"))
        self.assertIn("HTTPS was switched on with the last update, so it is off again.", said("D_AQUILA_TLS=self\\n"))
        self.assertIn("sudo D_AQUILA_TLS=self bash scripts/install.sh", said("D_AQUILA_TLS=self\\n"))
        self.assertIn("sudo D_AQUILA_TLS=self bash", said("D_AQUILA_TLS=self\\nD_AQUILA_TLS_PORT=8443\\n"))
        theirs = said("D_AQUILA_TLS=own\\nD_AQUILA_TLS_PORT=443\\nD_AQUILA_TLS_CERT='/a.crt'\\nD_AQUILA_TLS_KEY='/b key'\\n")
        self.assertIn("sudo D_AQUILA_TLS_CERT=/a.crt D_AQUILA_TLS_KEY=/b\\ key D_AQUILA_TLS_PORT=443 bash scripts/install.sh", theirs)
        # It had one before, or there is only the tunnel.
        for before in ("D_AQUILA_TLS=self", "D_AQUILA_BIND=127.0.0.1"):
            kept = said("D_AQUILA_TLS=self\\n", before)
            self.assertNotIn("HTTPS", kept)
            self.assertIn("sudo bash scripts/install.sh\n", kept)

    def test_back_to_one_that_does_not_know_its_version(self):
        """What the newer one was called must not stay behind as the name of the older one."""
        newer = 'echo "2026-02-03 bbbbbbb2 1770100000" > "$INSTALL_DIR/VERSION"'
        said = self.played(f'rm "$INSTALL_DIR/VERSION"; update; {newer}; go_back', WORKS="old new")
        self.assertIn("D-aquila from before the last update runs again (it was 2026-02-03 · bbbbbbb2)", said)
        said = self.played(f"update; {newer}; go_back", WORKS="old new")
        self.assertIn("D-aquila 2026-01-02 · aaaaaaa1 runs again (it was 2026-02-03 · bbbbbbb2)", said)

    def test_what_is_kept_lies_where_only_root_writes(self):
        """D-aquila can write into generated/. What is put in place from what was kept becomes the program of root."""
        said = self.played('update; stat -c %a "$ROOT_ONLY"; ls -A "$ROOT_ONLY"; ls -A "$INSTALL_DIR/generated"; cat "$KEPT/files/backend/a.py"', WORKS="old new")
        self.assertIn("700\nbefore-update\nd-aquila-config.json\nold\n", said)

    # What a version from before December 28, 2026 has left behind.
    OLDER = r'''G="$INSTALL_DIR/generated"; mkdir -p "$G/backups/before-update/files/backend" "$G/exporters/scripts" "$G/exporters/downloads" "$INSTALL_DIR/scripts"
echo planted > "$G/backups/before-update/files/backend/a.py"; echo old > "$G/backups/before-update/image"; echo 'image: planted' > "$G/backups/before-update/files/docker-compose.yml"
cp "$INSTALL_DIR/.env" "$G/backups/before-update/files/.env"; : > "$G/backups/before-update/unfinished"; echo mine > "$G/backups/d-aquila-20261227-030000-night.tar.gz"
echo x > "$G/exporters/scripts/x.sh"; echo x > "$G/exporters/downloads/node_exporter.tar.gz"; echo 'REPO_ROOT=' > "$INSTALL_DIR/scripts/setup-exporters.sh"
'''

    def test_the_first_update_cleans_up_the_old_place(self):
        """Nobody loses the copies, and the way back leads to what really ran before."""
        said = self.played(self.OLDER + 'update; (cd "$G" && find backups exporters | sort | xargs); go_back', WORKS="old new")
        self.assertIn("\nbackups backups/d-aquila-20261227-030000-night.tar.gz exporters exporters/downloads exporters/downloads/node_exporter.tar.gz\n", said)
        self.assertIn('NOW old old D_AQUILA_BIND=0.0.0.0 {"a": 2}', said)
        # The version that came with the first one looks for what it needs elsewhere, so the second update takes the rest away.
        said = self.played(self.OLDER + "update; echo 'ROOT_ONLY=\"${D_AQUILA_ROOT_DIR:-}\"' > \"$INSTALL_DIR/scripts/setup-exporters.sh\"; update; (cd \"$G\" && find exporters)", WORKS="old new")
        self.assertIn("\nexporters\nremoved old\nNOW new new", said)

    def test_there_is_no_way_back_to_what_only_d_aquila_could_write(self):
        self.assertIn("There is nothing to go back to", self.played(self.OLDER + 'echo old > "$S/before"; go_back', fails=True, WORKS="old"))

    def test_root_writes_through_no_link(self):
        """D-aquila can put links into its folder. What root writes there replaces them, and what root deletes or opens to others is never behind one."""
        plant = self.OLDER + r'''OUT="$INSTALL_DIR/../out$$"; mkdir -p "$OUT/before-update" "$OUT/scripts" "$OUT/downloads"; chmod 700 "$OUT"; for name in config log address back; do echo whole > "$OUT/$name"; done
trap 'leaving; show; (cd "$OUT" && find . -type f -size +0 | sort | xargs; find . | wc -l; stat -c %a .); ls "$INSTALL_DIR/generated" | xargs; rm -rf "${OUT:?}" "${S:?}"' EXIT
rm -r "$G/backups" "$G/exporters"; ln -s "$OUT" "$G/backups"; ln -s "$OUT" "$G/exporters"; mkdir "$G/prometheus"; ln -s "$OUT" "$G/prometheus/file_sd"
ln -s "$OUT/log" "$G/update-failed.log"; ln -s "$OUT/address" "$G/new-address"; ln -s "$OUT/back" "$G/.config.back"; ln -s "$OUT/audit" "$G/audit.log"
'''
        there = "\n./address ./back ./config ./log\n8\n700\n"
        said = self.played(plant + 'update() { keep_running; (into prometheus/file_sd && chmod a+rx .) || true; rm "$G/d-aquila-config.json"; ln -s "$OUT/config" "$G/d-aquila-config.json"; start_app; check_answers; }; update', fails=True, WORKS="old")
        self.assertIn(self.BEFORE + there, said)
        self.assertIn("the D-aquila from before runs again", said)
        said = self.played(plant + r'''docker() { [ "$1" != cp ] || { [ "$2" = d-aquila:/app/generated/audit.log ] && echo old-log > "$3"; }; }
compose_cmd() { :; }; BIND=127.0.0.1; REPO_ROOT="$INSTALL_DIR/repo"; mkdir -p "$REPO_ROOT/prometheus"; echo 'localhost:9090' > "$REPO_ROOT/prometheus/prometheus.yml"
command() { [ "$2" != rsync ] && builtin command "$@"; }; install_files >/dev/null; keep_container_settings; MODE=full write_env; echo old > "$INSTALL_DIR/backend/a.py"; [ -L "$G/new-address" ] || echo replaced; [ -L "$G/audit.log" ] && echo left''', WORKS="old")
        self.assertIn("replaced\nleft\n", said)
        self.assertIn(there, said)

    def test_settings_that_an_old_one_kept_inside_the_container(self):
        out = 'docker() { [ "$1" != cp ] || case "$2" in *audit.log) echo old-log > "$3" ;; *) ln -s /etc/passwd "$3" ;; esac; }; rm "$INSTALL_DIR/generated/d-aquila-config.json"; '
        said = self.run_part(self.DOCKER + out + 'keep_container_settings; cd "$INSTALL_DIR/generated"; stat -c "%n %a %F" *; cat audit.log; ls -A "$ROOT_ONLY"')
        self.assertEqual(said, "audit.log 600 regular file\nold-log\n")

    def test_an_older_version_of_the_installer_came_in_between(self):
        """It keeps the way back in its own place, and the name of the image leads to that one."""
        said = self.played('update; echo newer > "$S/before"; go_back', fails=True, WORKS="old new")
        self.assertIn("/scripts/install.sh --back", said)
        self.assertIn("NOW new new", said)

    def test_an_installation_that_was_deleted_is_no_way_back(self):
        said = self.played('update; rm "$INSTALL_DIR/docker-compose.yml"; keep_running; echo "left: [$(ls -A "$ROOT_ONLY")]"', WORKS="old new")
        self.assertIn("left: []\n", said)

    def test_a_copy_with_more_than_ours_hold(self):
        said = self.played(r'''eval "$(declare -f docker | sed '1s/docker/others/')"; echo copy > "$INSTALL_DIR/copy.tar.gz"; OLD_ENV="$(cat "$INSTALL_DIR/.env")"
docker() { case "$*" in run*" take") echo "asked: $*" >&3; printf 'made=2026-12-27T03:01:05+09:00\nversion=\nbefore=b.tar.gz\nleft_out=\nrefused=tls/key.pem exporters/x.sh\n' ;; run*) ;; *) others "$@" ;; esac; }
exec 3>&1; restore "$INSTALL_DIR/copy.tar.gz"''', WORKS="old")
        self.assertIn("Left out, because no copy of D-aquila holds such files: tls/key.pem exporters/x.sh", said)
        self.assertIn("빼고 되살렸습니다: tls/key.pem exporters/x.sh", said)
        self.assertIn("D-aquila runs with the copy of 2026-12-27 03:01.", said)
        self.assertNotIn(" -v /:", said)  # It needs the time zone of the server, not all of it.

    def test_the_first_installation_keeps_nothing(self):
        said = self.played('rm "$S/running"; keep_running; echo "[$UPDATING]"; ls "$INSTALL_DIR/generated"; touch "$S/running"', WORKS="new", fails=False)
        self.assertIn("[]\nd-aquila-config.json\nNOW", said)

    def test_an_update_after_going_back(self):
        """What was kept is what runs then, so it must not be removed as the former one."""
        said = self.played('update; go_back; update', WORKS="old new")
        self.assertIn("NOW new new", said)
        self.assertNotIn("removed", said)

    def test_a_number_that_docker_forgot(self):
        """The same program was built again while it ran. Docker knows it only by its name then."""
        said = self.played('echo old-again > "$S/tag"; update', fails=True, WORKS="old", FORGOTTEN="old")
        self.assertIn('NOW old-again old D_AQUILA_BIND=0.0.0.0 {"a": 1}', said)
        self.assertIn("the D-aquila from before runs again", said)
        # The power failed in the middle, when the name stood for the new one already. What was kept is still the same.
        cut = 'echo old-again > "$S/tag"; keep_running; UPDATING=""; echo new > "$S/tag"; echo half > "$INSTALL_DIR/backend/a.py"; '
        self.assertIn('NOW old-again old D_AQUILA_BIND=0.0.0.0 {"a": 1}', self.played(f"{cut} update", fails=True, WORKS="old", FORGOTTEN="old"))

    def test_an_image_that_is_gone_does_not_stop_the_update(self):
        said = self.played('echo other > "$S/tag"; update', WORKS="old new", FORGOTTEN="old")
        self.assertIn("NOW new new", said)
        self.assertIn("이번에는 이전 버전으로 되돌릴 수 없습니다", said)
        said = self.played('echo other > "$S/tag"; update', fails=True, WORKS="old", FORGOTTEN="old")
        self.assertIn("NOW new new", said)
        self.assertNotIn("Going back", said)

    def test_a_full_disk_stops_it_before_anything_changes(self):
        said = self.played("copy_program() { return 1; }; update", fails=True, WORKS="old")
        self.assertIn("Nothing was changed", said)
        self.assertIn(self.BEFORE, said)
        self.assertNotIn("compose", said)

    def test_the_version(self):
        said = self.run_part(r'''
export HOME="$INSTALL_DIR"; REPO_ROOT="$INSTALL_DIR/repo"; mkdir -p "$REPO_ROOT" "$INSTALL_DIR/to"; cd "$REPO_ROOT"
say() { write_version "$INSTALL_DIR/to"; echo "$1 [$(version_in "$INSTALL_DIR/to")]"; }
echo '$Format:%cs %h %ct$' > VERSION; say archive-without
echo '2026-01-02 aaaaaaa1 1767300000' > VERSION; say archive
echo ours > docker-compose.server.yml
git init -q . ; git add VERSION docker-compose.server.yml; GIT_COMMITTER_DATE='2026-02-03T04:05:06Z' git -c user.name=a -c user.email=a@localhost commit -qm x; say git
echo more > VERSION; echo more >> docker-compose.server.yml; say still
echo x > file; git add file; say changed
''')
        self.assertRegex(said, r"archive-without \[\]\narchive \[2026-01-02 · aaaaaaa1\]\ngit \[2026-02-03 · [0-9a-f]{8}\]\nstill \[2026-02-03 · [0-9a-f]{8}\]\nchanged \[2026-02-03 · [0-9a-f]{8}\+\]")


if __name__ == "__main__":
    unittest.main()
