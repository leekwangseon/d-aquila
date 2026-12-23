"""What the installer decides and whom it serves. The commands it uses are replaced, so no server is needed."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
COCKPIT = "<!DOCTYPE html><title>Loading...</title>"
FIREWALL = "public {}\n  target: default\n  interfaces: {}\n  sources: \n  services: ssh\n  ports: {}\n  masquerade: no\n  forward-ports: \n  rich rules: "
PROMETHEUS = '{"status":"success","data":{"resultType":"scalar","result":[1,"1"]}}'


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class Installer(unittest.TestCase):
    def run_part(self, commands: str, answers: dict[str, str] | None = None, ports: tuple[int, ...] = (), **settings: str) -> str:
        """Run a part of the installer on a server where these addresses answer and these ports are taken."""
        web = "".join(f"*'{address}/'*) echo '{answer}' ;; " for address, answer in (answers or {}).items())
        taken = "|".join(f"*':{port}'" for port in ports) or "nothing"
        program = (SCRIPTS / "install.sh").read_text(encoding="utf-8").replace('\nmain "$@"\n', "\n")
        script = f'{program}\ncurl() {{ case "$*" in {web}*) return 7 ;; esac; }}\nss() {{ case "$*" in {taken}) echo LISTEN ;; esac; }}\nsysctl() {{ echo "${{FORWARDS:-0}}"; }}\n{commands}'
        with tempfile.TemporaryDirectory() as folder:
            part = Path(folder) / "part.sh"
            part.write_text(script, encoding="utf-8")
            done = subprocess.run(
                ["bash", str(part)], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=30,
                env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "D_AQUILA_INSTALL_DIR": folder, **settings},
            )
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return done.stdout

    def prometheus(self, **situation) -> tuple[str, str, str]:
        lines = self.run_part('detect_prometheus; tell_notes; echo "$BUNDLED_PROMETHEUS $PROMETHEUS_URL $(prometheus_port)"', **situation).splitlines()
        return tuple(lines[-1].split())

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

    def docker(self, have: str, routes: str = "default via 10.0.2.2 dev eth0", version: str = "Docker version 29", runs: str = "", modules: str = "there") -> tuple[int, list[str], str]:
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
docker() {{ case "$1" in --version) echo "{version}" ;; info) grep -qE '^(systemctl|runs)' "$STEPS" ;; esac; }}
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

    def test_podman_is_not_taken_for_docker(self):
        code, steps, said = self.docker("docker dnf", version="podman version 6.1.4", runs="runs")
        self.assertEqual((code, steps), (1, ["runs"]))
        self.assertIn("remove podman-docker", said)


# ssh passes on whatever it can read, unless it is told not to.
SSH = r"""#!/bin/bash
[ "$1" != -n ] || { exec </dev/null; shift; }
cat >/dev/null
for word in "$@"; do case "$word" in root@*) node="${word#root@}" ;; esac; done
command="${*: -1}"
echo "$node $command" >> "$(dirname "$0")/reached"
case "$command" in *findmnt*) [ "$node" = n2 ] ;; esac
"""
SCONTROL = r"""#!/bin/bash
echo "NodeName=n1 Gres=(null) CfgTRES=cpu=4"
echo "NodeName=n2 Gres=(null) CfgTRES=cpu=4"
echo "NodeName=gpu1 Gres=gpu:h100:8 CfgTRES=cpu=4,gres/gpu=8"
"""


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class Exporters(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.reports = self.folder / "generated" / "exporters"
        self.install("scontrol", SCONTROL)
        self.install("ssh", SSH)

    def install(self, name: str, program: str) -> None:
        (self.folder / name).write_text(program, encoding="utf-8")
        (self.folder / name).chmod(0o755)

    def run_mode(self, mode: str) -> str:
        done = subprocess.run(
            ["bash", str(SCRIPTS / "setup-exporters.sh"), mode], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=30,
            env={"PATH": f"{self.folder}:/usr/bin:/bin", "D_AQUILA_GENERATED_DIR": str(self.folder / "generated")},
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return done.stdout

    def test_every_node_is_served(self):
        said = self.run_mode("deploy")
        results = (self.reports / "deploy-results.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(results, ["node-exporter gpu1 OK", "node-exporter n1 OK", "node-exporter n2 OK", "dcgm-exporter gpu1 OK"])
        self.assertIn("forget the exporter at their next start: n2.", said)
        self.assertIn("inside the image", said)

    def test_planning_logs_in_nowhere(self):
        self.assertNotIn("NOTE", self.run_mode("plan"))
        self.assertFalse((self.folder / "reached").exists())
        self.assertFalse((self.reports / "scripts").exists())
        self.assertIn("Total: 3", (self.reports / "install-report.txt").read_text(encoding="utf-8"))

    def test_warewulf_gets_the_exporter_into_its_image(self):
        for word, answer in (("image", "exit 0"), ("container", '[ "$1" != image ]')):
            with self.subTest(word):
                self.install("wwctl", f"#!/bin/bash\n{answer}\n")
                command = f"sudo wwctl {word} exec --bind {self.reports}/scripts:/mnt IMAGE /bin/bash /mnt/install-node-exporter-remote.sh"
                self.assertIn(command, self.run_mode("plan"))
                self.assertIn(command, (self.reports / "install-report.txt").read_text(encoding="utf-8"))
                self.assertTrue((self.reports / "scripts" / "install-node-exporter-remote.sh").exists())


if __name__ == "__main__":
    unittest.main()
