"""How long the bundled Prometheus keeps its measurements, and how much room they may take. An update must never cut what is there."""

from __future__ import annotations

from pathlib import Path

from tests import test_installer
from tests.test_installer import SCRIPTS, Parts

GB = 1024
OWN = "--config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/prometheus"


class Choice(Parts):
    def fitting(self, *cases: tuple[int, int, int, str]) -> list[tuple[int, int]]:
        """For (used, free, oldest, days): the days and the GB that are chosen."""
        asked = "; ".join(f"fitting_limits {used} {free} {oldest} {days}" for used, free, oldest, days in cases)
        return [tuple(map(int, line.split())) for line in self.run_part(asked).splitlines()]

    def test_a_new_server(self):
        self.assertEqual(
            self.fitting((0, 8 * GB, 0, ""), (0, 30 * GB, 0, ""), (0, 200 * GB, 0, ""), (0, 20000 * GB, 0, ""), (0, 200 * GB, 0, "60"), (0, 900, 0, "")),
            [(15, 4), (15, 6), (15, 40), (15, 100), (60, 40), (15, 1)])

    def test_what_is_there_fits_with_room_to_spare(self):
        """On every disk, however full it is. Blocks are put together now and then, and that needs a fifth more for a while."""
        cases = [(used, free, oldest, "") for used in (0, 700, 5 * GB, 90 * GB, 400 * GB, 9000 * GB) for free in (0, 3 * GB, 60 * GB, 5000 * GB) for oldest in (0, 1, 9, 15, 17, 18, 300, 4000)]
        for (used, _, oldest, _), (days, most) in zip(cases, self.fitting(*cases)):
            with self.subTest(used=used, oldest=oldest):
                self.assertGreater(most * GB, used * 1.4)
                self.assertGreaterEqual(days, 15)
                self.assertGreaterEqual(days, oldest * 1.15 if oldest > 17 else 15)

    def test_a_young_installation_may_still_grow(self):
        """Three days took 30 GB. All fifteen will take 150, more than a limit for everybody."""
        self.assertEqual(self.fitting((30 * GB, 2000 * GB, 3, "")), [(15, 225)])
        self.assertEqual(self.fitting((30 * GB, 100 * GB, 3, "")), [(15, 104)])  # The disk is too small for that.

    def test_times_as_prometheus_writes_them(self):
        said = self.run_part('for one in 15d 2w 1y 720h 1d1h 2w1d 90m 0d soon 08d ""; do in_days "$one" || echo no; done').split()
        self.assertEqual(said, ["15", "14", "365", "30", "2", "15", "no", "no", "no", "8", "no"])


class Limits(Parts):
    """What ends up in .env. The folder of the measurements is a real one, and so is what is measured in it."""

    def limits(self, args: str | None = OWN, days_old: int | None = 9, first: str = "", before: str = "", fails: bool = False, **settings: str) -> tuple[str, str, str]:
        """days, size, what was said. args: with what the Prometheus of the earlier installation runs. days_old: how far its measurements go back."""
        block = "" if days_old is None else f'''mkdir -p "$D/01ABC/chunks" "$D/01ABD/chunks" "$D/wal"; head -c 3000000 /dev/zero > "$D/01ABC/chunks/000001"
printf '{{\n\t"ulid": "01ABC",\n\t"minTime": %s000,\n\t"maxTime": %s000,\n\t"compaction": {{"parents": [{{"minTime": %s000}}]}}\n}}' $(($(date +%s) - {days_old} * 86400 - 600)) $(date +%s) $(date +%s) > "$D/01ABC/meta.json"
printf '{{"minTime": %s000}}' $(date +%s) > "$D/01ABD/meta.json"'''
        there = "return 1" if args is None else f'echo "{args}"'
        said = self.run_part(f'''D="$INSTALL_DIR/volume"; mkdir -p "$D"; {block}
docker() {{ case "$*" in
  *"join .Args"*) {there} ;; *".Mounts"*) {"return 1" if args is None else 'echo "$D"'} ;;
  "volume ls "*) [ -z "${{VOLUME:-}}" ] || printf "$VOLUME" ;; "volume inspect "*) echo "$D" ;; "info "*) echo "${{ROOT_OF:-$INSTALL_DIR}}" ;; *) return 1 ;; esac; }}
df() {{ printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/sda1 1 1 %s 1%% /\n' "${{FREE:-209715200}}"; }}
timeout() {{ shift; "$@"; }}
REPO_ROOT="{SCRIPTS.parent}"; {first}
BUNDLED_PROMETHEUS="${{BUNDLED:-auto}}"; check_settings; BUNDLED_PROMETHEUS="${{BUNDLED:-true}}"; limit_prometheus; tell_notes; echo "$D_AQUILA_PROMETHEUS_DAYS/$D_AQUILA_PROMETHEUS_MOST"''',
            before=before, fails=fails, **{"D_AQUILA_PROMETHEUS_DAYS": "", "D_AQUILA_PROMETHEUS_MOST": "", **settings})
        return (*(said.splitlines()[-1].split("/") if not fails else ("", "")), said)

    def test_a_new_installation(self):
        days, most, said = self.limits(None, None)
        self.assertEqual((days, most), ("15", "40GB"))
        self.assertIn("keeps its measurements for 15 days, at most 40GB. Now they take 0MB and go back 0 days, and 200GB are free", said)
        self.assertIn("sudo D_AQUILA_PROMETHEUS_DAYS=60 D_AQUILA_PROMETHEUS_MOST=100GB bash scripts/install.sh", said)
        self.assertIn("측정값을 15일 동안, 최대 40GB까지 보관합니다.", said)

    def test_an_installation_without_a_limit(self):
        days, most, said = self.limits()
        self.assertEqual((days, most), ("15", "40GB"))
        self.assertIn("take 2MB and go back 9 days", said)

    def test_300_days_that_are_there_stay(self):
        """Also where the program that made them is gone, and only its measurements are left."""
        self.assertEqual(self.limits(days_old=300)[0], "361")
        self.assertEqual(self.limits(None, 300, VOLUME="d-aquila_d-aquila-prometheus-data")[0], "361")

    def test_what_somebody_set_by_hand_stays(self):
        for args, wanted in (
            ("--storage.tsdb.retention.time=300d", ("300", "0")),
            ("--storage.tsdb.retention.time 1y --storage.tsdb.retention.size=2TB", ("365", "2TB")),
            ("--storage.tsdb.retention=90d", ("90", "0")),
            ("--storage.tsdb.retention.size=500GB", ("9999", "500GB")),
            ("--storage.tsdb.retention.time=7d --storage.tsdb.retention.size=1.5TB", ("7", "0")),
            ("--storage.tsdb.retention.time=100y", ("9999", "0")),  # For ever, as people write it. The settings take four digits.
            # That is what it has without .env. Nobody chose it.
            ("--storage.tsdb.retention.time=15d --storage.tsdb.retention.size=0", ("15", "40GB")),
            ("--storage.tsdb.retention.time=soon", ("15", "40GB")),
        ):
            with self.subTest(args):
                self.assertEqual(self.limits(f"{OWN} {args}")[:2], wanted)

    def test_it_is_chosen_once(self):
        """The next update finds it in .env and says nothing, whatever the disk is like by then."""
        for kept in (("15", "40GB"), ("400", "0"), ("60", "100GiB")):
            days, most, said = self.limits(days_old=390, before=f"D_AQUILA_PROMETHEUS_DAYS='{kept[0]}'\nD_AQUILA_PROMETHEUS_MOST='{kept[1]}'\n", FREE="1000")
            self.assertEqual((days, most, said.strip()), ("", "", "/"))  # Then the lines in .env stay as they are.

    def test_whoever_asks_gets_it(self):
        old = "D_AQUILA_PROMETHEUS_DAYS='15'\nD_AQUILA_PROMETHEUS_MOST='40GB'\n"
        self.assertEqual(self.limits(before=old, D_AQUILA_PROMETHEUS_DAYS="60")[:2], ("60", "40GB"))
        self.assertEqual(self.limits(before=old, D_AQUILA_PROMETHEUS_MOST="100GB")[:2], ("15", "100GB"))
        days, most, said = self.limits(D_AQUILA_PROMETHEUS_MOST="0")
        self.assertEqual((days, most), ("15", "0"))
        self.assertIn("without a limit for the room they take", said)
        self.assertEqual(self.limits(D_AQUILA_PROMETHEUS_DAYS="60")[:2], ("60", "40GB"))

    def test_what_somebody_changed_by_hand_later_stays_as_well(self):
        """.env had its lines already when the line in docker-compose.yml was changed. The update writes that file anew."""
        old = "D_AQUILA_PROMETHEUS_DAYS='{}'\nD_AQUILA_PROMETHEUS_MOST='{}'\n"
        for kept, runs, wanted in (
            (("15", "40GB"), "--storage.tsdb.retention.time=300d", ("300", "0")),
            (("15", "40GB"), "--storage.tsdb.retention.time=300d --storage.tsdb.retention.size=40GB", ("300", "40GB")),
            (("60", "900GB"), "--storage.tsdb.retention.time=30d --storage.tsdb.retention.size=1TB", ("60", "1TB")),
            (("15", "40GB"), "--storage.tsdb.retention.time=15d --storage.tsdb.retention.size=1.5TB", ("15", "0")),
        ):
            with self.subTest(runs):
                days, most, said = self.limits(f"{OWN} {runs}", days_old=290, before=old.format(*kept))
                self.assertEqual((days, most), wanted)
                self.assertIn("It runs with more than .env said", said)
                self.assertIn("take 2MB and go back 290 days", said)
        for kept, runs in (
            (("15", "40GB"), "--storage.tsdb.retention.time=15d --storage.tsdb.retention.size=40GB"),
            (("60", "0"), "--storage.tsdb.retention.time=30d --storage.tsdb.retention.size=1TB"),
            (("60", "2048MB"), "--storage.tsdb.retention.time=60d --storage.tsdb.retention.size=2GiB"),
            (("9999", "0"), "--storage.tsdb.retention.time=100y"),  # Taken over the last time, and it was not started anew since.
        ):
            with self.subTest(runs):
                self.assertEqual(self.limits(f"{OWN} {runs}", days_old=290, before=old.format(*kept))[2].strip(), "/")

    def test_whoever_asks_may_also_ask_for_less(self):
        old, runs = "D_AQUILA_PROMETHEUS_DAYS='15'\nD_AQUILA_PROMETHEUS_MOST='40GB'\n", f"{OWN} --storage.tsdb.retention.time=300d --storage.tsdb.retention.size=1TB"
        self.assertEqual(self.limits(runs, before=old, D_AQUILA_PROMETHEUS_DAYS="60", D_AQUILA_PROMETHEUS_MOST="50GB")[:2], ("60", "50GB"))
        self.assertEqual(self.limits(runs, before=old, D_AQUILA_PROMETHEUS_DAYS="60")[:2], ("60", "1TB"))  # Nobody said anything about the size.
        self.assertEqual(self.limits(runs, before=old, D_AQUILA_PROMETHEUS_MOST="50GB")[:2], ("300", "50GB"))

    def test_what_cannot_be_measured_is_left_alone(self):
        for name, first, more in (
            ("the free room", "df() { return 1; };", {}),
            ("a strange answer about it", "df() { echo; echo a b c d; };", {}),
            ("what they take", "du() { return 1; };", {}),
            ("nothing of the blocks can be read", 'rm "$D"/*/meta.json;', {}),
            ("a folder that is not there", 'rm -r "$D";', {}),
            ("two of them", "", {"args": None, "VOLUME": "a_d-aquila-prometheus-data\nb_d-aquila-prometheus-data"}),
        ):
            with self.subTest(name):
                days, most, said = self.limits(first=first, **more)
                self.assertEqual((days, most), ("", ""), said)
                self.assertIn("so nothing limits it", said)

    def test_what_somebody_asked_for_counts_all_the_same(self):
        days, most, said = self.limits(first='rm -r "$D";', D_AQUILA_PROMETHEUS_DAYS="60")
        self.assertEqual((days, most), ("60", ""))
        self.assertNotIn("Now they take", said)

    def test_a_file_that_vanishes_meanwhile(self):
        """Prometheus goes on writing while it is measured. Then it is measured again."""
        again = 'du() { command du "$@"; [ -e "$D/seen" ] || { : > "$D/seen"; return 1; }; };'
        self.assertEqual(self.limits(first=again)[1], "40GB")

    def test_the_prometheus_of_somebody_else(self):
        self.assertEqual(self.limits(BUNDLED="false")[2].strip(), "/")

    def test_what_prometheus_would_not_understand(self):
        for wrong in ({"D_AQUILA_PROMETHEUS_DAYS": "60d"}, {"D_AQUILA_PROMETHEUS_DAYS": "0"}, {"D_AQUILA_PROMETHEUS_MOST": "100"}, {"D_AQUILA_PROMETHEUS_MOST": "lots"}):
            with self.subTest(wrong):
                self.assertIn("ERROR: D_AQUILA_PROMETHEUS_", self.limits(fails=True, **wrong)[2])
                self.assertIn("ERROR: D_AQUILA_PROMETHEUS_", self.limits(fails=True, before="".join(f"{name}={value}\n" for name, value in wrong.items()))[2])

    def test_it_is_written_down_and_handed_on(self):
        said = self.run_part(f'''docker() {{ return 1; }}; id() {{ return 1; }}; findmnt() {{ :; }}; MODE=full; D_AQUILA_PROMETHEUS_DAYS=60 D_AQUILA_PROMETHEUS_MOST=100GB
write_env > /dev/null; cat "$INSTALL_DIR/.env"''')
        self.assertIn("D_AQUILA_PROMETHEUS_DAYS='60'\nD_AQUILA_PROMETHEUS_MOST='100GB'\n", said)
        compose = (Path(SCRIPTS).parent / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("--storage.tsdb.retention.time=${D_AQUILA_PROMETHEUS_DAYS:-15}d", compose)
        self.assertIn("--storage.tsdb.retention.size=${D_AQUILA_PROMETHEUS_MOST:-0}", compose)
        # Watching only takes the same Prometheus.
        self.assertIn("file: docker-compose.yml\n      service: prometheus", (Path(SCRIPTS).parent / "docker-compose.monitor.yml").read_text(encoding="utf-8"))


class Back(Parts):
    KNOWS = "image: old\n- --storage.tsdb.retention.time=${D_AQUILA_PROMETHEUS_DAYS:-15}d\n- --storage.tsdb.retention.size=${D_AQUILA_PROMETHEUS_MOST:-0}"
    # Docker Compose says what it would start: the file with the settings of .env in it.
    CONFIG = r'''eval "$(declare -f compose | sed '1s/compose/start/')"
compose() { case "$*" in config) (set -a; . ./.env; eval "printf '%s\n' \"$(cat docker-compose.yml)\"") ;; *) start "$@" ;; esac; }'''

    def started(self, args: str, compose: str = "image: old", env: tuple[str, str] | None = None) -> tuple[bool, str]:
        """Whether the Prometheus is started again when the version from before comes back, and what is in .env afterwards. env: what was in it then."""
        docker = test_installer.WayBack.DOCKER.replace('"inspect -f {{.State.Running}} d-aquila-prometheus") echo false ;;',
            f'"inspect -f {{{{.State.Running}}}} d-aquila-prometheus") echo true ;; *"join .Args"*) echo "{args}" ;;')
        lines = "printf \"D_AQUILA_PROMETHEUS_DAYS='%s'\\nD_AQUILA_PROMETHEUS_MOST='%s'\\n\" {} {} >> \"$INSTALL_DIR/.env\"".format(*env) if env else ":"
        said = self.run_part(f"""{docker}\n{self.CONFIG}\ncat > "$INSTALL_DIR/docker-compose.yml" <<'EOT'\n{compose}\nEOT\n{lines}; update; go_back; echo ----; grep PROMETHEUS_ "$INSTALL_DIR/.env" || true""", WORKS="old new")
        said, limits = said.split("----\n")
        both = "compose up -d --no-build in" in said
        self.assertNotEqual(both, "compose up -d --no-build d-aquila in" in said, said)
        return both, limits.replace("D_AQUILA_PROMETHEUS_", "").replace("'", "").replace("\n", " ").strip()

    def test_a_version_that_does_not_know_the_limits_does_not_cut_them(self):
        self.assertEqual(self.started("--storage.tsdb.retention.time=300d"), (False, ""))
        self.assertEqual(self.started("--storage.tsdb.retention.size=300GB"), (False, ""))
        self.assertEqual(self.started("--storage.tsdb.retention.time=15d --storage.tsdb.retention.size=40GB"), (True, ""))
        self.assertEqual(self.started("--storage.tsdb.path=/prometheus"), (True, ""))

    def test_one_that_knows_them_gets_those_of_now(self):
        """Its own were chosen when less was there."""
        now = "--storage.tsdb.retention.time=60d --storage.tsdb.retention.size=100GB"
        self.assertEqual(self.started(now, self.KNOWS, ("15", "20GB")), (True, "DAYS=60 MOST=100GB"))
        self.assertEqual(self.started(now, self.KNOWS, ("90", "20GB")), (True, "DAYS=90 MOST=100GB"))
        self.assertEqual(self.started(now, self.KNOWS, ("15", "0")), (True, "DAYS=60 MOST=0"))
        self.assertEqual(self.started("--storage.tsdb.retention.time=60d --storage.tsdb.retention.size=0", self.KNOWS, ("60", "20GB")), (True, "DAYS=60 MOST=0"))
        self.assertEqual(self.started(now, self.KNOWS, ("60", "100GB")), (True, "DAYS=60 MOST=100GB"))
        self.assertEqual(self.started(now, self.KNOWS, ("90", "1TB")), (True, "DAYS=90 MOST=1TB"))

    def test_where_that_does_not_help_it_goes_on_as_it_is(self):
        self.assertEqual(self.started("--storage.tsdb.retention.time=300d", self.KNOWS), (False, ""))  # Nothing in .env to put them in place of.
        self.assertEqual(self.started("--storage.tsdb.retention.time=300d", "image: old\n- --storage.tsdb.retention.time=20d", ("15", "0"))[0], False)
        self.assertEqual(self.started("--storage.tsdb.retention.time=300d", "image: old\n- '--storage.tsdb.retention.time=1y'"), (True, ""))
