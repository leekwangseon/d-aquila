"""What happened on the servers, told by the lines of their logs.

Thirty-seven lines "Failed password for root from 10.0.0.5" are one event: somebody could not sign in, thirty-seven times. An event
has a kind and a few facts; the words for people are in the page. Nothing here runs a command or reads a file: d_aquila.py does that
and passes on the lines.

A line can be written by somebody who wants to mislead: the name that is typed into a login may hold a whole sentence of another
program. So the program that wrote a line decides how it is read, and names are cut and cleaned before anybody sees them.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
from bisect import bisect_left, bisect_right, insort
from collections import Counter, OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, tzinfo
from functools import lru_cache, wraps
from typing import Any, NamedTuple

from backend import care
from backend.hardware import expand_hosts


log = logging.getLogger("uvicorn.error")

HOUR, DAY = 3600, 86400
KEPT = 7 * DAY
# Everything is held in memory. Thousands of addresses that try passwords push out only each other, not the broken disk.
MOST_THINGS, MOST_LINES, MOST_HOSTS = 300, 20, 2000
MOST_MARKS, MOST_MARKS_IN_ALL = 5000, 60000
MOST_EVENTS, MOST_ORDINARY, MOST_HARMLESS = 300, 200, 50000
LONGEST_LINE, LONGEST_TEXT, LONGEST_COMMAND, LONGEST_NAME = 2000, 200, 120, 64
# Names of services are compared, so they are cut only for the page. systemd allows them no more than this.
LONGEST_UNIT = 255
PIECES = 48
MANY_REFUSALS, SEVERAL_NAMES = 10, 3
MANY_IN_AN_HOUR = 5
# smartd looks at the disks every half hour, and says each time that one is still too hot. Nobody says when it is not any more.
QUIET_DISK = 3 * HOUR
# What a service said so many seconds before it failed tells why it did.
LAST_WORDS = 120

LEVELS = ("bad", "warn", "info")
# kind: (topic, level, the facts that make it the same event when it happens again)
KINDS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "login_refused": ("security", "info", ("from",)),
    "login_guessed": ("security", "bad", ("from", "user")),
    "login": ("security", "info", ("user", "from")),
    "admin_command": ("security", "info", ("user",)),
    "admin_refused": ("security", "warn", ("user", "why")),
    "account_changed": ("security", "info", ("user", "what")),
    "started": ("system", "info", ()),
    "crashed": ("system", "bad", ()),
    "out_of_memory": ("system", "warn", ("program",)),
    "program_crashed": ("system", "warn", ("program",)),
    "task_hung": ("system", "bad", ("program",)),
    "kernel_trouble": ("system", "bad", ("what",)),
    "clock_wrong": ("system", "warn", ()),
    "disk_full": ("storage", "bad", ("place", "program")),
    "service_failed": ("service", "bad", ("service",)),
    "service_restarts": ("service", "warn", ("service",)),
    "disk_error": ("hardware", "bad", ("disk",)),
    "memory_error": ("hardware", "warn", ("place",)),
    "device_error": ("hardware", "warn", ("place",)),
    "gpu_error": ("hardware", "warn", ("place", "xid", "what")),
    "driver_mismatch": ("hardware", "warn", ()),
    "too_hot": ("hardware", "warn", ()),
    "file_system_error": ("storage", "bad", ("device",)),
    "path_lost": ("storage", "warn", ()),
    "storage_silent": ("storage", "bad", ("server",)),
    "storage_evicted": ("storage", "warn", ("target",)),
    "client_dropped": ("storage", "warn", ()),
    "cable_out": ("network", "warn", ("card",)),
    "card_trouble": ("network", "warn", ("card",)),
    "table_full": ("network", "warn", ("what",)),
    "accounts_silent": ("security", "warn", ()),
    "node_silent": ("jobs", "bad", ()),
    "node_out": ("jobs", "warn", ("nodes", "what")),
    "conf_differs": ("jobs", "warn", ()),
    "slurm_apart": ("jobs", "warn", ("what",)),
    "trust_lost": ("jobs", "warn", ()),
    "problem": ("system", "bad", ()),
    "other_error": ("service", "warn", ("program", "text")),
    "other_warning": ("service", "info", ("program", "text")),
}

# The list of NVIDIA says which numbers mean the card or its driver, and which usually come from the program of a user.
XID_BAD = {46, 48, 61, 62, 64, 74, 79, 92, 95, 109, 110, 119, 120, 121, 136, 140, 143}
XID_OF_PROGRAMS = {13, 31, 43, 45, 68, 69}


# ---------------------------------------------------------------------------
# Lines
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Line:
    time: float
    host: str
    source: str  # The program that wrote it.
    text: str
    priority: int | None = None  # 0 to 7, the way syslog counts. A file does not tell it.
    process: str = ""
    unit: str = ""  # The service that a line of systemd is about,
    owner: str = ""  # and the one whose program wrote the line.
    boot: str = ""
    again: int = 1  # rsyslog writes "message repeated 5 times" instead of five lines.
    doubtful: bool = False  # Written by an ordinary person, who can say what he likes.
    by_kernel: bool = False  # A program sent it through the kernel. systemd does so while the journal does not run, and containers always do.
    number: int = 0  # Windows gives every sentence a number, and the names in it apart from it.
    values: tuple[str, ...] = ()


# Colours of a terminal, and signs that nobody sees, that turn the direction of writing around, or that are only half of one.
COLOUR = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
UNSEEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\ud800-\udfff]")


def clean(text: Any, most: int = LONGEST_NAME) -> str:
    return " ".join(UNSEEN.sub("", COLOUR.sub("", str(text))).split())[:most]


def short_name(host: str) -> str:
    """node01.example.com -> node01. An address stays whole."""
    return host if re.fullmatch(r"[\d.]+|.*:.*", host) else host.split(".")[0]


SECRET_WORD = r"(?:pass(?:w(?:or)?d|phrase|code)?|pwd|secret|token|api[-_]?key|credentials?)"
SECRET = r"""(?:'[^']*'|"[^"]*"|(?:\\.|[^\s\\])+)"""
SECRETS = [
    re.compile(rf"(?P<keep>{before}){secret}", flags)
    for before, secret, flags in (
        # PASSWORD=..., but not PWD=..., which is the folder where a command of sudo was typed.
        (rf"\b(?!(?:OLD)?PWD=)\w{{0,40}}?{SECRET_WORD}\w{{0,40}}=", SECRET, re.I),
        (rf"(?<!\S)--?[\w-]{{0,40}}?{SECRET_WORD}[\w-]{{0,40}}[=\s]\s*", SECRET, re.I),
        (rf"""["']\w{{0,40}}?{SECRET_WORD}\w{{0,40}}["']\s*:\s*""", SECRET, re.I),
        (r"(?:\b\w{0,40}?pw=|(?<!\S)--?\w{0,40}?pw[=\s]\s*)", SECRET, re.I),
        (r"\b(?:authorization|[\w-]{0,40}token|x-api-key):\s*(?:(?:basic|bearer|digest|token)\s+)?", SECRET, re.I),
        (r"\bidentified\s+by\s+(?:password\s+)?", SECRET, re.I),
        (r"://[^\s:/@]{0,100}:", r"[^\s/]+(?=@)", 0),
        # Programs with a short word for it.
        (r"\b(?:mysql|mariadb)\S*\s(?:.*?\s)?-p", SECRET, 0),
        (r"\b(?:sshpass|useradd|usermod|racadm|ilorest|ipmi-\w+|ipmipower|(?:docker|podman)\s+login)\s(?:.*?\s)?-p\s*", SECRET, 0),
        (r"\bipmitool\s(?:.*?\s)?-P\s*", SECRET, 0),
        (r"\b(?:ipmitool|racadm|mysqladmin)\s.*?\bpassword\s+(?:\d+\s+)?", SECRET, re.I),
        (r"\bldap\w+\s(?:.*?\s)?-w\s*", SECRET, 0),
        (r"\bslappasswd\s(?:.*?\s)?-s\s*", SECRET, 0),
        (r"\bredis-cli\s(?:.*?\s)?-a\s*", SECRET, 0),
        (r"\bhtpasswd\s+-\w*b.*\s", SECRET + r"$", 0),
        (r"\bcurl\s(?:.*?\s)?(?:-\w*[uU]|--user|--proxy-user)[\s=]*[^\s:]+:", SECRET, 0),
        (r"\s-U\s*[^\s%]+%", SECRET, 0),
        (r"\becho\s+(?:-\w+\s+)?", SECRET + r"(?=\s*\|.*(?:passwd|sudo|kinit))", 0),
        # sudo cuts a very long command into several lines. Nobody can tell what the rest of it belongs to.
        (r"^\s*\S+ : \(command continued\) ", r".+", re.S),
    )
]
MAY_HOLD_SECRET = re.compile(r"pass|pwd|pw\b|secret|token|api.?key|credential|authorization|identified|://|\s-[pPwauUs]|\becho\b|\(command continued", re.I)


def hide_secrets(text: str) -> str:
    """A command that was typed with a password stands in the log with it. Nobody has to read it here."""
    if MAY_HOLD_SECRET.search(text):
        for pattern in SECRETS:
            text = pattern.sub(lambda found: found["keep"] + "***", text)
    return text


def proper_text(text: str) -> str:
    return UNSEEN.sub("", COLOUR.sub("", hide_secrets(text[: 4 * LONGEST_LINE]))).rstrip()[:LONGEST_LINE]


def whole_number(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


SYSTEM_FOLDERS = ("/usr/", "/bin/", "/sbin/", "/lib/", "/opt/", "/host/usr/")
# They are started by everybody, work with the rights of root, and are gone before the journal could look at them.
GONE_AT_ONCE = {"sudo", "su", "passwd"}


def is_believed(name: str) -> bool:
    """Do the rules below read more into the lines of this program than that it wrote them?"""
    return name in KNOWN or name in GOODBYE or name.startswith("(")


# The part of sssd that asks the server for the accounts. Some versions write the name of its domain into its own: be[example.com], sssd[be[example.com]].
SSSD_PART = re.compile(r"(?:sssd\[)?be\[.*")


def plain_name(name: str) -> str:
    return "sssd_be" if SSSD_PART.fullmatch(name) else name


def writer_of(item: dict[str, Any]) -> tuple[str, bool]:
    """The program that wrote a line of the journal, and whether it may be somebody who only calls himself so.

    Everybody on a server can write a line and say that he is "sshd". What begins with _ was added by the journal itself.
    """
    said, real = plain_name(str(item.get("SYSLOG_IDENTIFIER") or "")), str(item.get("_COMM") or "")
    if item.get("_TRANSPORT") == "kernel":
        return said or "kernel", False
    path, user = str(item.get("_EXE") or ""), whole_number(item.get("_UID")) or 0
    proper = (path.startswith(SYSTEM_FOLDERS) and path.rsplit("/", 1)[-1] in {said, "systemd-executor"}) if path else said in GONE_AT_ONCE
    proper = proper or item.get("_SYSTEMD_UNIT") == f"{said}.service"  # slurmctld can lie in a folder that all servers share.
    # The account of a web server is no person. But whoever broke into it would like to speak for sshd.
    doubtful = not proper and (user >= 1000 or (user > 0 and is_believed(said)))
    if said == "kernel" or (doubtful and is_believed(said)):
        return "" if is_believed(real) else real, doubtful
    return said or real, doubtful


def of_systemd(item: dict[str, Any], text: str) -> bool:
    """A line of systemd about a service. Its child that is about to become the program of the service writes some as well. Newer versions call it (sshd).

    Everybody can send such names with a line, but only systemd puts somebody into a service. A program that is in one already could still say
    what it likes. So when the journal was too slow to see systemd in the child, only what systemd really says there is believed.
    """
    name, unit, path = str(item.get("SYSLOG_IDENTIFIER") or ""), item.get("UNIT"), str(item.get("_EXE") or "")
    if not unit or not (name == "systemd" or name.startswith("(")):
        return False
    seen = path.startswith(SYSTEM_FOLDERS) and path.endswith(("/systemd", "/systemd-executor"))
    usual = ON_THE_WAY.match(text) or HARMLESS_LINES["systemd"].match(text)
    return not whole_number(item.get("_UID")) or (item.get("_SYSTEMD_UNIT") == unit and (seen or usual is not None))


def kept_back(item: dict[str, Any]) -> float:
    """For how many seconds the kernel held a line until the journal came to fetch it."""
    came, written = whole_number(item.get("__MONOTONIC_TIMESTAMP")), whole_number(item.get("_SOURCE_MONOTONIC_TIMESTAMP"))
    return 0.0 if came is None or written is None else (came - written) / 1e6


def from_journal(item: dict[str, Any], host: str) -> Line | None:
    """A line the way "journalctl -o json" gives it."""
    text, time = item.get("MESSAGE"), whole_number(item.get("__REALTIME_TIMESTAMP"))
    if isinstance(text, list):
        # The numbers of its bytes when it is no proper text, or several texts.
        numbers = all(isinstance(part, int) and 0 <= part < 256 for part in text)
        text = bytes(text).decode("utf-8", "replace") if numbers else "\n".join(str(part) for part in text)
    text, boot = proper_text(str(text or "")), str(item.get("_BOOT_ID") or "")
    if time is None or not text:
        return None
    container = clean(item.get("CONTAINER_NAME") or "")
    if container:
        # It can call itself sshd without being the one of this server. And docker marks as an error whatever a program writes on its second way out.
        return Line(time / 1e6, host, container, text, said_priority(text) or 6, boot=boot, doubtful=True)
    if of_systemd(item, text):
        source, doubtful, process, unit = "systemd", False, "1", str(item["UNIT"])
    else:
        (source, doubtful), process, unit = writer_of(item), str(item.get("_PID") or item.get("SYSLOG_PID") or ""), ""
    by_kernel = item.get("_TRANSPORT") == "kernel" and source != "kernel"
    if by_kernel:
        # A system without a memory for what was fetched before, such as WSL, reads the same old lines again after every start.
        doubtful, process = kept_back(item) > 60, "1" if source == "systemd" else process
    return Line(time / 1e6, host, clean(source) or "?", text, whole_number(item.get("PRIORITY")), process, unit, str(item.get("_SYSTEMD_UNIT") or ""), boot, doubtful=doubtful, by_kernel=by_kernel)


MONTHS = {name: number for number, name in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
CLASSIC = re.compile(r"([A-Z][a-z]{2}) ([ \d]\d) (\d\d):(\d\d):(\d\d)(?:\.\d+)? (\S+) (.*)", re.S)
MODERN = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)) (\S+) (.*)", re.S)
PROGRAM = re.compile(r"(\S+?)(?:\[(\d+)\])?:(?: |$)(.*)", re.S)
REPEATED = re.compile(r"message repeated (\d+) times: \[ ?(.*)\]", re.S)
# rsyslog writes what cannot be printed as # and its number, counted by eights: #012 ends a line, #011 is a tab.
UNPRINTABLE = re.compile(r"#(0[0-3][0-7]|177)")
# The kernel counts the seconds since the start, and some systems write that into the file as well.
UPTIME = re.compile(r"\[ *\d+\.\d+\] ?")


@lru_cache(maxsize=2048)
def _minute(month: int, day: int, hour: int, minute: int, zone: tzinfo | None, latest: int) -> float | None:
    """A time without a year: the newest year in which it does not lie in the future."""
    for year in range(datetime.fromtimestamp(latest, zone).year + 1, 1970, -1):
        try:
            time = datetime(year, month, day, hour, minute, tzinfo=zone).timestamp()
        except ValueError:
            continue  # The 29th of February, which not every year has.
        if time <= latest:
            return time
    return None


def file_time(text: str, zone: tzinfo | None, now: float) -> tuple[float, str, str] | None:
    """(time, server, the rest) of a line in /var/log, or nothing when it does not begin with a time."""
    found = CLASSIC.match(text)
    if found and found[1] in MONTHS:
        # The clock of another server may be a little ahead of the one here. That does not make its lines a year old.
        latest = (int(now) // DAY + 2) * DAY
        time = _minute(MONTHS[found[1]], int(found[2]), int(found[3]), int(found[4]), zone, latest)
        return None if time is None else (time + int(found[5]), found[6], found[7])
    found = MODERN.match(text)
    try:
        return (datetime.fromisoformat(found[1]).timestamp(), found[2], found[3]) if found else None
    except ValueError:
        return None


def from_file(time: float, host: str, rest: str) -> Line:
    """A line of /var/log/messages and its neighbours, after its time and server."""
    found = PROGRAM.match(rest)
    source, process, text = (found[1], found[2] or "", found[3]) if found else ("", "", rest)
    source, text = plain_name(source), UNPRINTABLE.sub(lambda sign: chr(int(sign[1], 8)), text)
    again = 1
    repeated = REPEATED.fullmatch(text)
    if repeated:
        again, text = int(repeated[1][:6]), repeated[2]
    if source == "kernel":
        text = UPTIME.sub("", text, count=1)
    text = proper_text(text)
    return Line(time, short_name(clean(host)), clean(source) or "?", text, said_priority(text), process=process, again=again)


SAYS_ERROR = re.compile(r"(?:\S+: )?(?:error|fatal|critical|alert|emergency|panic)\s?:|LustreError:|<error>|.{0,60}\blevel=(?:error|fatal|panic)\b", re.I)
SAYS_WARNING = re.compile(r"(?:\S+: )?warn(?:ing)?\s?:|<warn>|.{0,60}\blevel=warn(?:ing)?\b", re.I)


def said_priority(text: str) -> int | None:
    """How bad a program itself calls its line. Only the first word counts: "0 errors" and the name of a file say nothing."""
    return 3 if SAYS_ERROR.match(text) else 4 if SAYS_WARNING.match(text) else None


def from_windows(row: dict[str, Any], host: str) -> Line | None:
    """A row of the event log of Windows, with the time in milliseconds since 1970."""
    time, number = whole_number(row.get("Time")), whole_number(row.get("Id"))
    if time is None or number is None:
        return None
    priority = {1: 2, 2: 3, 3: 4}.get(whole_number(row.get("Level")) or 0, 6)
    text = proper_text(f"{number}: {str(row.get('Message') or '').strip()}")
    values = row.get("Values") if isinstance(row.get("Values"), list) else []
    return Line(time / 1000, host, clean(row.get("ProviderName") or "") or "?", text, priority, number=number, values=tuple(str(value) for value in values))


# ---------------------------------------------------------------------------
# What the sentences of the programs mean
# ---------------------------------------------------------------------------


class Rule(NamedTuple):
    kind: str
    pattern: re.Pattern[str]
    facts: dict[str, Any]


def rules(*rows: tuple[str, str] | tuple[str, str, dict[str, Any]]) -> list[Rule]:
    """(kind, how the sentence begins, more facts). The groups of the pattern are the facts, see facts_of.

    A fact that begins with _ is not for the page. _over: the sentence says that it has ended. _more: it belongs to another sentence of
    the same moment, and is counted only when that one is missing. _level: how bad it is, when that is not the same for the whole kind.
    """
    return [Rule(row[0], re.compile(row[1], re.S), row[2] if len(row) > 2 else {}) for row in rows]


PCI = r"(?:[0-9a-f]{4}:)?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]"
CARD = r"(?P<card>[\w.-]+)"
# mlx5_core 0000:5e:00.0 ens1f0: Link down - igb 0000:01:00.0 eno1: igb: eno1 NIC Link is Down - e1000e: eno1 NIC Link is Down
LINK = rf"(?:\S+ (?P<_address>\S+) {CARD}: (?:\w+: )?(?:[\w.-]+ )?|\w+: (?!SATA |PCIe )(?P<card2>[\w.-]+):? )(?:NIC )?[Ll]ink(?: is)? "
GPU = r"(?:PCI:)?(?P<gpu>[0-9a-f]+(?::[0-9a-f]+)+)(?:\.\d)?"
# The answer of a disk of Lustre to a wish. Newer versions name the server at the end, older ones at the beginning.
LUSTRE_ANSWER = r"LustreError: 11-0: (?P<{name}>[\w.@-]+?)-(?:osc|mdc|lwp|osp)-\S+: (?:Communicating with \S+, )?operation "
# The place in the program that wrote a line of Lustre: 4242:0:(ldlm_lockd.c:257:expired_lock_main())
LUSTRE_SPOT = r"(?:\d+:\d+:\(\S+\(\)\) )?"
# amdgpu 0000:83:00.0: amdgpu: ...
AMD = rf"amdgpu (?P<place>{PCI}): (?:amdgpu: )?"
NOT_CONNECTED = r"(?:\w+_connect\b|\w+ .*?\bfailed(?:: rc =| with) -(?:107|108|19)\b)"
KERNEL = rules(
    ("out_of_memory", r"(?:(?:Memory cgroup out|Out) of memory(?: \(\w+\))?: )?Kill(?:ed)? process (?P<pid>\d+) \((?P<program>.+?)\)(?:,| |$)"),
    ("program_crashed", r"(?:traps: )?(?P<program>.+?)\[(?P<pid>\d+)\]:? (?:segfault at |general protection |trap |bad frame |unhandled .{0,60}fault)"),
    ("task_hung", r"INFO: task (?P<program>.+?):\d+ (?:<\w+> )?(?:is )?blocked (?:for more than \d+ seconds|on )"),
    ("task_hung", r"(?:NMI )?(?:watchdog: )?BUG: soft lockup - CPU#\d+ stuck for \d+s! \[(?P<program>.+?):\d+\]"),
    ("task_hung", r"(?:rcu: )?INFO: rcu_\w+ (?:self-detected stall|detected (?:expedited )?stalls) on "),
    ("kernel_trouble", r"(?P<what>(?:Kernel panic - |BUG: |Oops\b|kernel BUG at |Unable to handle kernel |Internal error: |(?:NMI )?watchdog: Watchdog detected hard LOCKUP"
                       r"|(?:general protection fault|invalid opcode|divide error|stack segment)\b[^\[]*\[#\d+\]"
                       # Lustre and ZFS stop a part of the kernel when they find something that cannot be.
                       r"|LustreError: \d+:\d+:\(\S+\(\)\) (?:LBUG|ASSERTION\(.*\) failed)|VERIFY3?\w*\(.*\) failed|PANIC(?:: | at )).*)"),

    ("disk_error", r"(?:\w+: )?(?:I/O|critical medium|timeout|device offline) error, dev (?P<disk>[\w-]+), sector \d+(?: op \S*?\((?P<op>\w+)\))?"),
    ("disk_error", r"Buffer I/O error on dev(?:ice)? (?P<disk>[\w-]+), logical block \d+(?:, (?:lost )?\w+ page (?P<op>\w+))?", {"_more": True}),
    ("disk_error", r"sd \S+ \[(?P<disk>sd[a-z]+)\] .*?(?:Sense Key : (?:Medium|Hardware) Error|Add\. Sense: Unrecovered read error)", {"_more": True}),
    ("disk_error", r"sd \S+: (?:\[(?P<disk>sd[a-z]+)\] )?(?:rejecting I/O to (?:offline|dead) device|Device offlined)"),
    ("disk_error", r"nvme (?P<disk>nvme\d+): (?:I/O (?:tag )?\d+ .*\btimeout\b|controller is down|Device not ready|Disabling device after reset failure|Removing after probe failure)", {"what": "timeout"}),
    ("disk_error", r"(?P<disk>nvme\d+(?:c\d+)?n\d+): (?:(?P<op>Read|Write)|I/O Cmd)\(0x\w+\) @ LBA \d+", {"_more": True}),
    ("disk_error", r"(?P<disk>ata\d+(?:\.\d+)?): (?:failed command: (?P<op>[A-Z]+)|exception Emask|failed to IDENTIFY|qc timeout|revalidation failed|disable|COMRESET failed|reset failed, giving up|limiting SATA link speed|(?:cmd|status:|error:|irq_stat|SError:) )", {"_more": True}),
    ("disk_error", r"md/raid\S*: (?:Disk failure on|Too many read errors, failing device) (?P<disk>[\w-]+)"),
    ("disk_error", r"md/raid\S*: (?:read error (?:not correctable|NOT corrected!!) \(sector \d+ on (?P<disk>[\w-]+)\)|(?P<disk2>[\w-]+): unrecoverable I/O read error)", {"what": "read"}),
    # A mirror that has to do without one of its disks says it only once, when it is put together at the start.
    ("disk_error", r"md: kicking non-fresh (?P<disk>[\w-]+) from array"),
    ("disk_error", r"md/raid\w*:(?P<disk>\w+): (?:(?:raid level \d+ )?active with (\d+) out of (?!\2 )\d+ |Cannot continue operation|not enough operational )"),
    ("disk_error", r"md: super_written gets error=", {"what": "write", "_more": True}),
    ("disk_error", r"megaraid_sas \S+: \d+ \([^)]*/(?:CRIT|FATAL|DEAD)\) - .*?\b(?P<disk>[PV]D \w+(?:/\d+)?)"),

    ("memory_error", r"EDAC \S+: \d+ (?P<type>CE|UE) .*?\bon (?:(?:unknown|any) memory|(?P<place>.+?))(?: \(|$)"),
    ("device_error", rf"\S+ (?P<port>{PCI}): AER: (?:Multiple )?(?P<type>\w+)(?: \([\w-]+\))? error (?:message )?received(?:(?: from|:) (?P<place>{PCI}))?"),
    ("device_error", rf"\S+ (?P<place>{PCI}): (?:AER: )?PCIe Bus Error: severity=(?P<type>\w+)"),
    ("device_error", rf"\S+ (?P<place>{PCI}): (?:AER: )?\s*(?:device \[[0-9a-f:]+\] error status|\[ ?\d+\] |TLP Header|aer_\w+[:=]|Error of this Agent|can't recover|device recovery"
                     r"|(?:Root|Downstream) Port link has been reset|DPC: unmasked uncorrectable error)", {"_more": True}),
    ("device_error", rf"\S+ (?P<place>{PCI}): DPC: containment event", {"corrected": False}),
    # The card that all disks of a server hang on has stopped.
    ("device_error", r"(?P<place>mpt\dsas_cm\d+): (?:SAS host is non-operational|fault_state)", {"corrected": False}),
    ("device_error", rf"megaraid_sas (?P<place>{PCI}): (?:Found FW in FAULT state|Adapter is not responding)", {"corrected": False}),
    ("device_error", rf"(?:hpsa|smartpqi) (?P<place>{PCI}): (?:[Cc]ontroller lockup detected|controller is offline)", {"corrected": False}),
    ("gpu_error", r"NVRM: Xid \((?P<place>[^)]*)\): (?P<xid>154), .*\bto 0x0 \(None\)", {"_over": True}),
    ("gpu_error", r"NVRM: Xid \((?P<place>[^)]*)\): (?P<xid>\d+)"),
    # Some versions write this sentence in two or three lines. Where they stand apart, nobody knows which card it was.
    ("gpu_error", rf"NVRM: (?:The NVIDIA )?GPU (?:at )?{GPU}\b.{{0,120}}\bfallen off the bus", {"xid": 79}),
    ("gpu_error", r"NVRM: .{0,120}\bfallen off the bus", {"xid": 79}),
    ("gpu_error", rf"NVRM: (?:GPU {GPU}: )?(?:RmInitAdapter|rm_init_adapter) failed"),
    ("gpu_error", rf"nvidia(?:: probe of)? {GPU}:? (?:probe with driver nvidia )?failed with error", {"_more": True}),
    ("gpu_error", r"NVRM: None of the NVIDIA devices were initialized", {"_more": True}),
    # The switch between the cards of one server. All of them hang on it.
    ("gpu_error", r"nvidia-nvswitch\d+: SXid \((?P<place>[^)]*)\): (?P<sxid>\d+), Non-fatal", {"what": "switch", "_level": "warn"}),
    ("gpu_error", r"nvidia-nvswitch\d+: SXid \((?P<place>[^)]*)\): (?P<sxid>\d+), Fatal", {"what": "switch", "_level": "bad"}),
    ("gpu_error", r"nvidia-nvswitch\d+: SXid \((?P<place>[^)]*)\): (?P<sxid>\d+)", {"what": "switch", "_level": "warn", "_more": True}),
    ("gpu_error", AMD + r"(?:device lost from bus|GPU reset(?:\(\d+\))? failed|GPU Recovery Failed)"),
    ("gpu_error", AMD + r"(?:socket: .*)?\b[1-9]\d* (?:new )?uncorrectable hardware errors detected in (?!total)", {"what": "memory", "_level": "bad"}),
    ("gpu_error", AMD + r"ring \S+ timeout", {"what": "hang", "_level": "warn"}),
    ("gpu_error", r"\[drm:amdgpu_job_timedout\b.*?\*ERROR\* ring \S+ timeout", {"what": "hang", "_level": "warn"}),
    # A program read where nothing is, as a segfault is on the processor.
    ("gpu_error", AMD + r"\[\w+\] (?:(?:no-)?retry )?page fault", {"what": "program", "_level": "info"}),
    ("gpu_error", AMD + r"\s*(?:in (?:page|process)|for process|at address|\w*VM_L2_PROTECTION_FAULT_STATUS|Faulty UTCL2|MORE_FAULTS|WALKER_ERROR|PERMISSION_FAULTS|MAPPING_ERROR|RW: )",
     {"what": "program", "_level": "info", "_more": True}),
    ("driver_mismatch", r"NVRM: API mismatch: "),
    ("driver_mismatch", r"NVRM: (?:this kernel module has the version|make sure that this kernel module|components have the same version)", {"_more": True}),
    ("too_hot", r"(?:mce: )?(?P<what>CPU\d+): \w+ temperature (?:is )?above threshold"),
    # So hot that the server switches itself off.
    ("too_hot", r"thermal \S+: (?:\S+: )?critical temperature reached", {"off": True}),
    ("too_hot", r"reboot: HARDWARE PROTECTION shutdown \(Temperature too high\)", {"off": True}),
    ("too_hot", r"(?:mce: )?(?P<what>CPU\d+): \w+ temperature/speed normal", {"_over": True}),

    ("file_system_error", r"(?:EXT[234]|LDISKFS)-fs error \(device (?P<device>[^)\s]+)\)"),
    ("file_system_error", r"(?:EXT[234]|LDISKFS)-fs \((?P<device>[^)\s]+)\): (?:Remounting filesystem read-only|error count since last fsck|(?:warning: )?mounting fs with errors|I/O error while writing superblock"
                          r"|Delayed block allocation failed|This should not happen!! Data will be lost|previous I/O error to superblock detected)"),
    ("file_system_error", r"(?:EXT[234]|LDISKFS)-fs warning \(device (?P<device>[^)\s]+)\): \w+:\d+: I/O error "),
    ("file_system_error", r"Aborting journal on device (?P<device>\S+?)(?:-\d+)?\."),
    ("file_system_error", r"JBD2: (?:Detected IO errors while flushing file data on|(?:I/O error|Error -?\d+)(?: detected)? when updating journal superblock for) (?P<device>\S+?)(?:-\d+)?\.?$"),
    ("file_system_error", r"XFS \((?P<device>[^)\s]+)\): (?:Metadata (?:corruption|CRC error) detected|Internal error|Corruption (?:detected|of in-memory data)|Filesystem has been shut down"
                          r"|xfs_do_force_shutdown|[Ll]og I/O [Ee]rror|[Mm]etadata I/O [Ee]rror|Corruption of on-disk metadata|Failing async write|xfs_log_force: error|.* detected at .*Shutting down filesystem|Please unmount the filesystem|Unmount and run xfs_repair|First \d+ bytes of corrupted"
                          r"|writeback error on |log mount(?:/recovery)? failed)"),
    ("file_system_error", r"(?P<device>[\w-]+): writeback error on inode \d+"),
    ("file_system_error", r"BTRFS:? (?:error|critical) \(device (?P<device>[^):\s]+)(?:: state \w+)?\)"),
    ("file_system_error", r"(?:WARNING: )?Pool '(?P<device>[^']+)' has encountered an uncorrectable I/O failure"),
    # Whoever reaches the storage by several ways has lost one of them. Which one, only its number tells.
    ("path_lost", r"device-mapper: multipath: (?:\S+: )?Failing path (?P<_path>\S+?)\.?$"),
    ("path_lost", r"device-mapper: multipath: (?:\S+: )?Reinstating path (?P<_path>\S+?)\.?$", {"_over": True}),
    # "still trying" goes on until "OK". "timed out" is said for a program that does not wait. No line tells when the server answers again.
    ("storage_silent", r"(?:nfs|lockd|rpcbind): server (?P<server>\S+) not responding, timed out", {"_once": True}),
    ("storage_silent", r"(?:nfs|lockd|rpcbind): server (?P<server>\S+) not responding"),
    ("storage_silent", r"CIFS:? VFS: (?:\\\\|Server )(?P<server>[^\\\s]+) has not responded in \d+ seconds", {"_once": True}),
    ("storage_silent", r"(?:nfs|lockd|rpcbind): server (?P<server>\S+) OK", {"_over": True}),
    ("storage_silent", r"Lustre(?:Error)?: (?:[\d-]+: )?(?P<server>[\w.@-]+?)(?:-(?:osc|mdc|lwp|osp)-\S+)?: Connection to \S+ \(at \S+\) was lost"),
    # Whoever answers "no" is there. Only some of the answers mean that the disk of Lustre is not, and one that it is full.
    ("storage_silent", LUSTRE_ANSWER.format(name="server") + NOT_CONNECTED, {"_more": True}),
    ("disk_full", LUSTRE_ANSWER.format(name="place") + r".*?\bfailed(?:: rc =| with) -28\b"),
    ("storage_silent", r"Lustre: (?P<server>[\w.@-]+?)(?:-(?:osc|mdc|lwp|osp)-\S+)?: Connection restored to ", {"_over": True}),
    ("storage_evicted", r"LustreError: (?:[\d-]+: )?(?P<target>[\w.@-]+?)(?:-(?:osc|mdc|lwp|osp)-\S+)?: This client was evicted by "),
    # The same from the other side: this server holds the disks, and gave somebody up who did not answer.
    ("client_dropped", rf"LustreError: {LUSTRE_SPOT}### lock callback timer expired after \d+s: evicting client at (?P<client>\S+)"),
    ("client_dropped", rf"Lustre(?:Error)?: {LUSTRE_SPOT}[\w.@-]+: haven't heard from client \S+ \(at (?P<client>[^)]+)\) in \d+ seconds\. I think it's dead", {"_level": "info"}),

    ("cable_out", rf"{LINK}[Dd]own\b"),
    ("cable_out", rf"{LINK}[Uu]p\b", {"_over": True}),
    ("cable_out", rf"[\w.-]+: (?:\(slave {CARD}\): )?link status definitely down(?: for interface (?P<card2>[\w.-]+))?"),
    ("cable_out", rf"[\w.-]+: (?:\(slave {CARD}\): )?link status definitely up(?: for interface (?P<card2>[\w.-]+))?", {"_over": True}),
    ("cable_out", rf"IPv6: ADDRCONF\(NETDEV_\w+\): {CARD}: link is not ready", {"_if_up": True}),
    ("cable_out", rf"IPv6: ADDRCONF\(NETDEV_\w+\): {CARD}: link becomes ready", {"_over": True}),
    ("cable_out", rf"\S+ (?P<_address>{PCI}): Port module event: module \d+, Cable unplugged"),
    # The cable is in, but nobody knows yet whether the other end answers. A card that says "Link up" as well is believed only then.
    ("cable_out", rf"\S+ (?P<_address>{PCI}): Port module event: module \d+, Cable plugged", {"_over": True, "_plugged": True}),
    ("card_trouble", rf"\S+ (?P<_address>{PCI}): Port module event(?:\[error\])?: module \d+, Cable error", {"what": "cable"}),
    ("card_trouble", rf"\S+ (?P<_address>{PCI}): .*\bdevice's health compromised"),
    ("card_trouble", rf"\S+ (?P<_address>{PCI}):? {CARD}: (?:Detected Hardware Unit Hang|PCIe link lost)"),
    ("card_trouble", rf"NETDEV WATCHDOG: (?:CPU: \d+: )?{CARD} \(\S+\): transmit queue \d+ timed out"),
    ("card_trouble", rf"(?:\S+ (?P<_address>\S+) )?{CARD}(?: \(\S+\))?: NETDEV WATCHDOG: .*\btransmit queue \d+ timed out"),
    # New connections are thrown away, or servers do not find each other any more.
    ("table_full", r"nf_conntrack: .*\btable full\b.*\bdropping packet", {"what": "connections"}),
    ("table_full", r"(?:neighbour: )?\w+: neighbor table overflow", {"what": "neighbours"}),
)
# When Lustre is taken away, nobody waits for its servers any more. When it is connected again, they have answered.
MOUNTED = re.compile(r"Lustre: (?P<did>Mounted|Unmounted) (?P<name>\S+)-client")
# Lines that call themselves only a warning, or nothing at all, and after which something does not work any more.
SERIOUS = re.compile("|".join((
    # A disk that promised more room than there is has nothing left behind it, and takes no more writing.
    r"device-mapper: thin: \S+ switching pool to (?!write)",
)))
# A card of docker and its like comes and goes with every container.
VIRTUAL_CARD = re.compile(r"(?:veth|docker|br-|virbr|vnet|vif|tap|tun|cni|cali|flannel|cilium|lxc|lxd|podman|nerdctl|wg|vxlan|dummy|ifb|lo$)")
# The floppy drive that every virtual machine claims to have, the CD that the board management offers, and files that look like disks.
NO_DISK = re.compile(r"(?:fd|sr|loop|ram|zram|nbd)\d+")
# What stands on top of a disk, or before it. The line about the disk itself has the better name.
NEAR_DISK = re.compile(r"ata\d|dm-\d|md\d|$")

DUMPED = r".*?\bProcess (?P<pid>\d+) \((?P<program>.+?)\)"
PASSWORD_CHANGED = r"pam_unix\(\S+?:chauthtok\): password changed for (?P<user>\S+)"
# Device: /dev/sda [SAT], - Device: /dev/bus/0 [megaraid_disk_06] [SAT], - behind a RAID controller the name in brackets tells which disk it is.
SMART = r"Device: (?:\S+ \[(?P<disk>\w+_disk[\w#]+)\]|(?:\S*/)?(?P<disk2>[\w.:+-]+))(?: \[[^\]]*\])*, "
# The programs of Slurm believe each other because munge has signed what they say, with the time and a key that all servers share.
TRUST = (
    ("trust_lost", r".*?\bMunge decode failed: (?:Expired|Rewound) credential", {"what": "clock"}),
    ("trust_lost", r".*?\bMunge decode failed: Invalid credential", {"what": "key"}),
    ("trust_lost", r".*?\bMunge encode failed: Failed to access ", {"what": "off"}),
    ("trust_lost", r".*?\bMunge (?:de|en)code failed: "),
    ("trust_lost", r".*?\b(?:Check for out of sync clocks|(?:EN|DE)CODED: |Protocol authentication error|Invalid authentication credential|If munged is up, restart with|Failed to create MUNGE"
                   r"|cannot create auth context for auth/munge|has +authentication error)", {"_more": True}),
)
PROGRAMS: dict[str, list[Rule]] = {
    "useradd": rules(("account_changed", r"new user: name=(?P<user>[^,]+),", {"what": "made"})),
    "userdel": rules(("account_changed", r"delete user [`'](?P<user>[^']+)'", {"what": "removed"})),
    "usermod": rules(("account_changed", r"change user [`'](?P<user>[^']+)' password", {"what": "password"})),
    "passwd": rules(("account_changed", PASSWORD_CHANGED, {"what": "password"}), ("account_changed", r"password for [`'](?P<user>[^']+)' changed by ", {"what": "password"})),
    "chpasswd": rules(("account_changed", PASSWORD_CHANGED, {"what": "password"})),
    "login": rules(("account_changed", PASSWORD_CHANGED, {"what": "password"})),
    "su": rules(("admin_refused", r"FAILED SU \(to [^)]*\) (?P<user>\S+) on ", {"why": "password"})),
    "systemd-coredump": rules(("program_crashed", DUMPED + r" of user \d+ (?:dumped core|terminated abnormally)")),
    "abrt-hook-ccpp": rules(("program_crashed", DUMPED + r" of user \d+ killed by ")),
    "abrt-notification": rules(("program_crashed", DUMPED + r" (?:crashed in |of user \d+ (?:killed by |encountered ))")),
    "chronyd": rules(
        ("clock_wrong", r"System clock wrong by (?P<seconds>-?\d+(?:\.\d+)?) seconds"),
        ("clock_wrong", r"System clock was stepped by (?P<seconds>-?\d+(?:\.\d+)?) seconds", {"_over": True, "_more": True}),
        ("clock_wrong", r"Can't synchronise|(?:Forward|Backward) time jump detected"),
        ("clock_wrong", r"Selected source ", {"_over": True}),
    ),
    "smartd": rules(
        ("disk_error", SMART + r"(?:\d+ (?:Currently unreadable|Offline uncorrectable|Total unreadable)|FAILED SMART|Failed SMART|Self-Test Log error count increased|ATA error count increased"
                               r"|Critical Warning|SMART (?:Failure|Health Status))", {"what": "smart"}),
        ("too_hot", SMART + r"Temperature \d+ Celsius reached critical limit"),
    ),
    "mdadm": rules(
        ("disk_error", r"(?:Fail|FailSpare) event detected on md device \S+?, component device (?:/dev/)?(?P<disk>[\w-]+)"),
        ("disk_error", r"(?:DegradedArray|DeviceDisappeared|Fail\w*) event detected on md device (?:/dev/)?(?P<disk>[\w/-]+)"),
    ),
    "zed": rules(
        ("disk_error", r".*\bvdev(?:_path)?=(?:\S*/)?(?P<disk>[\w:.-]+).*\bvdev_state=(?:FAULTED|DEGRADED|UNAVAIL|REMOVED)"),
        ("disk_error", r".*\bvdev state changed\b.*(?:FAULTED|DEGRADED|UNAVAIL|REMOVED)"),
        ("disk_error", r".*\bclass=(?:io|checksum|data) .*\bvdev(?:_path)?=(?:\S*/)?(?P<disk>[\w:.-]+)", {"what": "read"}),
        ("disk_error", r".*\bclass=(?:delay|deadman) .*\bvdev(?:_path)?=(?:\S*/)?(?P<disk>[\w:.-]+)", {"what": "timeout"}),
        ("disk_error", r".*\bclass=(?:probe_failure|vdev\.\w+)\b(?:.*\bvdev(?:_path)?=(?:\S*/)?(?P<disk>[\w:.-]+))?"),
        # Without the name of a disk the whole pool is meant: files that cannot be read any more, or a pool that has stopped.
        ("file_system_error", r".*\bclass=(?:data|io_failure) (?:.*\bpool(?:_guid)?='?(?P<device>[^\s']+))?"),
    ),
    "multipathd": rules(("path_lost", r"(?P<_map>\S+): remaining active paths: (?P<_left>\d{1,6})\b")),
    "sssd_be": rules(("accounts_silent", r"Backend is offline"), ("accounts_silent", r"Backend is online", {"_over": True})),
    "nslcd": rules(
        ("accounts_silent", r"(?:\[\w+\] )?(?:<.*?> )?(?:no available LDAP server found|failed to bind to LDAP server )"),
        ("accounts_silent", r"(?:\[\w+\] )?(?:<.*?> )?connected to LDAP server ", {"_over": True}),
    ),
    "slurmctld": rules(
        ("node_silent", r".*?\bNodes (?P<nodes>\S+) not responding"),
        ("node_silent", r".*?\b[Nn]ode (?P<nodes>\S+) (?:now responding|returned to service)", {"_over": True, "_more": True}),
        # Slurm does not give a node any work that has less than slurm.conf says, or on which something went wrong around a job.
        ("node_out", r".*?\b[Nn]ode (?P<nodes>\S+) (?:has low real_memory size |state to INVAL with reason:.*?RealMemory)", {"what": "memory"}),
        ("node_out", r".*?\bnode (?P<nodes>\S+) state to INVAL with reason:.*?gres/gpu", {"what": "gpu"}),
        ("node_out", r".*?\b[Nn]ode (?P<nodes>\S+) (?:has low (?:socket|cpu)|state to INVAL with reason:.*?(?:CPU|thread))", {"what": "cpu"}),
        ("node_out", r".*?\bnode (?P<nodes>\S+) state to INVAL with reason:"),
        ("node_out", r".*?\bnode (?P<nodes>\S+) reason set to: Kill task failed", {"what": "stuck"}),
        ("node_out", r".*?\bnode (?P<nodes>\S+) reason set to: Prolog error", {"what": "prolog"}),
        ("node_out", r".*?\bnode (?P<nodes>\S+) reason set to: Epilog error", {"what": "epilog"}),
        ("node_out", r".*?\bnode (?P<nodes>\S+) state set to (?:IDLE|RESUME|UNDRAIN)\b", {"_over": True}),
        ("conf_differs", r".*?\bNode (?P<nodes>\S+) appears to have a different slurm\.conf"),
        ("slurm_apart", r".*?\b(?:failed to open persistent connection |Sending PersistInit msg: |DBD_\w+ failure: Connection |agent queue (?:filling|is full))", {"what": "accounts"}),
        ("slurm_apart", r".*?\bRegistering slurmctld at port \d+ with slurmdbd", {"what": "accounts", "_over": True}),
        *TRUST,
    ),
    "slurmdbd": rules(
        ("slurm_apart", r".*?\b(?:mysql_real_connect failed|unable to re-connect to as_mysql)", {"what": "database"}),
        ("slurm_apart", r"(?:slurmdbd: )?slurmdbd version \S+ started", {"what": "database", "_over": True}),
        *TRUST,
    ),
    "slurmd": rules(
        ("slurm_apart", r".*?\bUnable to register(?: with slurm controller\b|: Unable to contact slurm controller)", {"what": "controller"}),
        ("node_out", r".*?\[job (?P<job>\d+)\] prolog failed status=", {"what": "prolog"}),
        ("node_out", r".*?\[job (?P<job>\d+)\] epilog failed status=", {"what": "epilog"}),
        *TRUST,
    ),
    "slurmstepd": rules(
        ("out_of_memory", r".*?\bDetected \d+ oom[-_]kill event(?:\(s\))? in (?:StepId=|step )(?P<job>\d+)"),
        ("node_out", r".*?\*\*\* (?:JOB|STEP) (?P<job>\d+)\S* STEPD TERMINATED ON (?P<nodes>\S+) AT \S+ DUE TO JOB NOT ENDING WITH SIGNALS", {"what": "stuck"}),
        *TRUST,
    ),
}


def facts_of(found: re.Match[str]) -> dict[str, Any]:
    """The names in a sentence become facts of the event. Some have another name in the answer than in the pattern."""
    facts: dict[str, Any] = {}
    for name, value in found.groupdict().items():
        if not value or name == "pid":
            continue
        if name == "op":
            facts |= {"what": what} if (what := {"READ": "read", "WRITE": "write", "FLUSH": "write"}.get(value.upper())) else {}
        elif name == "type":
            facts["corrected"] = value == "CE" or value.lower().startswith("corr")
        elif name == "gpu":
            facts["place"] = f"PCI:{value}"
        elif name == "seconds":
            facts["seconds"] = round(float(value), 1)
        elif name in {"xid", "sxid"}:
            facts[name] = int(value[:6])
        else:
            name = {"port": "place"}.get(name, name.removesuffix("2"))
            facts[name] = clean(value, {"what": LONGEST_TEXT, "nodes": LONGEST_LINE}.get(name, LONGEST_NAME))
    return facts


SSH = {"sshd", "sshd-session", "sshd-auth"}
ADDRESS = r"(?P<from>\S+)"
ACCEPTED = re.compile(rf"Accepted (?P<how>\S+) for (?P<user>.+?) from {ADDRESS} port \d+")
BY_PASSWORD = ("password", "keyboard")
# How somebody was let in. For whatever else there is, the page says nothing.
HOW = {"password": "password", "keyboard": "password", "publickey": "key", "gssapi": "kerberos", "hostbased": "host"}
# What stands for one more password. The name can be a sentence with "from" in it, so the last address of the line is the true one.
TRIED = re.compile(rf"Failed (?P<how>password|keyboard-interactive\S*|gssapi\S*) for (?P<unknown>invalid user |illegal user )?(?P<user>.*) from {ADDRESS} port \d+(?: ssh2?)?")
# What also comes with a refusal, before or after it.
TURNED_AWAY = [re.compile(pattern) for pattern in (
    rf"Invalid user (?P<user>.*) from {ADDRESS}(?: port \d+)?",
    rf"(?:Connection (?:closed|reset) by|Disconnected from) (?:authenticating|invalid) user (?P<user>.*) {ADDRESS} port \d+",
    rf"(?:error: )?maximum authentication attempts exceeded for (?:invalid user )?(?P<user>.*) from {ADDRESS} port \d+(?: ssh2?)?",
    rf"error: PAM: .* for (?:illegal user |invalid user )?(?P<user>.*) from {ADDRESS}",
    rf"User (?P<user>.*) from {ADDRESS} not allowed because .*",
    r"error: Received disconnect from (?P<from>\S+?)(?: port \d+)?:\s?\d+: .*",
    rf"(?:fatal: )?Unable to negotiate with {ADDRESS} port \d+: .*",
    rf"ROOT LOGIN REFUSED FROM {ADDRESS}(?: port \d+)?",
    r"(?:fatal: )?Access denied for user (?P<user>.*) by PAM account configuration",
)]
PAM_REFUSED = re.compile(r"(?:pam_\w+\(\S+:auth\): authentication failure|PAM \d+ more authentication failures?); .*?\brhost=(?P<from>\S+)(?:\s+user=(?P<user>.*))?")
PAM_ACCEPTED = re.compile(r"pam_\w+\(\S+:auth\): authentication success;")

SUDO = re.compile(r"\s*(?P<user>.+?) : (?:(?P<said>.*?) ; )??(?:HOST|TTY|PWD|CHROOT|USER|GROUP|TSID|ENV|COMMAND)=.*", re.S)
NOT_ALLOWED = re.compile(r"NOT in sudoers|NOT authorized|(?:command|user) (?:NOT|not) allowed", re.I)
NO_PASSWORD = re.compile(r"incorrect password|authentication failure|account validation", re.I)
# A program ran sudo and could not type a password. Nobody has typed a wrong one.
NOBODY_ASKED = re.compile(r"password is required|no tty present|terminal is required|must have a tty", re.I)

UNIT = r"\S+\.(?:service|socket|mount|automount|swap|timer|path|target)"
FAILED = re.compile(rf"(?P<unit>{UNIT}): Failed with result '(?P<result>[\w-]+)'")
NOT_STARTED = re.compile(rf"Failed to (?:start|mount|listen on|activate swap|set up automount) (?:(?P<unit>{UNIT}) - )?(?P<name>.*?)\.?")
NOT_EVEN_TRIED = re.compile(rf"Dependency failed for (?:(?P<unit>{UNIT}) - )?(?P<name>.*?)\.?")
# A disk that the server should have at its start. Other things that it waits for, such as a serial line, are no disks.
NO_DEVICE = re.compile(r"Timed out waiting for device (?:\S+\.device - )?(?P<disk>(?:/dev/|dev-)(?:(?:disk|mapper|sd|nvme|vd|xvd|md|dm-)\S*?|[\w.-]+/[\w.-]+?))(?:\.device)?\.?")
RESTARTED = re.compile(rf"(?P<unit>{UNIT}): Scheduled restart job, restart counter is at \d+")
STARTED = re.compile(rf"(?:Started|Finished|Mounted|Listening on|Activated swap|Set up automount) (?:(?P<unit>{UNIT}) - )?(?P<name>.*?)\.?")
STOPPED = re.compile(rf"(?:Stopped|Unmounted|Closed) (?!target )(?:(?P<unit>{UNIT}) - )?(?P<name>.*?)\.?")
RESULT = re.compile(rf"(?P<unit>{UNIT}): (?:Succeeded|Deactivated successfully|Failed with result|Scheduled restart job|Consumed )")
# Older versions of systemd write "Started Slurm node daemon." without the name of the service, and a file does not add it. These run on the nodes of a cluster,
# and not on this server, which knows the names of its own.
USUAL_NAMES = {
    "Slurm node daemon": "slurmd.service", "Slurm controller daemon": "slurmctld.service", "Slurm DBD accounting daemon": "slurmdbd.service", "MUNGE authentication service": "munge.service",
    "NVIDIA Persistence Daemon": "nvidia-persistenced.service", "NVIDIA fabric manager service": "nvidia-fabricmanager.service", "D-aquila node-exporter": "node-exporter.service",
}
OUT_OF_MEMORY = re.compile(r"(?P<unit>\S+): A process of this unit has been killed by the OOM killer")
# Steps on the way to a failure, or remarks without one. The line that names the result comes a moment later, and counts.
ON_THE_WAY = re.compile(
    rf"(?P<unit>{UNIT}): (?:(?:Main|Control|Mount) process exited, code=|Start request repeated too quickly|(?:Start|Stop|Mounting|Unmounting|Stopping|State '\S+'|\S+ operation) (?:operation )?timed out"
    r"|Watchdog timeout|Failed (?:at step|to) |Killing process |Processes still around|Unit entered failed state|Can't open PID file|Job \S+ failed with result"
    r"|Found left-over process|This usually indicates unclean termination|Supervising process )")
WHY = {"exit-code": "exit", "timeout": "time", "watchdog": "time", "oom-kill": "memory", "signal": "signal", "core-dump": "crash"}
# Not a service of the server but one command, or the session of one person.
PASSING_UNIT = re.compile(r"run-\S+\.\w+|user(?:-runtime-dir)?@\d+\.service|session-\S+")
# Services that fail without anything being wrong with the server.
QUIET_UNIT = re.compile("|".join((
    # Waits at the start until every network card has a cable and an address. One card that nobody uses makes it give up.
    r"(?:NetworkManager|systemd-networkd)-wait-online\.service",
    # Fetch news and lists of updates from the internet, which a cluster often cannot reach. The updates themselves do not need it.
    r"(?:dnf-makecache|apt-daily|apt-news|esm-cache|motd-news|fwupd-refresh|ua-timer|update-notifier-\w+)\.service",
)))
# How a server says that it is about to stop, and for how many seconds that counts. When it goes on for longer, something else was meant.
GOODBYE: dict[str, tuple[re.Pattern[str], int]] = {
    "systemd": (re.compile(r"Shutting down\.|(?:Reached target|Starting|Started|Finished) (?:\S+ - )?(?:System )?(?:Shutdown|Late Shutdown|Power[ -]?Off|Reboot|Halt)\b"
                           r"|Stopped target (?:\S+ - )?(?:Multi-User System|Graphical Interface|Login Prompts)"), 900),
    "systemd-logind": (re.compile(r"System is (?:rebooting|powering|halting)|The system (?:will|is going)|Power(?:ing off| key pressed)", re.I), 900),
    "systemd-shutdown": (re.compile(""), 900),
    "shutdown": (re.compile(""), 900),
    "kernel": (re.compile(r"reboot: |kexec_core: Starting new kernel"), 900),
    # These two end as well when they are only started anew. But then others go on writing.
    "systemd-journald": (re.compile(r"Journal stopped|Received SIGTERM from PID 1 "), 2),
    "rsyslogd": (re.compile(r".*\bexiting on signal 15\b"), 2),
}
EVERYDAY = re.compile(r"(?:Start(?:ed|ing)|Finished|Reached|Created|Stopp(?:ed|ing)|Removed) ")
FIRST_LINE = re.compile(r"Linux version \d")

DISK_FULL = re.compile(r"\bno space left on device\b", re.I)
# The same words for tables of the kernel that are full: watched files, semaphores, control groups. No disk has to do with it.
TABLE_FULL = re.compile(r"inotify|watch|semaphore|semget|cgroup", re.I)
PLACE = re.compile(r"(?<![\w/.])(/[\w.@+-]+(?:/[\w.@+-]+)*)")
OF_JOB = re.compile(r"\bjob_(\d+)")
OF_SERVICE = re.compile(r"/system\.slice/[^/]+\.service")
OOM_DETAILS = re.compile(r"oom-kill:constraint=(?P<limit>\w+),.*\btask_memcg=(?P<group>[^,]*),task=.*,pid=(?P<pid>\d+),")
OOM_OLD_DETAILS = re.compile(r"Task in (?P<group>\S+) killed as a result of limit of ")
SERVICES = {"sshd", "slurmctld", "slurmd", "slurmdbd", "slurmstepd", "munged", "mysqld", "mariadbd", "dockerd", "containerd", "prometheus", "node_exporter", "rsyslogd", "chronyd", "crond", "cron",
            "NetworkManager", "firewalld", "dbus-daemon", "dbus-broker", "sssd", "sssd_be", "sssd_nss", "slapd", "nfsd", "rpc.mountd", "systemd", "nginx", "httpd"}

# Lines of the kernel that only go on with what another line began: the way a program took, and how the memory looked.
TRACE = re.compile("|".join((
    r"\s*(?:\? )?(?:\[<[0-9a-f]+>\] )?(?:\? )?[\w.$]+\+0x[0-9a-f]+/0x[0-9a-f]+",
    r"\s*</?(?:TASK|IRQ|NMI|SOFTIRQ|EOI|EOE|ENTRY_TRAMPOLINE|#\w+)>",
    r"(?:Call [Tt]race|Mem-Info|Backtrace|Stack|Code|Modules linked in|Unloaded tainted modules|Hardware name|Workqueue|RIP|PKRU|Kernel Offset|pstate|pc|lr|sp|note)\s?:",
    r"\s*(?:R[ABCDS][XIP]|RSP|RBP|R\d\d|E?FS|GS|CS|CR\d|DR\d|x\d+)\s?: ",
    r"CPU: \d+ (?:UID: \d+ )?PID: ", r"\s*(?:Not tainted|Tainted: )", r"-+\[ ", r"#PF: |PGD |P4D ", r".{1,16} invoked oom-killer: ",
    r"\s*(?:active_anon|active_file|inactive_anon|unevictable|slab_reclaimable|mapped|free|isolated_anon|kernel_misc_reclaimable|sec_pagetables|pagetables):\d",
    r"Node \d+ ", r"lowmem_reserve\[\]:", r"\d+ (?:total pagecache pages|pages (?:in swap cache|RAM|HighMem|reserved|cma reserved|hwpoisoned))", r"(?:Free|Total) swap\s+=", r"Swap cache stats:",
    r"Tasks state \(", r"\[ *(?:pid *|\d+)\] ", r"(?:memory|swap|memory\+swap|kmem): usage ", r"Memory cgroup stats", r"(?:Unreclaimable )?[Ss]lab info",
    r"(?:anon|file|kernel|kernel_stack|pagetables|sock|shmem|slab\w*|file_\w+|anon_\w+|inactive_\w+|active_\w+|unevictable|pg\w+|workingset_\w+|thp_\w+|swap\w*|vmalloc|percpu|zswap\w*) \d+",
    r"task:.{1,20} state:", r'"echo 0 > /proc/sys/kernel/hung_task_timeout_secs"', r"rcu: (?!INFO)", r"\s+\(?(?:detected by|t=)", r"(?:Sending NMI|NMI backtrace) ", r"oom_reaper: ",
    r"md/raid\S*: Operation continuing on ", r"[0-9a-f]{8}: (?:[0-9a-f]{2} ){8}",
    # The list of drivers goes on when it does not fit into one line.
    r"(?=.*_) ?[a-z0-9_]+(?:\([A-Z+]+\))?(?: [a-z0-9_]+(?:\([A-Z+]+\))?){7,}(?: \[last unloaded: .*\])?$",
)))
CUT_HERE = re.compile(r"-+\[ cut here \]-+")
REPORT = re.compile(r"(?:mce: )?(?:\{\d+\})?\[Hardware Error\]: (?P<said>.*)", re.S)
# After such a report the kernel says, without its sign, that it gives up a piece of memory, and which program had it. That memory cannot be read any more.
MEMORY_GIVEN_UP = re.compile(r"(?:mce: )?(?:Uncorrected hardware memory error|Memory error not recovered)|Memory failure: 0x[0-9a-f]+: |MCE(?: 0x[0-9a-f]+)?: (?:Killing .* due to hardware memory corruption|.*\brecovery: )")
REPORT_WORSE = re.compile(rf"uncorrected|system fatal error|(?:severity|type): (?:fatal|recoverable)|machine check exception|\|ue\||{MEMORY_GIVEN_UP.pattern}", re.I)
REPORT_CORRECTED = re.compile(r"corrected|\|ce\|", re.I)
# Without a program that explains it, the processor tells only a number. One place in it says that a mistake could not be corrected.
REPORT_NUMBER = re.compile(r".*\bBank \d+: (?P<status>[0-9a-f]{16})\b")
NOT_CORRECTED = 1 << 61
REPORT_PLACE = re.compile(rf"\s*fru_text: (?P<fru>\S.*)|.*\bdevice_id: (?P<device>{PCI})|.*\b(?P<bank>Bank \d+)")

# Lines that call themselves a warning or worse, and of which somebody who looks after the server never has to hear. By the program.
HARMLESS: dict[str, tuple[str, ...]] = {
    "kernel": (
        # Somebody put a disk in, or took one out. A disk that is gone says "disabled" as well.
        r"ata\d+(?:\.\d+)?: (?:exception Emask 0x10 SAct 0x0 SErr 0x4[0-9a-f]{6} |irq_stat \S+, connection status changed|SError: \{[^}]*\bDevExch \})",
        # Things that this server does not have, or does in another way, told at every start.
        r"x86/cpu: SGX disabled by BIOS", r"sd \S+: \[\w+\] (?:No Caching mode page found|Assuming drive cache: |Cache data unavailable|Asking for cache data failed)",
        r"Error: Driver '\w+' is already registered, aborting", r"\S+ \S+: SMBus Host Controller not enabled!", r"nvidia-gpu \S+: i2c timeout error", r"ucsi_ccg \S+: ",
        r"nvme \S+: (?:missing or invalid SUBNQN field|using unchecked data buffer)", r"\S+ \S+: IRQ index \d+ not found", r"i2c \S+: Systems with more than \d+ memory slots not supported yet",
        r"usb: port power management may be unreliable", r"No Local Variables are initialized for Method", r"ACPI: \S+: _PMC evaluation failed", r"ENERGY_PERF_BIAS: ",
        # The keys with which the kernel knows its drivers, on a server that does not check them.
        r"integrity: Problem loading X\.509 certificate", r"blacklist: Problem blacklisting hash", r"Couldn't get size: 0x[0-9a-f]+$", r"MODSIGN: Couldn't get UEFI ",
        # It looks a little less often from now on, or notes what it does for whoever writes programs.
        r"perf: interrupt took too long", r"workqueue: \S+ hogged CPU for ", r"process '.*' launched '.*' with NULL argv",
        # What follows the number of an error of a graphics card.
        r"NVRM: A GPU crash dump has been created", r"NVRM: nvidia-bug-report\.sh as root ",
        # A storage of Lustre tells how it starts, and that everybody has come back to it.
        r"Lustre: \S+: (?:Will be in recovery for |Client \S+ \(at \S+\) reconnecting|Recovery over after .*\b0 were evicted)", r"LustreError: 137-5: ",
        # Red Hat says this about parts that a later version will not have any more. They work.
        r"Warning: (?:Deprecated|Unmaintained) (?:[Dd]river|[Hh]ardware) is detected",
        # The processors were set up differently by the BIOS, and the kernel has made them equal.
        r"mtrr: ",
        # Another way to save power is used instead.
        r"amd_pstate: the _CPC object is not present",
        # How well a virtual machine measures time. It chooses another way by itself.
        r"Unstable clock detected, switching default tracing clock", r"tsc: Unable to calibrate", r"hrtimer: interrupt took \d+ ns",
        # The disk was made larger after it was divided. The first table is good and is used.
        r"GPT:\d+ != \d+$", r"GPT:(?:Primary header thinks Alt\. header|Alternate GPT header) .*not at the end of the disk", r"GPT: ?Use GNU Parted to correct GPT errors",
        # The disk was asked for a short way to empty a place, and does not know it. It is done the long way.
        r"(?:\w+: )?(?:critical target|operation not supported) error, dev \S+, sector \d+ op \S*\((?:DISCARD|WRITE_ZEROES|WRITE_SAME|SECURE_ERASE)\)",
        # Notes for people who write programs.
        r"block \S+: the capability attribute has been deprecated", r"device-mapper: core: CONFIG_IMA_DISABLE_HTABLE is disabled",
        # The kernel notes that it holds a driver from elsewhere: NVIDIA, Lustre, ZFS.
        r".*\bmodule verification failed: signature", r".*\bmodule license .* taints kernel", r".*\bloading out-of-tree module taints kernel", r"Disabling lock debugging due to kernel taint",
        # The driver of NVIDIA says that it starts, and which card its next line is about. How it asks for its memory is unusual but works.
        r"NVRM: loading NVIDIA ", r"NVRM: GPU at \S+: GPU-", r"NVRM: GPU Board Serial Number", r"NVRM: The NVIDIA GPU \S+(?: \(PCI ID: [^)]*\))?$", r"NVRM: \(PCI ID: [^)]*\) installed in this system has$",
        r"(?:resource: )?resource sanity check: ", r"caller \S+ .*mapping multiple BARs",
        # Known weak points of a kind of processor, told at every start. Nothing has happened.
        r"(?:MDS|TAA|MMIO Stale Data|RETBleed|Spectre V2|VMSCAPE|SRSO|ITS)\b.*(?:data leaks? possible|vulnerable|SMT on)", r"Speculative Return Stack Overflow: ",
        # They say how often they left out a line that stands above.
        r"\S+: \d+ callbacks suppressed", r"Lustre(?:Error)?: (?:\d+:\d+:\(\S+\(\)\) )?Skipped \d+ previous similar message",
        # Lustre says on this level that it was connected, or taken away.
        r"Lustre: (?:Mounted|Unmounted) \S+",
        # Somebody has used up the space that he was given. His own program tells him, and nobody else is hindered.
        r"LustreError: 11-0: .*\bfailed(?:: rc =| with) -122\b",
        # The firewall turned something away, as it should.
        r".*\bIN=\S* OUT=\S* .*\bSRC=\S+ DST=\S+",
        # Small mistakes in the tables of the BIOS. The kernel goes on without the entry.
        r"ACPI (?:BIOS )?(?:Error|Warning)\b", r"(?:\S+ ){0,3}\[Firmware (?:Bug|Warn|Info)\]", r"pmd_set_huge: Cannot satisfy",
        # A server without a floppy drive, without a CD, without a keyboard, without virtual machines, without wireless network.
        r"(?:\w+: )?(?:I/O error, |Buffer I/O error on )dev (?:fd|sr)\d+", r"i8042: ", r"kvm\w*: .*(?:disabled|not enabled|not supported)", r".*\bregulatory\.db\b",
        # A guess about how fast a virtual network card is.
        r"TCP: \S+: Driver has suspect GRO implementation",
        # Folders of a kind that has no labels, a setting that this kernel does not have any more, and an NFS server that runs inside a container.
        r"SELinux: .*(?:has no security xattr handler|falling back to genfs|wrote to checkreqprot)", r"NFSD: attempt to initialize \S+ client tracking in a container ignored",
        # A virtual machine of Microsoft reports every conversation with Windows that did not work the first time. A disk that fails says so itself.
        r"WSL \(", r"misc dxg: ", r"hv_balloon: ", r"hv_storvsc \S+: tag#\d+ cmd ", r"PCI: (?:Fatal: No config space access function found|System does not support PCI)",
    ),
    "systemd": (
        # Remarks about the way the file of a service is written, and about services that are not installed. The others run all the same.
        r"/\S+:\d+: .*(?:ignoring|obsolete|deprecated|legacy|not safe|KillMode=none)", r"Configuration file /\S+ is marked (?:executable|world-inaccessible)", r"\S+: Unit uses KillMode=none",
        r"Cannot add dependency job for unit \S+, ignoring",
        # Somebody changed the file of a service while it was at work.
        r"\S+: Current command vanished from the unit file",
        # The command of the service has a place for more options, and nobody wanted any.
        r"\S+: Referenced but unset environment variable evaluates to an empty string: ",
        # Inside a container only the server itself may set limits.
        r"\S+\.slice: Failed to set \S+: Operation not permitted",
    ),
    "systemd-journald": (
        # The power went, or the server was switched off hard. A new file is begun, and the old one can still be read.
        r"File /\S+ corrupted or uncleanly shut down, renaming and replacing",
        # It gives back what it only kept to be faster.
        r"Under memory pressure, flushing caches",
    ),
    "systemd-resolved": (
        # It asks the name server in a simpler way, and gets its answer.
        r"Using degraded feature set ", r"Server returned error \w+, mitigating potential DNS violation",
    ),
    "systemd-udevd": (
        # A key on the keyboard that nobody has.
        r"\S+: Failed to call EVIOCSKEYCODE ",
    ),
    "systemd-networkd-wait-online": (
        # See QUIET_UNIT.
        r"Timeout occurred while waiting for network connectivity|Event loop failed: ",
    ),
    "slurmstepd": (
        # The time that was asked for is over, or somebody has cancelled it. When the node is broken, it matters.
        r".*?\berror: \*\*\* (?:JOB|STEP) \S+ ON \S+ CANCELLED AT (?!.*DUE TO NODE FAILURE)",
    ),
    "systemd-sysctl": (
        # A setting for something that this kernel does not have.
        r"Couldn't write .*, ignoring: No such file or directory",
    ),
    "firewalld": (
        # Docker takes away its old rules before it makes new ones, and some of them are not there.
        r"WARNING: COMMAND_FAILED: '\S*ip6?tables(?:-\w+)? .*?-[DFXCLNn]\b.*' failed: ", r"ERROR: (?:NAME_CONFLICT|ALREADY_ENABLED|NOT_ENABLED|INVALID_ZONE|ZONE_CONFLICT): .*docker",
        # The way Rocky Linux 8 comes out of the box.
        r"WARNING: AllowZoneDrifting is enabled",
    ),
    "irqbalance": (
        # Modern cards choose for themselves which processor serves them.
        r"Cannot change IRQ \d+ affinity: ", r"IRQ \d+ affinity is now unmanaged",
    ),
    "NetworkManager": (
        # A card that nobody set up and that has no cable. NetworkManager invents these names itself.
        r"<warn>\s+\[[\d.]+\] device \(\S+\): Activation: failed for connection 'Wired connection \d+'",
    ),
    "sshd": (
        # Somebody opened a connection and closed it before saying who he is. Programs that watch the port do it every minute.
        r"error: kex_exchange_identification: ", r"error: kex_protocol_error: ", r"banner exchange: ", r"error: Protocol major versions differ",
        r"(?:fatal: )?Timeout before authentication for ", r"fatal: ssh_dispatch_run_fatal: Connection from ", r"fatal: userauth_finish: ", r"fatal: \S+: Connection reset by ",
        # The way through the connection to a page such as Jupyter is still open, but the page has ended.
        r"(?:error: )?connect_to \S+ port \d+: failed",
        # The server was being shut down.
        r"error: mm_reap: preauth child terminated by signal 15",
        # The other side was gone in the middle of a word, and a kind of key that this server does not have.
        r"(?:error: )?ssh_msg_send: write: Broken pipe", r"(?:fatal: )?Read from socket failed: Connection reset by peer", r"error: Could not load host key: ",
    ),
    "smartd": (
        # A disk counts here every question that it does not know, also those that the system asks at every start.
        r"Device: \S+, number of Error Log entries increased",
    ),
    # A program asked for a helper that is not installed, and goes on without it.
    "dbus-broker-launch": (r"Activation request for '\S+' failed\.",),
    "dbus-daemon": (r"\[system\] Activation via systemd failed for unit ",),
    # They tell on this level that they start and stop.
    "rpc.idmapd": (r"Setting log level to \d", r"exiting on signal 15"),
    # For a way to share disks that nobody uses, and for NFS of the versions 2 and 3.
    "blkmapd": (r"open pipe file \S+ failed: No such file or directory", r"exit on signal ?\(15\)"),
    "rpc.mountd": (r"mountd: No V2 or V3 listeners created!", r"Failed to register \(mountd, "),
    # Ubuntu 24.04 names a part in its settings that it does not have any more.
    "login": (r"PAM unable to dlopen\(pam_lastlog\.so\)", r"PAM adding faulty module: \S*pam_lastlog\.so"),
    # A virtual disk that has no number of its own.
    "multipathd": (r"sd[a-z]+: (?:failed to get \w+ uid|add missing path)",),
    # Microsoft says itself that this one can be ignored.
    "Microsoft-Windows-DistributedCOM": (r"10016: ",),
}
HARMLESS_ANYWHERE = (
    # Somebody was asked for a password and pressed Ctrl+C, or the program had nobody to ask.
    r"pam_unix\(\S+:auth\): (?:auth could not identify password for|conversation failed)",
    # The ring of keys of the desktop. There is none on a server.
    r"gkr-pam: ",
)
HARMLESS_LINES = {program: re.compile("|".join((*patterns, *HARMLESS_ANYWHERE)), re.S) for program, patterns in {**HARMLESS, "": ()}.items()}
HARMLESS_LINES |= dict.fromkeys(SSH, HARMLESS_LINES["sshd"])


def is_harmless(line: Line) -> bool:
    return (HARMLESS_LINES.get(line.source) or HARMLESS_LINES[""]).match(line.text) is not None


TOPICS = {name: topic for topic, names in {
    "network": "NetworkManager firewalld dhclient wicked systemd-networkd systemd-resolved named dnsmasq iptables",
    "security": "sshd sshd-session sshd-auth sudo su login passwd sssd sssd_be sssd_nss sssd_pam auditd audit polkitd pkexec setroubleshoot fail2ban-server krb5_child slapd",
    "hardware": "smartd mcelog rasdaemon ipmievd nvidia-persistenced nv-hostengine nv-fabricmanager irqbalance thermald disk Microsoft-Windows-WHEA-Logger",
    "storage": "multipathd mdadm zed lvm mount.nfs rpc.mountd rpc.idmapd rpc.statd blkmapd automount mmfs glusterd Ntfs Microsoft-Windows-Ntfs",
    "jobs": "slurmctld slurmd slurmdbd slurmstepd slurmrestd munged",
    "system": "systemd systemd-journald systemd-logind systemd-udevd systemd-sysctl systemd-tmpfiles systemd-modules-load systemd-coredump chronyd crond CRON rsyslogd dbus-daemon dbus-broker-launch",
}.items() for name in names.split()}
# The kernel speaks for every part of the server. The first word says for which.
KERNEL_TOPICS = {
    "hardware": re.compile(r"NVRM|nvidia|mce|EDAC|ata\d|sd |scsi|nvme|megaraid|mpt\d|hpsa|smartpqi|amdgpu|\[drm|pcieport|pci |PCI|usb|ipmi|thermal|\{\d+\}\[Hardware"),
    "storage": re.compile(r"nfs|NFS|lockd|RPC|rpc|Lustre|LNet|LDISKFS|XFS|EXT4|BTRFS|FAT-fs|CIFS|ceph|libceph|ZFS|mmfs|beegfs|md\b|md/|device-mapper|dm-\d|Buffer I/O|blk_|block |I/O error|critical |device offline"),
    "network": re.compile(r"mlx|igb|ixgbe|i40e|ice |bnxt|bnx2|tg3|e1000|r8169|bond\d|IPv[46]|TCP|net|nf_|NETDEV|infiniband|ib\d"),
}


def topic_of(program: str, text: str) -> str:
    if text.startswith(("pam_", "PAM ")):
        return "security"  # The part that asks for the password, in whatever program.
    if program == "kernel":
        return next((topic for topic, begins in KERNEL_TOPICS.items() if begins.match(text)), "system")
    return TOPICS.get(program, "service")


def without_numbers(text: str) -> str:
    """The same sentence about another process, another address in memory, another moment."""
    return re.sub(r"0x[0-9a-fA-F]+|\b(?=[0-9a-f-]*\d)[0-9a-f]{6,}(?:-[0-9a-f]+)*\b|\d+", "#", text)


def whole_disk(name: str) -> str:
    """A part of a disk (sda1, nvme0n1p2) and the disk itself are one thing."""
    found = re.match(r"nvme\d+|ata\d+|(?:sd|vd|xvd|hd)[a-z]+(?=\d*$)", name)
    return found[0] if found else name


# When somebody fills the journal with errors, those of these programs are read all the same.
PEOPLE = {"sudo", "su", "login", "passwd", "chpasswd", "useradd", "userdel", "usermod", *SSH}
KNOWN = {"systemd", *PEOPLE, *PROGRAMS}
# What to ask the journal for among the lines that do not call themselves a warning. Whatever the rules above can use of them has to be in it.
TALKERS = ("chronyd", "zed", "mdadm", "slurmstepd", "abrt-hook-ccpp", "abrt-notification", "systemd-coredump", "rsyslogd", "slurmd", "slurmdbd", "dockerd", "sssd_be", "nslcd", "multipathd")
WORTH = "|".join((
    r"Linux version |segfault at |general protection |traps: |oom-kill:|killed as a result of limit|Killed process |[Ll]ink (is )?([Uu]p|[Dd]own|not ready|becomes|status definitely)|Port module event",
    r"server \S+ (OK|not responding)|Connection (restored|to \S+ \(at )|temperature|NVRM: |AER: |PCIe Bus Error|Hardware Error|EDAC MC|I/O error|Sense Key|Add. Sense|Disk failure|/(CRIT|FATAL|DEAD)\) - ",
    r"active with [0-9]|error count since|System clock |Selected source|class=|event detected|dumped core|killed by |crashed in |[Nn]o space left on device|oom.kill event",
    r"Device offlined|uncorrectable hardware errors detected|page fault \(|SXid|(Failing|Reinstating) path|remaining active paths|NETDEV WATCHDOG|neighbor table overflow|haven't heard from client",
    r"Backend is o|LDAP server|(prolog|epilog) failed|Unable to register|STEPD TERMINATED|mysql_real_connect failed|re-connect to as_mysql|slurmdbd version |Munge (de|en)code failed",
))
WORTH_OF_SLURM = (r"not responding|now responding|returned to service|[Nn]o space left on device|has low |state to INVAL|reason set to: (Kill|Prolog|Epilog) |state set to (IDLE|RESUME|UNDRAIN)"
                  r"|different slurm.conf|persistent connection|PersistInit|with slurmdbd|agent queue|DBD_[A-Z_]+ failure|Munge (de|en)code failed")
# Of the lines about people there can be any number: every password that a stranger tries, every command of a program that watches the server.
# So each is asked for by itself, and the one login that matters is found among them.
LET_IN = r"Accepted |authentication success"
TURNED_DOWN = r"Failed (password|keyboard|gssapi)|[Ii]nvalid user |authenticating user |authentication failure|not allowed because|ROOT LOGIN|FAILED SU"
ACCOUNTS = r"COMMAND=|new user: |delete user |change user |password changed|password for '"


def let_in_by_password(lines: Iterable[Line]) -> list[tuple[float, str]]:
    """When somebody signed in with a password, and from which address. The newest first."""
    logins = [(line.time, found) for line in lines if line.source in SSH and not line.doubtful and (found := ACCEPTED.match(line.text))]
    return sorted(((time, login["from"]) for time, login in logins if login["how"].startswith(BY_PASSWORD)), reverse=True)


def wrong_passwords_from(addresses: Iterable[str]) -> str:
    """What to ask the journal for. A command cannot be endlessly long."""
    return rf"Failed (password|keyboard).* from ({'|'.join(re.escape(address) for address in list(dict.fromkeys(addresses))[:200])}) port "


# ---------------------------------------------------------------------------
# The book of what happened
# ---------------------------------------------------------------------------


class Mark(NamedTuple):
    time: float
    count: int  # 0 when the line only tells more about something that is counted already.
    facts: dict[str, Any]

    def and_then(self, later: Mark) -> Mark:
        """Two of them as one."""
        facts = {**self.facts, **later.facts}
        if "_wrong" in self.facts and "_wrong" in later.facts:
            facts["_wrong"] = dict((Counter(self.facts["_wrong"]) + Counter(later.facts["_wrong"])).most_common(20))
        return Mark(later.time, self.count + later.count, facts)


def _when(item: Mark | Line) -> float:
    return item.time


def owner_of(line: Line) -> str:
    """The service whose program wrote a line. A file does not tell it, but there the name of the program says it."""
    return clean((line.unit or line.owner).removesuffix(".service"), LONGEST_UNIT) or ("" if line.doubtful else line.source)


def is_near(times: list[float], time: float, gap: float) -> bool:
    """Is one of the times, which are in order, at most so many seconds away from this one?"""
    place = bisect_left(times, time - gap)
    return place < len(times) and times[place] <= time + gap


def add_once(times: list[Any], time: Any) -> None:
    place = bisect_left(times, time)
    if times[place:place + 1] != [time]:
        times.insert(place, time)


def once_per_answer(work: Callable[..., Any]) -> Callable[..., Any]:
    """What many events of one answer have to know is worked out once. The book is locked meanwhile, so it stays true."""
    @wraps(work)
    def remembered(book: Book, *about: Any) -> Any:
        key = (work.__name__, *about)
        if key not in book.worked_out:
            book.worked_out[key] = work(book, *about)
        return book.worked_out[key]

    return remembered


# Of these the order of the lines tells what happened, so two of them cannot be put together.
STORIES = {"service", "cable_out", "node_silent", "too_hot", "path_lost"}
# What a program says of these just before its service fails is the reason for that, and stands below it.
REASONS = ("other_error", "other_warning", "slurm_apart", "trust_lost")


@dataclass(slots=True)
class Thing:
    """Everything that was said about one thing on one server."""

    kind: str
    host: str
    key: str
    marks: list[Mark] = field(default_factory=list)
    ends: list[float] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)

    def note(self, line: Line) -> None:
        place = bisect_right(self.lines, line.time, key=_when)
        if place and self.lines[place - 1].time == line.time and self.lines[place - 1].text == line.text:
            return  # Twenty times the same words help nobody.
        self.lines.insert(place, line)
        del self.lines[:-MOST_LINES]

    def since(self, time: float) -> list[Mark]:
        return self.marks[bisect_left(self.marks, time, key=_when):]

    def near(self, time: float, gap: float) -> bool:
        """Was this counted already, a moment before or after?"""
        place = bisect_left(self.marks, time - gap, key=_when)
        return any(mark.count for mark in self.marks[place:place + 200] if mark.time <= time + gap)

    def take_back(self, time: float, gap: float) -> None:
        """The line that says it best came last. What had only told more about it does not count any longer."""
        until = bisect_right(self.marks, time, key=_when)
        for place in range(max(until - 200, bisect_left(self.marks, time - gap, key=_when)), until):
            if self.marks[place].facts.get("_more"):
                self.marks[place] = self.marks[place]._replace(count=0)

    def last(self) -> float:
        return max(self.marks[-1].time if self.marks else 0.0, self.ends[-1] if self.ends else 0.0)

    def forget(self, before: float) -> None:
        del self.marks[:bisect_left(self.marks, before, key=_when)]
        del self.ends[:max(bisect_left(self.ends, before), len(self.ends) - MOST_MARKS)]

    def thin(self) -> None:
        """Too many to keep them all. The older half is put together two by two, so that their number stays right."""
        half = len(self.marks) // 4 * 2
        self.marks[:half] = [] if self.kind in STORIES else [first.and_then(second) for first, second in zip(self.marks[:half:2], self.marks[1:half:2])]


@dataclass(slots=True)
class Boot:
    """The time from one start of a server to its end."""

    first: float
    last: float
    named: bool  # The journal gives every start a name. In a file only the first line of the kernel shows it.
    signs: list[Line] = field(default_factory=list)  # The lines that say that the server was started, or how.
    whole: bool = False  # Its end was read. Without that nobody can say that it ended without a word.
    crashed: bool = False  # Windows says so itself.
    goodbyes: list[tuple[float, float]] = field(default_factory=list)  # When it said that it is going to stop, and until when that counts.
    end: deque[Line] = field(default_factory=lambda: deque(maxlen=6))

    def leaving(self) -> float:
        """When it began to stop. It says so many times, and one of them has to reach until the end. Without a word this lies behind the end."""
        begin = math.inf
        for time, until in reversed(self.goodbyes):
            if until >= min(begin, self.last):
                begin = time
        return begin

    def said_goodbye(self) -> bool:
        return self.leaving() <= self.last


@dataclass(slots=True)
class Attempt:
    """One connection of sshd, in which a password can be tried several times."""

    first: float
    last: float
    address: str
    failed: int = 0
    counted: int = 0


@dataclass(slots=True)
class Group:
    """Lines of the kernel that belong together. The others are written below the first."""

    time: float
    kind: str = ""
    head: Line | None = None
    inside: bool = False  # A long report has begun and not ended yet. What nobody knows in it belongs to it as well.
    facts: dict[str, Any] = field(default_factory=dict)

    def go_on(self, line: Line) -> None:
        self.time, self.inside = line.time, not line.text.startswith("---[ end ")
        if self.head and len(self.head.text) < LONGEST_LINE:
            self.head.text = f"{self.head.text}\n{line.text}"[:LONGEST_LINE]


# The same thing is told by several lines at the same moment: one for every processor that is hot, five for one mistake of a card.
SAME_MOMENT = {"too_hot": 1, "memory_error": 1, "device_error": 1, "gpu_error": 1, "file_system_error": 1, "clock_wrong": 1, "account_changed": 2, "node_out": 1, "slurm_apart": 1, "trust_lost": 1}


class Book:
    """What happened on all servers in the last seven days. Lines may come in any order, as they come from several places."""

    def __init__(self, host: str) -> None:
        self.host = host
        self.usual_names = dict(USUAL_NAMES)  # Which service is meant by a description. Whoever knows more of them adds them, see d_aquila.service_names.
        self.things: dict[str, dict[tuple[str, str], Thing]] = {}
        self.boots: dict[str, dict[str, Boot]] = {}
        self.harmless: list[float] = []
        self.ordinary: list[dict[str, Any]] = []
        self.heard: dict[str, float] = {}  # The newest line of every server.
        self.pushed_out: deque[float] = deque(maxlen=MOST_MARKS)
        self.worked_out: dict[tuple[Any, ...], Any] = {}  # For one answer, see once_per_answer.
        self._attempts: OrderedDict[tuple[str, str], Attempt] = OrderedDict()
        self._victims: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
        self._names: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._cards: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._groups: dict[str, Group] = {}
        self._units: dict[str, tuple[float, str]] = {}
        self._journal_starts: list[float] = []
        self._lock = threading.Lock()

    def add(self, lines: Iterable[Line], now: float) -> None:
        """Read more lines, in the order of their time."""
        with self._lock:
            lines = [line for line in lines if line.time >= now - KEPT]
            for line in lines:
                line.time = min(line.time, now)  # The clock of another server can be wrong.
                self.heard[line.host] = max(line.time, self.heard.get(line.host, 0.0))
            self._doubt_containers(lines)
            rows = [{"time": round(line.time, 3), "host": line.host, "source": line.source, "text": line.text, "priority": line.priority} for line in sorted(lines, key=_when)[-MOST_ORDINARY:]]
            # Some lines are read twice, because they answer two questions.
            once = {(row["time"], row["host"], row["source"], row["text"]): row for row in self.ordinary + rows}
            self.ordinary = sorted(once.values(), key=lambda row: row["time"])[-MOST_ORDINARY:]
            for line in lines:
                try:
                    self._read(line)
                except Exception:  # noqa: BLE001 - it would stop every reading at the same place, and nobody would see what came after it.
                    log.exception("Could not understand a line of %s", line.source)
            self._tidy(now)

    def ended(self, lines: list[Line], whole: bool = True) -> None:
        """How this server ended before one of its starts: when it said that it stops, and its last lines. What else they tell is read with all the others.

        The present time has no end, so its lines are not `whole`.
        """
        with self._lock:
            self._doubt_containers(lines)
            for line in lines:
                if line.boot:
                    self._follow_boot(line)
                    self.boots[line.host][line.boot].whole |= whole

    def _doubt_containers(self, lines: list[Line]) -> None:
        """systemd sends its lines through the kernel only while there is no journal, and so they come in at the moment when it starts.

        At any other time it is the systemd of a container that is allowed to do the same. What fails in there is not a service of this server.
        """
        for line in lines:
            if line.source == "systemd-journald" and line.text.startswith("Journal started") and not line.doubtful and not line.by_kernel:
                add_once(self._journal_starts, line.time)
        for line in lines:
            if line.by_kernel and (line.doubtful or not is_near(self._journal_starts, line.time, 5)):
                line.doubtful, line.priority = True, said_priority(line.text) or 6

    def senders(self, now: float) -> list[str]:
        """The servers whose lines are here: this one, and those that sent some in the last day. Not even one that rests is silent for so long."""
        with self._lock:
            return [self.host, *sorted(host for host, last in self.heard.items() if host != self.host and last > now - DAY)[:2000]]

    def failing(self) -> list[str]:
        """The units of this server that failed some time. Who reads only a part of the journal has to ask when they were started again."""
        with self._lock:
            return [name if re.fullmatch(UNIT, name) else f"{name}.service" for host, name in self.things.get("service", {}) if host == self.host]

    def _tidy(self, now: float) -> None:
        before = now - KEPT
        self.heard = {host: last for host, last in self.heard.items() if last >= before}
        for kind, things in self.things.items():
            for thing in things.values():
                thing.forget(before)
                while len(thing.marks) > MOST_MARKS:
                    thing.thin()
            for place in [place for place, thing in things.items() if not thing.marks and not thing.ends]:
                self.harmless += [line.time for line in things.pop(place).lines if line.priority is not None and line.priority <= 4]  # Nothing came of it.
            if len(things) > MOST_THINGS:
                weights = self._weights(kind)
                for place in sorted(things, key=lambda place: (bool(things[place].marks), weights.get(place, 0), things[place].last()))[:-MOST_THINGS]:
                    self.pushed_out += [things[place].last()] if things[place].marks else []
                    del things[place]
        everything = [thing for things in self.things.values() for thing in things.values()]
        while sum(len(thing.marks) for thing in everything) > MOST_MARKS_IN_ALL:
            max(everything, key=lambda thing: len(thing.marks)).thin()
        self.harmless.sort()
        del self.harmless[:max(bisect_left(self.harmless, before), len(self.harmless) - MOST_HARMLESS)]
        for host, boots in list(self.boots.items()):
            for name in [name for name, boot in boots.items() if boot.last < before]:
                del boots[name]
            if not boots:
                del self.boots[host]
        for host in sorted(self.boots, key=lambda host: max(boot.last for boot in self.boots[host].values()))[:-MOST_HOSTS]:
            del self.boots[host]
        self._groups = {host: group for host, group in self._groups.items() if now - group.time < 60}
        self._units = {host: unit for host, unit in self._units.items() if now - unit[0] < 60}
        del self._journal_starts[:bisect_left(self._journal_starts, before)]
        for memory in (self._attempts, self._victims, self._names, self._cards):
            while len(memory) > MOST_MARKS:
                memory.popitem(last=False)

    def _weights(self, kind: str) -> dict[tuple[str, str], int]:
        """Which addresses to keep when there are too many: those that tried many passwords, and most of all those that were let in as well."""
        logins = {place: (thing.host, thing.marks[-1].facts["from"]) for place, thing in self.things.get("login", {}).items() if thing.marks}
        tried = {place for place, thing in self.things.get("login_refused", {}).items() if sum(mark.count for mark in thing.marks) >= MANY_REFUSALS}
        if kind == "login":
            return {place: 1 for place, address in logins.items() if address in tried}
        return dict.fromkeys(tried, 1) | dict.fromkeys(tried & set(logins.values()), 2) if kind == "login_refused" else {}

    # --- reading a line ------------------------------------------------------

    def _read(self, line: Line) -> None:
        self._follow_boot(line)
        if line.source == "kernel" and SERIOUS.match(line.text):
            line.priority = 3
        loud = line.priority is None or line.priority <= 4
        if loud and is_harmless(line):
            self.harmless += [line.time] if line.priority is not None else []
            mounted = MOUNTED.match(line.text) if line.source == "kernel" else None
            if mounted:
                insort(self._thing(mounted["did"].lower(), line.host, mounted["name"]).ends, line.time)
        elif not self._understand(line) and loud and line.priority is not None:
            self._other(line)

    def _understand(self, line: Line) -> bool:
        if line.doubtful:
            return False
        if line.number:
            return self._windows(line)
        if line.source == "kernel":
            known = self._kernel(line)
        elif line.source in SSH:
            known = self._ssh(line)
        elif line.source == "sudo":
            known = self._sudo(line)
        elif line.source == "systemd" and line.process in {"", "1"}:
            known = self._systemd(line)
        else:
            known = any(self._by_rule(rule, found, line) for rule in PROGRAMS.get(line.source, ()) if (found := rule.pattern.match(line.text)))
        return known or self._anywhere(line)

    def _thing(self, kind: str, host: str, key: str) -> Thing:
        return self.things.setdefault(kind, {}).setdefault((host, key), Thing(kind, host, key))

    def _mark(self, kind: str, line: Line, facts: dict[str, Any], key: str | None = None, count: int | None = None) -> None:
        """Write down what a line tells about a thing: that something happened to it, or that this is over."""
        if key is None:
            key = " ".join(str(facts[name]) for name in KINDS[kind][2] if name in facts)
            key = without_numbers(key) if kind in {"kernel_trouble", "task_hung"} else key
        thing = self._thing(kind, line.host, key)
        if count is None:
            moment = 5 if facts.get("_more") else SAME_MOMENT.get(kind)
            count = 0 if moment and thing.near(line.time, moment) else line.again
            if count and not facts.get("_more"):
                thing.take_back(line.time, 5)
        if facts.get("_over"):
            insort(thing.ends, line.time)
        if not facts.get("_over") or facts.get("_more"):
            insort(thing.marks, Mark(line.time, count, facts), key=_when)
        thing.note(line)
        if line.source == "kernel":
            before = self._groups.get(line.host)
            self._groups[line.host] = Group(line.time, kind, line, inside=before is not None and before.head is None)

    def _by_rule(self, rule: Rule, found: re.Match[str], line: Line) -> bool:
        facts, key, count = {**facts_of(found), **rule.facts}, None, None
        if rule.kind == "too_hot":
            self._note_heat(line, facts)
            return True
        if rule.kind == "path_lost":
            thing = self._thing(rule.kind, line.host, "")
            insort(thing.marks, Mark(line.time, int("_path" in facts and "_over" not in facts), facts), key=_when)
            thing.note(line)
            return True
        if rule.kind in {"node_silent", "node_out"} and "_over" in facts:
            self._back_to_work(line, facts["nodes"])
            if rule.kind == "node_out":
                return True
        elif rule.kind == "node_out":
            facts.setdefault("nodes", line.host)
        if rule.kind in {"cable_out", "card_trouble"}:
            self._name_card(line.host, facts)
            if VIRTUAL_CARD.match(facts["card"] or "lo"):
                return True
            if "_plugged" in facts and facts["card"] != facts["_address"]:
                self._thing(rule.kind, line.host, facts["card"]).note(line)
                return True
        if rule.kind == "disk_error":
            if NO_DISK.fullmatch(facts.get("disk", "")):
                return False
            key = whole_disk(facts.get("disk", ""))
        if rule.kind in REASONS:
            line.owner = facts["_owner"] = owner_of(line)
        if "pid" in rule.pattern.groupindex:
            # The kernel and the program that collects crashes tell of the same one.
            about = self._about(rule.kind, line, found["pid"])
            facts["_process"], count, about["counted"] = found["pid"], 0 if about.get("counted") else None, True
        if line.source == "slurmstepd" and rule.kind == "out_of_memory" and (known := self._thing_near("out_of_memory", line)):
            key, count = known.key, 0
        if rule.kind in {"device_error", "gpu_error"} and "_more" in facts and (known := self._goes_with(rule.kind, line, facts)):
            key, count = known.key, 0
            facts.pop("place", None)
        self._mark(rule.kind, line, facts, key, count)
        return True

    def _goes_with(self, kind: str, line: Line, facts: dict[str, Any]) -> Thing | None:
        """What a line belongs to that only tells more, and names another place: the port behind which the card is that made the mistake."""
        own = self.things.get(kind, {}).get((line.host, " ".join(str(facts[name]) for name in KINDS[kind][2] if name in facts)))
        return None if own and own.near(line.time, 5) else self._thing_near(kind, line)

    def _back_to_work(self, line: Line, nodes: str) -> None:
        """slurmctld says that a node gets work again. That it answers is not enough."""
        names = nodes_of(nodes) if "now responding" not in line.text else ()
        for (host, key), thing in self.things.get("node_out", {}).items():
            if host == line.host and key.split(" ")[0] in names:
                insort(thing.ends, line.time)

    def _note_heat(self, line: Line, facts: dict[str, Any]) -> None:
        """Every processor says for itself that it is too hot, and later that it is not any more. What they say at the same moment is one mark.

        A disk never says that it is well again, and a server that has to switch itself off is something else. So these are told apart.
        """
        thing, over = self._thing("too_hot", line.host, f"disk {facts['disk']}" if "disk" in facts else "off" if "off" in facts else ""), "_over" in facts
        place = bisect_right(thing.marks, line.time, key=_when)
        before = thing.marks[place - 1] if place else None
        if before and line.time - before.time <= 1 and ("_over" in before.facts) == over:
            before.facts["_names"].add(facts.get("what", ""))
        else:
            thing.marks.insert(place, Mark(line.time, int(not over), {**facts, "_names": {facts.get("what", "")}}))
        thing.note(line)

    def _name_card(self, host: str, facts: dict[str, Any]) -> None:
        """A driver tells of the cable by the place of the card, and of the connection by its name as well. Both are about the same card."""
        place = (host, facts.get("_address", ""))
        if "card" not in facts:
            facts["card"] = self._cards.get(place, place[1])
        elif place[1] and self._cards.get(place) != facts["card"]:
            self._cards[place] = facts["card"]
            unnamed = self.things.get("cable_out", {}).pop(place, None)
            if unnamed:
                thing = self._thing("cable_out", host, facts["card"])
                thing.marks = sorted([*thing.marks, *(mark._replace(facts={**mark.facts, "card": facts["card"]}) for mark in unnamed.marks)], key=_when)
                thing.ends = sorted(thing.ends + unnamed.ends)
                for line in unnamed.lines:
                    thing.note(line)

    def _about(self, kind: str, line: Line, process: str) -> dict[str, Any]:
        """What other lines of the same moment said about a process. Its number is used again some day."""
        about = self._victims.get((kind, line.host, process))
        if about is None or abs(line.time - about["time"]) > 300:
            about = self._victims[kind, line.host, process] = {"time": line.time}
        return about

    def _thing_near(self, kind: str, line: Line) -> Thing | None:
        return next((thing for thing in self.things.get(kind, {}).values() if thing.host == line.host and thing.near(line.time, 10)), None)

    def _anywhere(self, line: Line) -> bool:
        """Sentences that many programs write."""
        found = PAM_REFUSED.match(line.text)
        if found:
            return self._refused(line, found, False)
        if PAM_ACCEPTED.match(line.text):
            self._let_in(line)
        spoken = line.priority is None or line.priority <= 4 or line.source in TALKERS or line.source in {"slurmctld", "kernel"}
        full = DISK_FULL.search(line.text) if spoken else None
        if not full or TABLE_FULL.search(line.text):
            return False
        # The name of the file that could not be written stands before these words, and seldom after them.
        places = PLACE.findall(line.text, 0, full.start())[-1:] or PLACE.findall(line.text, full.end())[:1]
        self._mark("disk_full", line, {"place": clean(places[0].rsplit("/", 1)[0] or "/")} if places else {"program": line.source})
        return True

    def _other(self, line: Line) -> None:
        """What nobody here knows. The page says honestly that a program reported something, and shows its sentence."""
        text = clean(line.text.strip().split("\n")[0], LONGEST_TEXT)
        line.owner = owner_of(line)
        self._mark("other_error" if (line.priority or 0) <= 3 else "other_warning", line, {"program": line.source, "text": text, "_owner": line.owner}, f"{line.source} {without_numbers(text)}")

    # --- the kernel ----------------------------------------------------------

    def _kernel(self, line: Line) -> bool:
        group = self._groups.get(line.host)
        if group and not 0 <= line.time - group.time <= 5:
            group = None
        report = REPORT.match(line.text)
        if report or MEMORY_GIVEN_UP.match(line.text):
            self._report(line, report["said"] if report else line.text, group)
            return True
        if CUT_HERE.match(line.text):
            self._groups[line.host] = Group(line.time)
            return True
        rule, found = next(((rule, found) for rule in KERNEL if (found := rule.pattern.match(line.text))), (None, None))
        if rule is None or found is None:
            unknown = group is not None and group.inside and group.head is not None and line.time - group.time < 0.1 and (line.priority is None or line.priority <= 4)
            goes_on = unknown or TRACE.match(line.text) is not None
        else:  # One crash says "BUG: ...", then "Oops: ...", and at last "Kernel panic".
            goes_on = rule.kind == "kernel_trouble" and group is not None and group.kind in {"kernel_trouble", "task_hung"}
        if goes_on:
            if group:
                group.go_on(line)
            return True
        return self._by_rule(rule, found, line) if rule and found else self._memory_details(line)

    def _memory_details(self, line: Line) -> bool:
        """The line before "Killed process" says whose memory was full: that of the server, or what a job may use."""
        found = OOM_DETAILS.match(line.text)
        if found:
            self._about("out_of_memory", line, found["pid"]).update(group=found["group"], limited=found["limit"] == "CONSTRAINT_MEMCG")
            return True
        found = OOM_OLD_DETAILS.match(line.text)
        if found:
            self._about("out_of_memory", line, "").update(group=found["group"], limited=True)
        return found is not None

    def _report(self, line: Line, said: str, group: Group | None) -> None:
        """A report of broken hardware has many lines. Only some of them say how bad it is, and what it is about."""
        if group and group.kind == "hardware_report":
            group.go_on(line)
        else:
            group = self._groups[line.host] = Group(line.time, "hardware_report", line)
            thing = self._thing("hardware_report", line.host, "")
            insort(thing.marks, Mark(line.time, 1, group.facts), key=_when)
            thing.note(line)
        number = REPORT_NUMBER.match(said)
        if REPORT_WORSE.search(said) or (number and int(number["status"], 16) & NOT_CORRECTED):
            group.facts["corrected"] = False
        elif REPORT_CORRECTED.search(said) or number:
            group.facts.setdefault("corrected", True)
        if "section_type: PCIe" in said:
            group.facts["_device"] = True
        place = REPORT_PLACE.match(said)
        if place:
            group.facts["place"] = clean(place["fru"] or place["device"] or place["bank"])

    # --- people --------------------------------------------------------------

    def _ssh(self, line: Line) -> bool:
        text = line.text.removesuffix(" [preauth]")
        found = ACCEPTED.match(text)
        if found:
            self._let_in(line)
            how = HOW.get(re.split(r"[-/]", found["how"])[0])
            self._mark("login", line, {"user": clean(found["user"]), "from": clean(found["from"]), **({"how": how} if how else {})})
            return True
        found = TRIED.fullmatch(text)
        if found:
            return self._refused(line, found, True)
        found = next((found for pattern in TURNED_AWAY if (found := pattern.fullmatch(text))), None)
        if found:
            return self._refused(line, found, False)
        found = re.match(PASSWORD_CHANGED, text)
        if found:
            self._mark("account_changed", line, {"user": clean(found["user"]), "what": "password"})
        return found is not None

    def _refused(self, line: Line, found: re.Match[str], tried: bool) -> bool:
        """One attempt writes up to five lines, with the same process number. It counts once."""
        said, key = found.groupdict(), (line.host, line.process)
        attempt = self._attempts.get(key) if line.process else None
        # sshd has a process for every connection. Other programs may ask for many people with the same one.
        if attempt is None or abs(line.time - attempt.last) > (HOUR if line.source in SSH else 2):
            attempt = self._attempts[key] = Attempt(line.time, line.time, clean(said.get("from") or ""))
        attempt.last = line.time
        attempt.failed += line.again if tried else 0
        count = max(0, attempt.failed - attempt.counted) if tried else int(not attempt.counted)
        attempt.counted += count
        user = clean(said.get("user") or "")
        # Who leaves without a word, or has the wrong kind of key, did not guess. And what PAM says about sshd, sshd says once more itself.
        guess = not said["how"].startswith("gssapi") if tried else line.source not in SSH
        facts = {"from": attempt.address, "user": user, "_process": line.process, "_wrong": {(user, not user or bool(said.get("unknown"))): line.again} if guess else None}
        self._mark("login_refused", line, {name: value for name, value in facts.items() if value}, count=count)
        return True

    def _let_in(self, line: Line) -> None:
        """With LDAP the part for the accounts of the server itself says no first, and then the part for LDAP says yes. That was no refusal."""
        attempt = self._attempts.pop((line.host, line.process), None)
        thing = self.things.get("login_refused", {}).get((line.host, attempt.address)) if attempt and not attempt.failed else None
        if attempt and thing and line.time - attempt.last < 60:
            thing.marks = [mark for mark in thing.marks if mark.time < attempt.first or mark.facts.get("_process") != line.process]
            thing.lines = [item for item in thing.lines if item.time < attempt.first or item.process != line.process]

    def _sudo(self, line: Line) -> bool:
        found = SUDO.fullmatch(line.text)
        if not found:
            return False
        user, said = clean(found["user"]), found["said"] or ""
        why = "not_allowed" if NOT_ALLOWED.search(said) else "password" if NO_PASSWORD.search(said) else "nobody" if NOBODY_ASKED.search(said) else ""
        if why:
            tries = re.match(r"(\d{1,3}) incorrect password", said)
            self._mark("admin_refused", line, {"user": user, "why": why}, count=int(tries[1]) if tries else None)
        command = line.text.partition("COMMAND=")[2]
        if command and not said:
            became = re.search(r"(?:^|[ ;:])USER=(\S+)", line.text)
            self._mark("admin_command", line, {"user": user, "as": clean(became[1]) if became else "root", "command": clean(command, LONGEST_COMMAND)})
        return bool(why) or not said

    # --- services ------------------------------------------------------------

    def _systemd(self, line: Line) -> bool:
        text = line.text
        self._learn_name(line)
        if found := FAILED.match(text):
            return self._service(line, found["unit"], "failed", why=WHY.get(found["result"]))
        if found := NOT_STARTED.fullmatch(text):
            return self._service(line, found["unit"] or line.unit or self._unit_called(line.host, found["name"]), "failed", found["name"])
        if found := NOT_EVEN_TRIED.fullmatch(text):
            unit = found["unit"] or line.unit or self._unit_called(line.host, found["name"])
            # What failed before it says so itself. Only a service or a storage that is missing now is worth a word.
            return self._service(line, unit, "failed", found["name"]) if unit.endswith((".service", ".mount")) else True
        if found := NO_DEVICE.fullmatch(text):
            self._mark("disk_error", line, {"disk": clean(found["disk"]), "what": "missing"})
            return True
        if found := RESTARTED.match(text):
            return self._service(line, found["unit"], "again")
        if found := STARTED.fullmatch(text):
            return self._service(line, found["unit"] or line.unit or self._unit_called(line.host, found["name"]), "started", found["name"])
        if found := OUT_OF_MEMORY.match(text):
            return self._service_without_memory(line, found["unit"])
        found = ON_THE_WAY.match(text)
        return found is not None and self._service(line, found["unit"], "on the way")

    def _learn_name(self, line: Line) -> None:
        """Which service a description belongs to, because the line about its next start may show nothing else.

        When a service ends, systemd says first how, and with its name: "slurmd.service: Failed with result 'exit-code'.". Then "Stopped Slurm node daemon." follows.
        """
        time, before = self._units.pop(line.host, (0.0, ""))
        if found := RESULT.match(line.text):
            self._units[line.host] = (line.time, found["unit"])
            return
        ended = STOPPED.fullmatch(line.text) or NOT_STARTED.fullmatch(line.text)
        found = ended or STARTED.fullmatch(line.text)
        said = (found["unit"] or line.unit) if found else ""
        unit = said or (before if ended and 0 <= line.time - time <= 5 else "")
        if found and re.fullmatch(UNIT, unit) and not PASSING_UNIT.fullmatch(unit):
            # What is called so on one server is probably called so on the others as well.
            for host in (line.host, ""):
                if said or (host, found["name"]) not in self._names:
                    self._names[host, found["name"]] = unit

    def _unit_called(self, host: str, name: str) -> str:
        return self._names.get((host, name)) or self._names.get(("", name)) or self.usual_names.get(name, "")

    def _service(self, line: Line, unit: str, did: str, name: str = "", why: str | None = None) -> bool:
        """What systemd says about one service. What it means shows only in the order of it all, see _tell_service."""
        if not re.fullmatch(UNIT, unit) or PASSING_UNIT.fullmatch(unit):
            return False
        if QUIET_UNIT.fullmatch(unit):
            self.harmless += [line.time] if line.priority is not None and line.priority <= 4 else []
            return True
        service, name = clean(unit.removesuffix(".service"), LONGEST_UNIT), clean(name)
        if did == "started" and (line.host, service) not in self.things.get("service", {}):
            return True
        self._note_service(line, service, did, {**({"name": name} if name not in {"", service, unit} else {}), **({"why": why} if why else {})})
        return True

    def _note_service(self, line: Line, service: str, did: str, facts: dict[str, Any], later: float = 0) -> None:
        thing, time = self._thing("service", line.host, service), line.time + later
        if did != "on the way":
            # "Failed with result" and "Failed to start" are one failure.
            place = bisect_right(thing.marks, time, key=_when)
            last = thing.marks[place - 1] if place else None
            same = did == "failed" and last is not None and last.facts["_did"] == "failed" and time - last.time <= 5
            thing.marks.insert(place, Mark(time, int(did != "started" and not same), {"_did": did, "service": clean(service), **facts}))
        thing.note(line)

    def _service_without_memory(self, line: Line, unit: str) -> bool:
        """systemd tells it after the kernel, which knows the program but not always the service."""
        if unit.endswith(".service") and not PASSING_UNIT.fullmatch(unit):
            known, service = self._thing_near("out_of_memory", line), clean(unit.removesuffix(".service"))
            self._mark("out_of_memory", line, {"_service": True} if known else {"program": service, "_service": True}, known.key if known else service, 0 if known else 1)
        return True

    # --- starts and ends of a server -----------------------------------------

    def _follow_boot(self, line: Line) -> None:
        if line.number:
            return
        boots = self.boots.setdefault(line.host, {})
        start = line.source == "kernel" and FIRST_LINE.match(line.text) is not None
        name = line.boot
        if not name:
            _, name = max(((boot.first, name) for name, boot in boots.items() if boot.first <= line.time), default=(0, ""))
            # The same first line can stand in two files.
            if not name or (start and not (boots[name].signs and line.time - boots[name].signs[0].time < 120)):
                name = f"from {line.time}"
        boot = boots.setdefault(name, Boot(line.time, line.time, bool(line.boot)))
        boot.first, boot.last = min(boot.first, line.time), max(boot.last, line.time)
        if start and not boot.signs:
            boot.signs.append(line)
        if not line.boot and line.source == "systemd" and EVERYDAY.match(line.text):
            boot.whole = True  # This server sends its small news as well, so its goodbye would be among them.
        words, seconds = GOODBYE.get(line.source, (None, 0))
        own = line.source == "systemd" and line.process not in {"", "1"}  # Everybody who signs in gets a systemd of his own, which ends with him.
        if words and not own and not line.doubtful and words.match(line.text):
            add_once(boot.goodbyes, (line.time, line.time + seconds))
            del boot.goodbyes[:-1000]
        if not boot.end or (line.time >= boot.end[-1].time and line != boot.end[-1]):
            boot.end.append(line)

    @once_per_answer
    def _starts(self, host: str) -> list[tuple[Boot, Boot | None]]:
        """The starts of a server that are certain, each with the time before it."""
        boots = sorted(self.boots.get(host, {}).values(), key=lambda boot: boot.first)
        return [(boot, before) for before, boot in zip([None, *boots], boots) if boot.signs or (before is not None and before.named and boot.named)]

    @once_per_answer
    def _shutdowns(self, host: str) -> list[tuple[float, float]]:
        """From when to when a server was being shut down. Services do not end the way they should then, and cards lose their connection. Nobody has to look after that."""
        boots = sorted(self.boots.get(host, {}).values(), key=lambda boot: boot.first)
        # When this server said that it stops, it has thought better of it: it is still there.
        return [(boot.leaving(), boot.last) for boot in (boots[:-1] if host == self.host else boots) if boot.said_goodbye()]

    # --- Windows -------------------------------------------------------------

    def _windows(self, line: Line) -> bool:
        def value(place: int) -> str:
            text = clean(line.values[place]) if len(line.values) > place else ""
            return "" if text == "-" else text

        match line.source, line.number:
            case "Microsoft-Windows-Security-Auditing", 4625:
                self._mark("login_refused", line, {name: said for name, said in (("from", value(19)), ("user", value(5))) if said})
            case "Microsoft-Windows-Security-Auditing", 4720 | 4726:
                self._mark("account_changed", line, {"user": value(0) or "?", "what": "made" if line.number == 4720 else "removed"})
            case "Service Control Manager", 7000 | 7031 | 7034 if value(0):
                self._note_service(line, value(0), "failed", {"name": value(0), **({} if line.number == 7000 else {"why": "crash"})})
                # The fourth value of 7031 says what Windows does about it, and 1 means that it starts the service again. The third says after how many milliseconds.
                if line.number == 7031 and value(3) == "1":
                    self._note_service(line, value(0), "again", {}, later=min((whole_number(value(2)) or 0) / 1000, DAY))
            case "disk", 7 | 11 | 51 | 153:
                disk = re.search(r"Harddisk\d+", f"{' '.join(line.values)} {line.text}")
                what = {7: "read", 153: "timeout"}.get(line.number)
                self._mark("disk_error", line, {**({"disk": disk[0]} if disk else {}), **({"what": what} if what else {})})
            case "Microsoft-Windows-WHEA-Logger", 17 | 47:
                self._mark("device_error" if line.number == 17 else "memory_error", line, {"corrected": True})
            # The number 1000 means a crash only in the first of them. For .NET it is an ordinary line of a program that goes on.
            case ("Application Error", 1000) | (".NET Runtime", 1026):
                program = re.search(r"[^\s:\\/]+\.exe\b", " ".join(line.values) or line.text, re.I)
                self._mark("program_crashed", line, {"program": clean(program[0]) if program else value(0) or "?"})
            case ("Microsoft-Windows-Kernel-General", 12) | ("Microsoft-Windows-Kernel-Power", 41) | ("EventLog", 6008):
                boots = self.boots.setdefault(line.host, {})
                boot = next((boot for boot in boots.values() if abs(line.time - boot.first) < 600), None) or boots.setdefault(f"from {line.time}", Boot(line.time, line.time, True))
                boot.signs.append(line)
                boot.crashed = boot.crashed or line.number != 12
            case _:
                return False
        return True

    # --- telling -------------------------------------------------------------

    def tell(self, now: float, hours: float, problems: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
        """The answer for the page. `problems` are those that D-aquila noticed itself, see alerts.ProblemBook.history."""
        with self._lock:
            self.worked_out.clear()
            answer = Answer(now, hours, problems)
            for problem in answer.problems:
                answer.problem(problem, self.host)
            for kind, things in self.things.items():
                tell = getattr(self, f"_tell_{kind}", None) or self._tell_plain
                for thing in things.values():
                    tell(answer, thing)
            for host in self.boots:
                self._tell_starts(answer, host)
            answer.left_out += sum(1 for time in self.pushed_out if time >= answer.since)
            return {**answer.result(), "ordinary": {"lines": self.ordinary[::-1]}, "harmless": len(self.harmless) - bisect_left(self.harmless, answer.since)}

    def around(self, begin: float, end: float, hosts: set[str]) -> list[dict[str, Any]]:
        """What happened on these servers between two times, for the report about a trouble. It is told as if it were asked at the end of that time."""
        with self._lock:
            self.worked_out.clear()
            answer = Answer(end, (end - begin) / HOUR, ())
            for kind, things in self.things.items():
                tell = getattr(self, f"_tell_{kind}", None) or self._tell_plain
                for thing in things.values():
                    marks = thing.marks[:bisect_right(thing.marks, end, key=_when)] if short_name(thing.host).lower() in hosts else []
                    if marks:
                        tell(answer, replace(thing, marks=marks, ends=[time for time in thing.ends if time <= end]))
            for host in self.boots:
                if short_name(host).lower() in hosts:
                    self._tell_starts(answer, host)
            self.worked_out.clear()
            return [event for event in answer.result()["events"] if event["first"] <= end]

    def _ended(self, thing: Thing, last: float) -> float | None:
        """When it was said to be over. What was wrong before the server was started anew is over too: if not, it says so again."""
        ends = thing.ends[bisect_left(thing.ends, last):][:1] + [boot.first for boot, _ in self._starts(thing.host) if boot.first > last][:1]
        return min(ends, default=None)

    def _tell_plain(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        answer.add(thing, marks, ended=self._ended(thing, marks[-1].time) if marks and thing.ends else None)

    def _started_since(self, host: str, time: float) -> bool:
        return any(boot.first > time for boot, _ in self._starts(host))

    def _tell_until_start(self, answer: Answer, thing: Thing) -> None:
        """What only the server itself had in its head is gone when it is started anew."""
        marks = thing.since(answer.since)
        answer.add(thing, marks, ended=self._ended(thing, marks[-1].time) if marks else None)

    _tell_kernel_trouble = _tell_task_hung = _tell_driver_mismatch = _tell_until_start

    def _tell_file_system_error(self, answer: Answer, thing: Thing) -> None:
        """A start of the server repairs small damage, and nobody says whether it did. Whoever started it has seen to it, so it is no reason to hurry any more."""
        marks = thing.since(answer.since)
        answer.add(thing, marks, level="warn" if marks and self._started_since(thing.host, marks[-1].time) else "")

    def _tell_lasting(self, answer: Answer, thing: Thing, ended: float | None, level: str = "", facts: dict[str, Any] | None = None) -> None:
        """This lasts until something says that it is over. Until then it belongs into every answer, however long ago it began.

        Nobody says that a start of the whole server has helped. But it may have, so it is no reason to hurry any more.
        """
        last = thing.marks[-1]
        started = ended is None and self._started_since(thing.host, last.time)
        answer.add(thing, thing.since(answer.since) or ([last] if ended is None and not started else []), facts=facts, level="warn" if started else level, ended=ended)

    def _tell_storage_silent(self, answer: Answer, thing: Thing) -> None:
        """This lasts as long as somebody waits for the server: until it answers, or until the storage is taken away.

        A program that does not wait gets only a mistake, and no line tells whether the next one gets an answer. So that is never called over, but after an hour
        without another one it is no reason to hurry.
        """
        ends, marks = sorted([*thing.ends, *self._mounts("mounted", thing), *(boot.first for boot, _ in self._starts(thing.host))]), thing.marks
        for problem, begin, end in answer.noticed("storage.down"):
            if is_named(thing.key, problem):  # D-aquila has noticed the same itself, and tells it in better words.
                begin = max((time for time in ends if time < begin), default=0.0)
                marks = [mark for mark in marks if not begin < mark.time <= end]
                insort(ends, end)
        if not marks:
            return
        thing, last = Thing(thing.kind, thing.host, thing.key, marks, lines=thing.lines), marks[-1].time
        ended = next((time for time in ends if time >= last), None)
        silent = thing.since(max((time for time in ends if time < last), default=0.0))
        waits = any("_once" not in mark.facts for mark in silent) and not any(time > last for time in self._mounts("unmounted", thing))
        answer.add(thing, thing.since(answer.since) or (silent if waits and ended is None else []), level="bad" if waits or answer.now - last < HOUR else "warn", ended=ended)

    def _mounts(self, did: str, thing: Thing) -> list[float]:
        """When the storage was mounted, or unmounted, that a disk of Lustre belongs to: scratch-OST0001 to scratch, and the server that knows the disks to every one."""
        storages = self.things.get(did, {}).values()
        return [time for storage in storages if storage.host == thing.host and thing.key.startswith((f"{storage.key}-", "MGC")) for time in storage.ends]

    def _tell_path_lost(self, answer: Answer, thing: Thing) -> None:
        """The kernel names a way when it is lost and when it is back. multipathd counts how many are left, and without any the storage is gone."""
        lost: set[str] = set()
        gone: set[str] = set()
        ended = None
        turns = [(boot.first, None) for boot, _ in self._starts(thing.host)] + [(mark.time, mark) for mark in thing.marks]
        for time, mark in sorted(turns, key=lambda turn: turn[0]):
            before = lost or gone
            if mark is None:
                lost, gone = set(), set()
            elif "_map" in mark.facts:
                gone = gone - {mark.facts["_map"]} if int(mark.facts["_left"]) else gone | {mark.facts["_map"]}
            else:
                lost = lost - {mark.facts["_path"]} if "_over" in mark.facts else lost | {mark.facts["_path"]}
            ended = None if lost or gone else time if before else ended
        answer.add(thing, [mark for mark in thing.since(answer.since) if mark.count or mark.facts.get("_left") == "0"], level="bad" if gone else "warn", ended=ended)

    def _tell_client_dropped(self, answer: Answer, thing: Thing) -> None:
        """A computer that was switched off is given up as well. Only one that held on to a file while others waited has made trouble."""
        marks = thing.since(answer.since)
        self._tell_names(answer, thing, marks, "client", "info" if all("_level" in mark.facts for mark in marks) else "warn")

    def _tell_conf_differs(self, answer: Answer, thing: Thing) -> None:
        self._tell_names(answer, thing, thing.since(answer.since), "node")

    def _tell_names(self, answer: Answer, thing: Thing, marks: list[Mark], what: str, level: str = "") -> None:
        """The same about many, each named by a line of its own."""
        fact = {"node": "nodes"}.get(what, what)
        names = sorted({name for mark in marks if fact in mark.facts for name in (nodes_of(mark.facts[fact]) if what == "node" else (mark.facts[fact],))})
        answer.add(thing, marks, facts={f"{what}s": names[:10], f"{what}_count": len(names)}, leave_out=(fact,), level=level)

    def _tell_node_out(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        nodes = nodes_of(marks[-1].facts["nodes"]) if marks else ()
        ended = next((time for time in thing.ends if time >= marks[-1].time), None) if marks else None
        answer.add(thing, marks, facts={"nodes": list(nodes[:10]), "node_count": len(nodes)}, ended=ended)

    def _tell_accounts_silent(self, answer: Answer, thing: Thing) -> None:
        """The server for the accounts is seldom silent for a moment without anybody noticing. That is worth a line, but no worry."""
        if not thing.marks:
            return
        last = thing.marks[-1].time
        ended = self._ended(thing, last)
        self._tell_lasting(answer, thing, ended, "info" if ended is not None and ended - last < 300 else "warn")

    def _tell_admin_refused(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        answer.add(thing, marks, level="info" if marks and marks[-1].facts["why"] == "nobody" else "warn")

    def _tell_login_refused(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        users = Counter(mark.facts["user"] for mark in marks if "user" in mark.facts)
        facts = {"users": [name for name, _ in users.most_common(5)], "user_count": len(users)} if users else {}
        answer.add(thing, marks, facts=facts, leave_out=("user",), level="warn" if sum(mark.count for mark in marks) >= MANY_REFUSALS else "info")

    def _tell_login(self, answer: Answer, thing: Thing) -> None:
        """A password that was right after many that were wrong was probably guessed."""
        plain, guessed, most = [], [], 0
        for mark in thing.since(answer.since):
            failures = self._guessed(thing.host).get((mark.facts["from"], mark.facts["user"], mark.time), 0)
            (guessed if failures else plain).append(mark)
            most = max(most, failures)
        answer.add(thing, plain)
        answer.add(Thing("login_guessed", thing.host, thing.key, lines=thing.lines), guessed, facts={"failures": most}, leave_out=("how",))

    @once_per_answer
    def _guessed(self, host: str) -> dict[tuple[str, str, float], int]:
        """The logins that look like a password that was guessed, and how many were wrong in the hour before."""
        logins: dict[str, list[Mark]] = {}
        for thing in self.things.get("login", {}).values():
            for mark in thing.marks if thing.host == host else ():
                if mark.facts.get("how") == "password":
                    logins.setdefault(mark.facts["from"], []).append(mark)
        found = {}
        for address, marks in logins.items():
            refused = self.things.get("login_refused", {}).get((host, address))
            wrong = [mark for mark in refused.marks if "_wrong" in mark.facts] if refused else []
            tries, begin, end = Tries(), 0, 0
            for login in sorted(marks, key=_when):
                while end < len(wrong) and wrong[end].time <= login.time:
                    tries.count(wrong[end], 1)
                    end += 1
                while begin < end and wrong[begin].time < login.time - HOUR:
                    tries.count(wrong[begin], -1)
                    begin += 1
                if tries.are_guesses(login.facts["user"]):
                    found[address, login.facts["user"], login.time] = sum(tries.names.values())
        return found

    def _tell_out_of_memory(self, answer: Answer, thing: Thing) -> None:
        """A job that wanted more than it had asked for was stopped by its own limit. The server is well."""
        own: list[Mark] = []
        others: list[Mark] = []
        job, service = "", False
        jobs: dict[str, None] = {}
        for mark in thing.since(answer.since):
            stories = (self._victims.get(("out_of_memory", thing.host, process), {}) for process in (mark.facts.get("_process", "-"), ""))
            about = next((story for story in stories if story.get("group") and abs(story["time"] - mark.time) <= 300), {})
            of_job = OF_JOB.search(about.get("group", ""))
            job = mark.facts.get("job") or (of_job[1] if of_job else job)
            jobs |= {job: None} if job else {}
            (own if "job" in mark.facts or (of_job and about["limited"]) else others).append(mark)
            service = service or "_service" in mark.facts or mark.facts.get("program") in SERVICES or OF_SERVICE.search(about.get("group", "")) is not None
        if own and not any(mark.count for mark in own):
            own, others = sorted(own + others, key=_when), []  # The kernel did not say which job it was, but slurmstepd did.
        facts = {"job": job} if len(jobs) == 1 else {"jobs": list(jobs)[-10:], "job_count": len(jobs)} if jobs else {}
        answer.add(Thing(thing.kind, thing.host, f"{thing.key} job".strip(), lines=thing.lines), own, facts=facts, leave_out=("job",), level="info", topic="jobs")
        answer.add(thing, others, facts={} if own else facts, leave_out=("job",), level="bad" if service else "warn")

    def _tell_clock_wrong(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        if not marks:
            return
        last, seconds = marks[-1].time, abs(marks[-1].facts.get("seconds", 0.0))
        ended = self._ended(thing, last)
        if ended is None and seconds and answer.now - last > 12.5 * seconds + 60:
            ended = last + 12.5 * seconds  # Without a jump chronyd lets the clock run faster or slower, by a twelfth at most.
        answer.add(thing, marks, level="warn" if ended is None else "info", ended=ended)

    def _tell_disk_error(self, answer: Answer, thing: Thing) -> None:
        answer.add(thing, self._not_told_better(thing, answer) if NEAR_DISK.match(thing.key) else thing.since(answer.since))

    def _not_told_better(self, thing: Thing, answer: Answer) -> list[Mark]:
        """Leave out what another line said at the same moment with a better name for the thing."""
        named = self._told_with_a_name(thing.kind, thing.host)
        return [mark for mark in thing.since(answer.since) if not is_near(named, mark.time, 10)]

    @once_per_answer
    def _told_with_a_name(self, kind: str, host: str) -> list[float]:
        return sorted(mark.time for thing in self.things.get(kind, {}).values() if thing.host == host and not NEAR_DISK.match(thing.key) for mark in thing.marks if mark.count)

    def _tell_hardware_report(self, answer: Answer, thing: Thing) -> None:
        """The kernel reports a mistake of the hardware in many lines, and another part of it says the same in one. When neither names the place, they are one event."""
        for kind in ("memory_error", "device_error"):
            marks = [mark for mark in thing.marks if mark.facts.get("_device", False) == (kind == "device_error")]
            times = [mark.time for mark in marks]
            short = self.things.get(kind, {}).get((thing.host, "")) or Thing(kind, thing.host, "")
            marks += [mark._replace(count=0) if is_near(times, mark.time, 10) else mark for mark in short.marks]
            lines = [line for line in thing.lines if line.time in times] + short.lines
            both = Thing(kind, thing.host, "report", sorted(marks, key=_when), lines=sorted(lines, key=_when))
            self._tell_worst(answer, both, self._not_told_better(both, answer))

    def _tell_memory_error(self, answer: Answer, thing: Thing) -> None:
        if thing.key or (thing.host, "") not in self.things.get("hardware_report", {}):
            self._tell_worst(answer, thing, thing.since(answer.since))

    _tell_device_error = _tell_memory_error

    def _tell_worst(self, answer: Answer, thing: Thing, marks: list[Mark]) -> None:
        """One mistake that could not be corrected counts more than all the others."""
        broken = any(mark.facts.get("corrected") is False for mark in marks)
        answer.add(thing, marks, facts={"corrected": False} if broken else {}, level="bad" if broken else "warn")

    def _tell_gpu_error(self, answer: Answer, thing: Thing) -> None:
        """Without a number the driver says in words that it cannot use the card. Whether a start of the server has helped, it does not say."""
        marks = thing.since(answer.since)
        if not marks:
            return
        last = marks[-1]
        number, known = last.facts.get("xid"), next((mark.facts["_level"] for mark in reversed(marks) if "_level" in mark.facts), "")
        level = known or ("bad" if number is None or number in XID_BAD else "info" if number in XID_OF_PROGRAMS else "warn")
        answer.add(thing, marks, level="warn" if level == "bad" and self._started_since(thing.host, last.time) else level, ended=self._ended(thing, last.time) if thing.ends else None)

    def _tell_too_hot(self, answer: Answer, thing: Thing) -> None:
        """Processors that became too hot at the same moment sit together, and so one of them may say for all that it is over. It does not speak for the others."""
        if thing.key:
            marks = thing.since(answer.since)
            last = marks[-1].time if marks else 0.0
            ended = self._ended(thing, last)
            if ended is None and "disk" in thing.key and answer.now - last > QUIET_DISK:
                ended = last
            answer.add(thing, marks, level="bad" if thing.key == "off" else "warn", ended=ended)
            return
        hot: list[set[str]] = []
        ended = None
        turns = [(boot.first, None) for boot, _ in self._starts(thing.host)] + [(mark.time, mark) for mark in thing.marks]
        for time, mark in sorted(turns, key=lambda turn: turn[0]):
            names = mark.facts["_names"] if mark else set()
            others = [group for group in hot if mark and not group & names]
            if mark and "_over" not in mark.facts:
                hot, ended = [*others, names.union(*(group for group in hot if group & names))], None
            elif hot:
                hot, ended = others, None if others else time
        answer.add(thing, [mark for mark in thing.since(answer.since) if "_over" not in mark.facts], ended=ended)

    def _tell_cable_out(self, answer: Answer, thing: Thing) -> None:
        """Count how often a cable was out that had worked before."""
        starts, shutdowns = self._starts(thing.host), self._shutdowns(thing.host)
        up: bool | None = None  # Nobody has said it yet.
        since_start, outs = 0.0, []
        for time, mark in sorted([(time, None) for time in thing.ends] + [(mark.time, mark) for mark in thing.marks], key=lambda item: item[0]):
            start = max((boot.first for boot, _ in starts if boot.first <= time), default=0.0)
            if start > since_start:
                since_start, up = start, None
            if mark is None:
                up = True
                continue
            # It was out before, or had no cable when the server was started, or the server is being shut down.
            expected = up is False or (up is None and ("_if_up" in mark.facts or time - start < 180)) or any(begin <= time <= end for begin, end in shutdowns)
            outs += [] if expected else [mark]
            up = False
        if not outs:
            return
        recent = [mark for mark in outs if mark.time >= answer.since]
        often = most_in_an_hour([mark.time for mark in recent]) >= MANY_IN_AN_HOUR
        ended = next((time for time in thing.ends if time >= outs[-1].time), None)
        if often and answer.now - outs[-1].time < HOUR:
            ended = None  # One that comes and goes is up again after every time. It counts as repaired when it stays.
        self._tell_lasting(answer, Thing(thing.kind, thing.host, thing.key, outs, lines=thing.lines), ended, "bad" if often else "warn", {"times": max(1, len(recent))})

    def _failed_after(self, host: str, service: str, time: float) -> bool:
        """What a program reports just before its service fails is no trouble of its own. It stands below the failure, because it tells the reason."""
        thing = self.things.get("service", {}).get((host, service))
        if thing is None:
            return False
        # systemd and the program reach the journal by different ways, so the last words can stand a moment behind the failure.
        begin, end = bisect_left(thing.marks, time - 1, key=_when), bisect_right(thing.marks, time + LAST_WORDS, key=_when)
        return any(mark.facts["_did"] == "failed" for mark in thing.marks[begin:end])

    def _tell_other_error(self, answer: Answer, thing: Thing) -> None:
        answer.add(thing, [mark for mark in thing.since(answer.since) if not self._failed_after(thing.host, mark.facts["_owner"], mark.time)])

    _tell_other_warning = _tell_other_error

    def _tell_slurm_apart(self, answer: Answer, thing: Thing) -> None:
        marks = [mark for mark in thing.since(answer.since) if not self._failed_after(thing.host, mark.facts["_owner"], mark.time)]
        answer.add(thing, marks, ended=self._ended(thing, marks[-1].time) if marks and thing.ends else None)

    _tell_trust_lost = _tell_slurm_apart

    @once_per_answer
    def _said_by(self, host: str) -> dict[str, list[Line]]:
        """What the programs of each service reported that can be the reason for its end."""
        said: dict[str, list[Line]] = {}
        for kind in REASONS:
            for thing in self.things.get(kind, {}).values():
                for line in thing.lines if thing.host == host else ():
                    said.setdefault(line.owner, []).append(line)
        return said

    def _tell_service(self, answer: Answer, thing: Thing) -> None:
        """A service that systemd has to start again and again is one event, and one that stood still another. When it was started again only once, it stood still for a moment."""
        failures = self._failures(answer, thing)
        again = [failure for failure in failures if failure.again and failure.time() >= answer.since]
        often = most_in_an_hour([failure.time() for failure in again]) >= MANY_IN_AN_HOUR
        restarts = [failure for failure in again if often or not failure.calm()]
        if most_in_an_hour([failure.time() for failure in restarts]) < 2:
            restarts = []
        apart = {id(failure) for failure in restarts}
        stopped = [failure for failure in failures if id(failure) not in apart and not failure.calm()]
        lines = sorted(thing.lines + [line for line in self._said_by(thing.host).get(thing.key, ()) if self._failed_after(thing.host, thing.key, line.time)], key=_when)
        if stopped:
            known = {name: value for mark in thing.marks for name, value in mark.facts.items() if name in {"service", "name"}}
            marks = [mark for failure in stopped for mark in failure.marks]
            self._tell_lasting(answer, Thing("service_failed", thing.host, thing.key, marks, lines=lines), stopped[-1].ended(), facts=known)
        if restarts:
            last = restarts[-1]
            # It runs for a moment after every start. That it is well shows only after an hour without a new one. Or systemd has given up, or the whole server was started anew.
            ended = next((failure.time() for failure in failures if not failure.again and failure.time() > last.time()), None) or self._ended(thing, last.time())
            if ended is None and answer.now - last.time() >= HOUR:
                ended = last.ended()
            marks = [mark for failure in restarts for mark in failure.as_restart()]
            answer.add(Thing("service_restarts", thing.host, thing.key, lines=lines), marks, facts={"times": len(restarts)}, leave_out=("why", "name"), level="bad" if often else "warn", ended=ended)

    def _failures(self, answer: Answer, thing: Thing) -> list[Failure]:
        """Put together what belongs to one failure. The marks stand in the order in which systemd wrote them, and in a file several of them have the same second."""
        failures: list[Failure] = []
        shutdowns = self._shutdowns(thing.host)
        for mark in thing.marks:
            if mark.time > answer.now or any(begin <= mark.time <= end for begin, end in shutdowns):
                continue
            did, last = mark.facts["_did"], failures[-1] if failures and failures[-1].goes_on() else None
            if did == "started":
                for failure in reversed(failures):
                    if failure.started is not None:
                        break
                    failure.started = mark.time
            elif did == "again":
                if last is None:
                    failures.append(last := Failure([]))
                last.again = mark
            elif mark.count or last is None:
                failures.append(Failure([mark._replace(count=1)]))
            else:
                last.marks.append(mark)
        return failures

    def _tell_node_silent(self, answer: Answer, thing: Thing) -> None:
        """Nodes that fell silent together are one event, and when the same ones do it again, it is still the same."""
        same: dict[tuple[str, ...], list[Outage]] = {}
        for outage in outages_of(thing.marks, [(problem["place"], begin, end) for problem, begin, end in answer.noticed("node.down")]
                                               + [(problem.get("server") or problem["place"], begin, end) for problem, begin, end in answer.noticed("server.down")]):
            same.setdefault(tuple(sorted(outage.nodes)), []).append(outage)
        for nodes, times in same.items():
            self._tell_outage(answer, Thing("node_silent", thing.host, ",".join(nodes), [mark for outage in times for mark in outage.marks], lines=thing.lines), nodes, times[-1])

    def _tell_outage(self, answer: Answer, thing: Thing, nodes: tuple[str, ...], outage: Outage) -> None:
        silent = [name for name in nodes if name not in outage.back]
        ended = self._ended(thing, thing.marks[-1].time) if silent else max(outage.back.values())
        shown = silent or list(nodes)
        answer.add(thing, thing.since(answer.since) or (thing.marks if ended is None else []), facts={"nodes": shown[:10], "node_count": len(shown)}, ended=ended)

    def _tell_starts(self, answer: Answer, host: str) -> None:
        for boot, before in self._starts(host):
            if boot.first < answer.since:
                continue
            silent = before is not None and before.whole and not before.said_goodbye()
            off = round(boot.first - before.last) if silent and before else 0
            if off > HOUR and not boot.named:
                silent = False  # The lines of another server come over the network. After so long a time without one, its goodbye may have been lost.
            crashed = silent or boot.crashed
            lines = [*(before.end if silent and before else ()), *boot.signs]
            thing = Thing("crashed" if crashed else "started", host, str(int(boot.first)), [Mark(boot.first, 1, {"off": off} if silent and off > 0 else {})], lines=lines)
            answer.add(thing, thing.marks, level=("bad" if answer.now - boot.first < DAY else "warn") if crashed else "info", all_lines=True)


class Tries:
    """The wrong passwords that came from one address within an hour, by the name that they were for, and whether nobody here has that name."""

    def __init__(self) -> None:
        self.names: Counter[tuple[str, bool]] = Counter()

    def count(self, mark: Mark, by: int) -> None:
        for name, number in mark.facts["_wrong"].items():
            self.names[name] += by * number
            if not self.names[name]:
                del self.names[name]

    def are_guesses(self, user: str) -> bool:
        """Behind one address there can be a whole institute, and each of them mistypes once. So many wrong ones have to be for the one who was let in,
        or for several names that nobody here has. root is one of those, because everybody tries it who does not know anybody here."""
        strange = [number for (name, unknown), number in self.names.items() if unknown or name == "root"]
        return self.names[user, False] + self.names[user, True] >= MANY_REFUSALS or (len(strange) >= SEVERAL_NAMES and sum(strange) >= MANY_REFUSALS)


@dataclass(slots=True)
class Failure:
    """One time that a service did not end the way it should, and what came after it."""

    marks: list[Mark]
    again: Mark | None = None  # systemd started it once more by itself.
    started: float | None = None

    def time(self) -> float:
        return (self.again or self.marks[0]).time

    def goes_on(self) -> bool:
        return self.again is None and self.started is None

    def ended(self) -> float | None:
        return self.again.time if self.again and self.started is None else self.started

    def as_restart(self) -> list[Mark]:
        return [mark._replace(count=0) for mark in self.marks] + ([self.again] if self.again else [])

    def calm(self) -> bool:
        """It ended without a mistake and was started again, as it is told to: a console after a logout, the journal at every start of the server."""
        return not self.marks


@dataclass(slots=True)
class Outage:
    """Nodes that stopped to answer at about the same time."""

    nodes: dict[str, None] = field(default_factory=dict)
    marks: list[Mark] = field(default_factory=list)
    back: dict[str, float] = field(default_factory=dict)

    def open(self) -> bool:
        return len(self.back) < len(self.nodes)


def outages_of(marks: list[Mark], noticed: list[tuple[str, float, float]]) -> list[Outage]:
    """slurmctld names all silent nodes again and again, until they answer.

    When D-aquila has noticed itself that a node does not answer, it tells so in better words. From then on the node is left out here, but only until its end:
    `noticed` holds (node, begin, end). When it falls silent once more, that is told again.
    """
    outages: list[Outage] = []
    where: dict[str, Outage] = {}
    left_out: Counter[str] = Counter()
    settled: dict[tuple[str, ...], list[Outage]] = {}  # The same long list comes every few minutes. It is looked at once, until something changes.
    turns: list[tuple[float, Mark | None, str, int]] = [(mark.time, mark, "", 0) for mark in marks]
    for name, begin, end in noticed:
        turns += [(begin, None, name, 1), (end, None, name, -1)]
    for time, mark, name, change in sorted(turns, key=lambda turn: turn[0]):
        names = nodes_of(mark.facts["nodes"]) if mark else (name,)
        if mark is None:
            left_out[name] += change
            settled.clear()
            if name in where:
                del where.pop(name).nodes[name]
        elif "_over" in mark.facts:
            for name in names:
                if name in where:
                    where.pop(name).back[name] = time
                    settled.clear()
        else:
            if names not in settled:
                silent = [name for name in names if not left_out[name]]
                new = [name for name in silent if name not in where]
                together = next((outage for outage in outages if outage.open() and time - outage.marks[0].time <= 600), None) if new else None
                if new and together is None:
                    outages.append(together := Outage())
                for name in new:
                    where[name] = together
                    together.nodes.setdefault(name)
                    together.back.pop(name, None)
                settled[names] = list({id(where[name]): where[name] for name in silent}.values())
            for outage in settled[names]:
                outage.marks.append(mark)
    return [outage for outage in outages if outage.nodes]


@lru_cache(maxsize=256)
def nodes_of(text: str) -> tuple[str, ...]:
    return tuple(clean(name) for name in expand_hosts(text, 5000)) or (clean(text),)


def most_in_an_hour(times: list[float]) -> int:
    """The most times within any hour. The times are in order."""
    return max((place + 1 - bisect_left(times, time - HOUR) for place, time in enumerate(times)), default=0)


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------


# Which topic a problem of alerts.py belongs to. All others are about jobs.
PROBLEM_TOPICS = {
    "gpu.hot": "hardware", "gpu.failed": "hardware", "room.hot": "hardware", "rack.power": "hardware", "disk.failed": "hardware", "part.failed": "hardware", "disk.full": "storage", "storage.down": "storage", "target.down": "service",
    "server.down": "system", "service.failed": "service", "server.restarted": "system", "memory.out": "system", "clock.wrong": "system", "aquila.off": "system", "aquila.trouble": "system", "link.down": "network", "gear.down": "network", "gear.failed": "hardware", "ups.power": "hardware", "cluster.silent": "network", "cluster.problem": "service",
    "kube.down": "service", "kube.node": "system", "kube.pod": "service",
    "service.down": "service", "service.certificate": "service", "task.late": "service", "task.failed": "service",
}
# Problems of this server itself, of the whole cluster, and of other clusters, whose servers have no name here.
NOTICED_HERE = {"slurm.down", "disk.full", "room.hot", "rack.power", "aquila.off", "aquila.trouble", "cluster.silent", "cluster.problem", "service.down", "service.certificate", "task.late", "task.failed", "kube.down", "kube.node", "kube.pod"}


class Answer:
    """Collects the events that belong into one answer, and counts them for the strip of time."""

    def __init__(self, now: float, hours: float, problems: Iterable[dict[str, Any]]) -> None:
        self.now = now
        self.since = now - hours * HOUR
        self.problems = list(problems)
        self.left_out = 0
        self._events: list[tuple[dict[str, Any], list[float]]] = []  # Each with the times of its lines.

    def add(self, thing: Thing, marks: list[Mark], *, facts: dict[str, Any] | None = None, leave_out: tuple[str, ...] = (), level: str = "", topic: str = "",
            ended: float | None = None, all_lines: bool = False) -> None:
        if not marks:
            return
        kind_topic, kind_level, _ = KINDS[thing.kind]
        known: dict[str, Any] = {}
        for mark in reversed(marks[-50:]):  # The newest line knows best, and older ones fill in what it does not say.
            for name, value in mark.facts.items():
                if not name.startswith("_") and name not in leave_out:
                    known.setdefault(name, value)
        if thing.kind in {"other_error", "other_warning"}:
            topic = topic_of(known["program"], known["text"])
        level, first, last = level or kind_level, marks[0].time, marks[-1].time
        begin = first - (LAST_WORDS if thing.kind in {"service_failed", "service_restarts"} else 1)
        lines = [line for line in reversed(thing.lines) if all_lines or begin <= line.time <= max(last, ended or 0) + 1]
        self._events.append(({
            "id": event_id(thing.kind, thing.host, thing.key), "kind": thing.kind, "level": "warn" if ended is not None and level == "bad" else level, "topic": topic or kind_topic, "host": thing.host,
            "facts": {**known, **(facts or {})}, "count": max(1, sum(mark.count for mark in marks)), "first": round(first, 3), "last": round(last, 3),
            "over": ended is not None, "ended": None if ended is None else round(ended, 3),
            "lines": [{"time": round(line.time, 3), "source": line.source, "text": line.text} for line in lines[:MOST_LINES]],
        }, [mark.time for mark in marks]))

    def problem(self, item: dict[str, Any], host: str) -> None:
        """What D-aquila noticed itself. It lasted from its start to its end, so it is in every piece of the strip between them."""
        ended = item.get("ended")
        if ended is not None and ended < self.since:
            return
        kind, place = item["kind"], item["place"]
        size, begin, until = (self.now - self.since) / PIECES, max(item["since"], self.since), self.now if ended is None else ended
        self._events.append(({
            "id": event_id("problem", kind, f"{place}:{int(item['since'])}"), "report": care.report_id(kind, place, item["since"]), "kind": "problem", "level": "bad" if ended is None and not item.get("calm") else "warn", "topic": PROBLEM_TOPICS.get(kind, "jobs"),
            "host": server_of(item, host), "facts": {"title": item["title"], "detail": item.get("detail") or ""},
            "count": 1, "first": round(item["since"], 3), "last": round(item["since"], 3), "over": ended is not None, "ended": None if ended is None else round(ended, 3), "lines": [],
        }, [begin + step * size for step in range(int((until - begin) / size) + 1)] + [until]))

    def noticed(self, kind: str) -> list[tuple[dict[str, Any], float, float]]:
        """The problems of one kind, and from when to when the log speaks of the same. A program looks at another server in its own time, so it can be a little earlier or later."""
        return [(item, item["since"] - 600, math.inf if item.get("ended") is None else item["ended"] + 60) for item in self.problems if item["kind"] == kind]

    def result(self) -> dict[str, Any]:
        strip = [[0, 0, 0] for _ in range(PIECES)]
        size = (self.now - self.since) / PIECES
        for event, times in self._events:
            for piece in {min(int((time - self.since) / size), PIECES - 1) for time in times if time >= self.since}:
                strip[piece][LEVELS.index(event["level"])] += 1
        # What somebody has to look at stays, however much else there is.
        events = sorted((event for event, _ in self._events), key=lambda event: (LEVELS.index(event["level"]), event["over"], -event["last"]))
        return {"events": sorted(events[:MOST_EVENTS], key=lambda event: -event["last"]), "left_out": self.left_out + len(events[MOST_EVENTS:]), "strip": strip}


def server_of(problem: dict[str, Any], host: str) -> str:
    """The server that a problem of alerts.py is about. What concerns the whole cluster is noticed on this one."""
    kind, place, title = problem["kind"], problem["place"], problem["title"]
    if problem.get("server"):
        return short_name(problem["server"])
    if kind in NOTICED_HERE or place.startswith(("/", "share ", "*")) or place == "prometheus":  # "*": several servers have the same, see inside.py.
        return host
    if kind == "part.failed":
        return short_name(place.split(":")[0])  # gpu01:fan:Fan 3A
    if kind == "disk.failed":
        if "/" in place:
            return place.split("/")[0]  # oss01/inside:3
        # A shelf has only a long number. Its title begins with the server, or holds it in brackets: Upper shelf (oss01 ME484) ...
        named = re.search(r"\((\S*[^\W\d]\S*)", title)
        return short_name((named[1] if named else title.split(" ")[0]).rstrip(")"))
    return short_name(title.split(" ")[0])


def is_named(server: str, problem: dict[str, Any]) -> bool:
    """Is this problem about that storage server, or about the disk of Lustre that it holds?"""
    said, storage = f"{problem['place']} {problem['title']} {problem.get('detail') or ''}", server.rpartition("-")[0]
    if server.startswith("MGC"):
        return "(MGS)" in said
    if storage and re.search(rf"(?:{re.escape(storage)}-\w+,? ){{6}}\S+ \d+", said, re.A):
        return True  # Of many disks it names only six, and says how many more there are.
    # Korean writes the next word without a space behind a name.
    return server in said and re.search(rf"(?<![\w-]){re.escape(server)}(?![\w-])", said, re.A) is not None


def event_id(kind: str, host: str, key: str) -> str:
    """The same in every answer. What somebody typed into a login does not get into it."""
    name = key.replace(" ", ":")
    return f"{kind}:{host}:{name}" if re.fullmatch(r"[\w.:@/+-]{0,80}", name, re.A) else f"{kind}:{host}:{hashlib.sha256(key.encode('utf-8', 'replace')).hexdigest()[:16]}"
