"""What the installer decides and whom it serves. The commands it uses are replaced, so no server is needed."""

from __future__ import annotations

import os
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
        with tempfile.TemporaryDirectory() as folder:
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
                    env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "D_AQUILA_INSTALL_DIR": folder, **settings},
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


class Modes(Parts):
    """Only watching or everything, who may open it, and from where. All of it is asked before anything is changed."""

    RUNNING = {"localhost:9090": PROMETHEUS}
    QUESTIONS = 'check_settings; choose_mode; choose_access; check_admin; choose_collecting; choose_exporter_mode "$WAY"'
    STATE = 'echo; echo "$MODE bind=$BIND login=$LOGIN collect=$COLLECT way=$EXPORTER_MODE"'
    FULL = "D_AQUILA_PROMETHEUS_URL=http://localhost:9090\nD_AQUILA_ENABLE_SUBMIT=true\nD_AQUILA_HOME_DIR=/data/home\nD_AQUILA_SITE_NAME='Seoul, Korea'\n"

    def choose(self, own: str = "", way: str = "", groups: str = "hana", **situation) -> tuple[str, str]:
        """What is decided, and all that was said. "own" is what Docker knows about a Prometheus of an earlier installation."""
        stubs = f'''docker() {{ [ -n "{own}" ] && echo "{own}"; }}
id() {{ echo "{groups}"; }}
REPO_ROOT="{SCRIPTS.parent}"; WAY="{way}"
'''
        said = self.run_part(f"{stubs}{self.QUESTIONS}; tell_notes; {self.STATE}", **{"answers": self.RUNNING, **situation})
        return said.splitlines()[-1], said

    def test_a_new_server_is_only_watched(self):
        chosen, said = self.choose()
        self.assertEqual(chosen, "monitor bind=127.0.0.1 login=admins collect=false way=")
        self.assertIn("D_AQUILA_MODE=full", said)

    def test_whoever_had_everything_keeps_it(self):
        chosen, said = self.choose(before=self.FULL)
        self.assertEqual(chosen, "full bind= login= collect=true way=plan")
        self.assertNotIn("NOTE", said)

    def test_asking_for_jobs_asks_for_everything(self):
        self.assertEqual(self.choose(D_AQUILA_ENABLE_SUBMIT="true")[0], "full bind= login= collect=true way=plan")
        chosen, said = self.choose(before="D_AQUILA_MODE=monitor\n", D_AQUILA_ENABLE_SUBMIT="true")
        self.assertEqual(chosen.split()[0], "monitor")
        self.assertIn("sudo D_AQUILA_MODE=full D_AQUILA_ENABLE_SUBMIT=true bash scripts/install.sh", said)
        self.assertNotIn("NOTE", self.choose(before="D_AQUILA_MODE=monitor\nD_AQUILA_ENABLE_SUBMIT=true\n")[1])  # Left from before, for later.

    def test_an_update_keeps_the_answers(self):
        before = "D_AQUILA_MODE=monitor\nD_AQUILA_BIND=10.0.0.5\nD_AQUILA_LOGIN=everyone\nD_AQUILA_COLLECT=true\n"
        self.assertEqual(self.choose(before=before)[0], "monitor bind=10.0.0.5 login=everyone collect=true way=plan")
        self.assertEqual(self.choose(before=before, D_AQUILA_LOGIN="admins", D_AQUILA_COLLECT="false")[0], "monitor bind=10.0.0.5 login=admins collect=false way=")

    def test_another_mode_starts_anew(self):
        chosen, said = self.choose(before=f"{self.FULL}D_AQUILA_BIND=10.0.0.5\n", D_AQUILA_MODE="monitor")
        self.assertEqual(chosen, "monitor bind=127.0.0.1 login=admins collect=false way=")
        self.assertIn("sudo D_AQUILA_MODE=full bash scripts/install.sh", said)
        self.assertEqual((said.count("NOTE:"), said.count("참고:")), (1, 1))
        back = "D_AQUILA_MODE=monitor\nD_AQUILA_BIND=127.0.0.1\nD_AQUILA_LOGIN=admins\nD_AQUILA_COLLECT=false\n"
        self.assertEqual(self.choose(before=back, D_AQUILA_MODE="full")[0], "full bind= login= collect=true way=plan")

    def test_the_questions(self):
        for typed, chosen in (
            ("\n\n", "monitor bind=127.0.0.1 login=admins collect=false way="),
            ("1\n2\n", "monitor bind=0.0.0.0 login=admins collect=false way="),
            ("monitor\neveryone\n", "monitor bind=0.0.0.0 login=everyone collect=false way="),
            ("maybe\n2\n3\n", "full bind= login= collect=true way=deploy"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(self.choose(typed=typed)[0], chosen)
        self.assertEqual(self.choose(typed="\n", D_AQUILA_MODE="monitor", D_AQUILA_BIND="10.0.0.5")[0], "monitor bind=10.0.0.5 login=admins collect=false way=")

    def test_a_server_without_prometheus_is_offered_one(self):
        self.assertEqual(self.choose(typed="\n\n\n\n", answers={})[0], "monitor bind=127.0.0.1 login=admins collect=true way=plan")
        self.assertEqual(self.choose(typed="\n\nno\n", answers={})[0], "monitor bind=127.0.0.1 login=admins collect=false way=")
        self.assertEqual(self.choose(answers={})[0], "monitor bind=127.0.0.1 login=admins collect=false way=")  # Nobody was there to say yes.

    def test_the_prometheus_of_an_earlier_installation_is_looked_after(self):
        listening = "true --config.file=/etc/prometheus/prometheus.yml --web.listen-address=0.0.0.0:{} --web.enable-lifecycle"
        for own, collects in ((listening.format(9090), "true"), (listening.format(9091), "false"), (listening.format(9090).replace("true", "false", 1), "false")):
            with self.subTest(own=own):
                self.assertIn(f"collect={collects}", self.choose(own=own)[0])

    def test_it_listens_where_the_mode_wants_it(self):
        """An update leaves it alone. Another mode starts it again, and then only this server reaches it, or every computer again."""
        def bundled(before: str, **settings: str) -> str:
            own = "true --web.listen-address=0.0.0.0:9090"
            commands = f'docker() {{ echo "{own}"; }}; id() {{ echo wheel; }}; REPO_ROOT="{SCRIPTS.parent}"; WAY=""; {self.QUESTIONS}; detect_prometheus > /dev/null; NOTES=(); echo "$BUNDLED_PROMETHEUS"'
            return self.run_part(commands, answers=self.RUNNING, before=before, **settings).splitlines()[-1]

        self.assertEqual(bundled(self.FULL), "false")
        self.assertEqual(bundled(self.FULL, D_AQUILA_MODE="monitor"), "true")
        self.assertEqual(bundled("D_AQUILA_MODE=monitor\nD_AQUILA_COLLECT=true\n"), "true")
        self.assertEqual(bundled("D_AQUILA_MODE=monitor\nD_AQUILA_COLLECT=true\n", D_AQUILA_MODE="full"), "true")

    def test_what_makes_no_sense_stops_it_before_anything_is_changed(self):
        for settings, reason in (
            ({"D_AQUILA_MODE": "both"}, "must be monitor or full, not both"),
            ({"D_AQUILA_LOGIN": "nobody"}, "must be admins or everyone, not nobody"),
            ({"D_AQUILA_BIND": "hub.example.org"}, "must be an IP address of this server"),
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
        ask = f'id() {{ echo "$GROUPS_OF_HANA"; }}; REPO_ROOT="{SCRIPTS.parent}"; choose_mode; choose_access; check_admin; tell_notes; echo "admins=$D_AQUILA_ADMIN_USERS"'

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
        commands = f'''docker() {{ return 1; }}; id() {{ echo wheel; }}; findmnt() {{ echo shared; }}
grep() {{ if [[ "$*" == *pam_faillock* ]]; then {"true" if counts else "false"}; else command grep "$@"; fi; }}
REPO_ROOT="{SCRIPTS.parent}"; WAY=""; {self.QUESTIONS}; detect_prometheus; write_env > /dev/null; echo ----; cat "$INSTALL_DIR/.env"; echo ----'''
        text = self.run_part(commands, answers=self.RUNNING, before=before, **settings).split("----\n")[1]
        lines = [line.split("=", 1) for line in text.splitlines()]
        self.assertEqual(len(lines), len(dict(lines)), text)
        return dict(lines)

    def test_the_settings_file_of_monitoring(self):
        written = self.written(D_AQUILA_ONDEMAND_URL="https://ondemand.example.org")
        self.assertEqual(written, {
            "COMPOSE_FILE": "docker-compose.monitor.yml", "D_AQUILA_MODE": "monitor", "D_AQUILA_BIND": "127.0.0.1", "D_AQUILA_LOGIN": "admins",
            "D_AQUILA_COLLECT": "false", "D_AQUILA_PROMETHEUS_URL": "http://localhost:9090", "D_AQUILA_PROMETHEUS_PORT": "9090", "D_AQUILA_PROMETHEUS_BIND": "127.0.0.1",
            "D_AQUILA_BUNDLED_PROMETHEUS": "false", "D_AQUILA_COMMAND_TIMEOUT": "10", "D_AQUILA_AUTH_MODE": "pam", "D_AQUILA_AUTH_SESSION_SECONDS": "28800",
            "D_AQUILA_COOKIE_SECURE": "false", "D_AQUILA_ONDEMAND_URL": "'https://ondemand.example.org'",
        })

    def test_servers_that_count_wrong_passwords(self):
        self.assertEqual(self.written(counts=True)["COMPOSE_FILE"], "docker-compose.monitor.yml:docker-compose.faillock.yml")
        self.assertEqual(self.written(counts=True, D_AQUILA_AUTH_MODE="disabled")["COMPOSE_FILE"], "docker-compose.monitor.yml")
        self.assertNotIn("COMPOSE_FILE", self.written(counts=True, D_AQUILA_MODE="full"))

    def test_the_way_there_and_back_loses_nothing(self):
        def text(settings: dict[str, str]) -> str:
            return "".join(f"{name}={value}\n" for name, value in settings.items())

        full = self.written(before=self.FULL)
        self.assertEqual((full["D_AQUILA_MODE"], full["D_AQUILA_HOME_DIR"], full["D_AQUILA_ENABLE_SUBMIT"]), ("full", "/data/home", "true"))
        self.assertFalse({"COMPOSE_FILE", "D_AQUILA_BIND", "D_AQUILA_LOGIN", "D_AQUILA_COLLECT", "D_AQUILA_PROMETHEUS_BIND"} & set(full))
        monitor = self.written(before=text(full), D_AQUILA_MODE="monitor")
        self.assertEqual((monitor["D_AQUILA_MODE"], monitor["D_AQUILA_BIND"], monitor["D_AQUILA_HOME_DIR"]), ("monitor", "127.0.0.1", "/data/home"))
        self.assertEqual(self.written(before=text(monitor)), monitor)
        self.assertEqual(self.written(before=text(monitor), D_AQUILA_MODE="full"), full)

    def test_a_missing_prometheus_is_told_and_not_replaced(self):
        said = self.run_part('MODE=monitor COLLECT=false; detect_prometheus; tell_notes; echo "$BUNDLED_PROMETHEUS $PROMETHEUS_URL"')
        self.assertEqual(said.splitlines()[-1], "false http://localhost:9090")
        self.assertIn("sudo D_AQUILA_COLLECT=true bash scripts/install.sh", said)

    def test_how_to_open_it(self):
        def words(bind: str) -> str:
            return self.run_part(f'BIND="{bind}"; say_how_to_open')

        self.assertIn("ssh -L 8000:127.0.0.1:8000 <account>@<this server>", words("127.0.0.1"))
        self.assertIn("ssh -L 8000:[::1]:8000", words("::1"))
        self.assertIn("Open http://<login-node>:8000", words(""))
        self.assertIn("Open http://10.0.0.5:8000", words("10.0.0.5"))
        self.assertIn("Open http://[2001:db8::5]:8000", words("2001:db8::5"))

    def test_who_may_sign_in(self):
        def words(settings: str) -> str:
            return self.run_part(f"BIND=127.0.0.1 LOGIN=admins {settings}; say_how_to_open").splitlines()[-2]

        self.assertTrue(words("MODE=monitor").endswith(": root, group wheel, group sudo"))
        self.assertTrue(words("MODE=monitor D_AQUILA_ADMIN_GROUPS=hpc,ops D_AQUILA_ADMIN_USERS=hana").endswith(": root, group wheel, group hpc, group ops, hana"))
        self.assertTrue(words("MODE=full").endswith(": root, group wheel"))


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
