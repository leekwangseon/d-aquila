"""What happened on the servers, told by the lines of their logs.

Thirty-seven lines "Failed password for root from 10.0.0.5" are one event: somebody could not sign in, thirty-seven times. An event
has a kind and a few facts; the words for people are in the page. Nothing here runs a command or reads a file: d_aquila.py does that
and passes on the lines.

A line can be written by somebody who wants to mislead: the name that is typed into a login may hold a whole sentence of another
program. So the program that wrote a line decides how it is read, and names are cut and cleaned before anybody sees them.
"""

from __future__ import annotations

import hashlib
import re
import threading
from bisect import bisect_left, bisect_right, insort
from collections import Counter, OrderedDict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from functools import lru_cache
from typing import Any, NamedTuple

from backend.hardware import expand_hosts


HOUR, DAY = 3600, 86400
KEPT = 7 * DAY
# Everything is held in memory. Thousands of addresses that try passwords push out only each other, not the broken disk.
MOST_THINGS, MOST_LINES, MOST_HOSTS = 300, 20, 2000
MOST_MARKS, MOST_MARKS_IN_ALL = 5000, 60000
MOST_EVENTS, MOST_ORDINARY, MOST_HARMLESS = 300, 200, 50000
LONGEST_LINE, LONGEST_TEXT, LONGEST_COMMAND, LONGEST_NAME = 2000, 200, 120, 64
PIECES = 48
MANY_REFUSALS = 10
MANY_IN_AN_HOUR = 5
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
    "gpu_error": ("hardware", "warn", ("place", "xid")),
    "too_hot": ("hardware", "warn", ()),
    "file_system_error": ("storage", "bad", ("device",)),
    "storage_silent": ("storage", "bad", ("server",)),
    "storage_evicted": ("storage", "warn", ("target",)),
    "cable_out": ("network", "warn", ("card",)),
    "node_silent": ("jobs", "bad", ()),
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
    number: int = 0  # Windows gives every sentence a number, and the names in it apart from it.
    values: tuple[str, ...] = ()


# Colours of a terminal, and signs that nobody sees or that turn the direction of writing around.
COLOUR = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
UNSEEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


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


def writer_of(item: dict[str, Any]) -> tuple[str, bool]:
    """The program that wrote a line of the journal, and whether it may be somebody who only calls himself so.

    Everybody on a server can write a line and say that he is "sshd". What begins with _ was added by the journal itself.
    """
    said, real = str(item.get("SYSLOG_IDENTIFIER") or ""), str(item.get("_COMM") or "")
    if item.get("_TRANSPORT") == "kernel":
        return said or "kernel", False
    path = str(item.get("_EXE") or "")
    proper = (path.startswith(SYSTEM_FOLDERS) and path.rsplit("/", 1)[-1] in {said, "systemd-executor"}) if path else said in GONE_AT_ONCE
    proper = proper or item.get("_SYSTEMD_UNIT") == f"{said}.service"  # slurmctld can lie in a folder that all servers share.
    doubtful = (whole_number(item.get("_UID")) or 0) >= 1000 and not proper
    if said == "kernel" or (doubtful and said in KNOWN):
        return real if real != said else "", doubtful
    return said or real, doubtful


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
    source, doubtful = writer_of(item)
    process, unit = str(item.get("_PID") or item.get("SYSLOG_PID") or ""), str(item.get("UNIT") or "")
    if (unit and source.startswith("(")) or (source == "systemd" and (unit or item.get("_TRANSPORT") == "kernel")):
        source, process = "systemd", "1"  # A child of systemd that is about to become the program of a service. Newer versions write (sshd) as its name.
    return Line(time / 1e6, host, clean(source) or "?", text, whole_number(item.get("PRIORITY")), process, unit, str(item.get("_SYSTEMD_UNIT") or ""), boot, doubtful=doubtful)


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
    text = UNPRINTABLE.sub(lambda sign: chr(int(sign[1], 8)), text)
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
    text = f"{number}: {proper_text(str(row.get('Message') or '').strip())}"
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
    the same moment, and is counted only when that one is missing.
    """
    return [Rule(row[0], re.compile(row[1], re.S), row[2] if len(row) > 2 else {}) for row in rows]


PCI = r"(?:[0-9a-f]{4}:)?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]"
CARD = r"(?P<card>[\w.-]+)"
# mlx5_core 0000:5e:00.0 ens1f0: Link down - igb 0000:01:00.0 eno1: igb: eno1 NIC Link is Down - e1000e: eno1 NIC Link is Down
LINK = rf"(?:\S+ \S+ {CARD}: (?:\w+: )?(?:[\w.-]+ )?|\w+: (?!SATA |PCIe )(?P<card2>[\w.-]+):? )(?:NIC )?[Ll]ink(?: is)? "
KERNEL = rules(
    ("out_of_memory", r"(?:(?:Memory cgroup out|Out) of memory: )?Kill(?:ed)? process (?P<pid>\d+) \((?P<program>.+?)\)(?:,| |$)"),
    ("program_crashed", r"(?:traps: )?(?P<program>.+?)\[(?P<pid>\d+)\]:? (?:segfault at |general protection |trap |bad frame |unhandled .{0,60}fault)"),
    ("task_hung", r"INFO: task (?P<program>.+?):\d+ (?:<\w+> )?(?:is )?blocked (?:for more than \d+ seconds|on )"),
    ("task_hung", r"(?:NMI )?(?:watchdog: )?BUG: soft lockup - CPU#\d+ stuck for \d+s! \[(?P<program>.+?):\d+\]"),
    ("task_hung", r"(?:rcu: )?INFO: rcu_\w+ (?:self-detected stall|detected (?:expedited )?stalls) on "),
    ("kernel_trouble", r"(?P<what>(?:Kernel panic - |BUG: |Oops\b|kernel BUG at |Unable to handle kernel |Internal error: |(?:NMI )?watchdog: Watchdog detected hard LOCKUP"
                       r"|(?:general protection fault|invalid opcode|divide error|stack segment)\b[^\[]*\[#\d+\]).*)"),

    ("disk_error", r"(?:\w+: )?(?:I/O|critical medium|timeout) error, dev (?P<disk>[\w-]+), sector \d+(?: op \S*?\((?P<op>\w+)\))?"),
    ("disk_error", r"Buffer I/O error on dev(?:ice)? (?P<disk>[\w-]+), logical block \d+(?:, (?:lost )?\w+ page (?P<op>\w+))?", {"_more": True}),
    ("disk_error", r"sd \S+ \[(?P<disk>sd[a-z]+)\] .*?(?:Sense Key : (?:Medium|Hardware) Error|Add\. Sense: Unrecovered read error)", {"_more": True}),
    ("disk_error", r"nvme (?P<disk>nvme\d+): (?:I/O (?:tag )?\d+ .*\btimeout\b|controller is down|Device not ready|Disabling device after reset failure|Removing after probe failure)", {"what": "timeout"}),
    ("disk_error", r"(?P<disk>nvme\d+(?:c\d+)?n\d+): (?P<op>Read|Write)\(0x\w+\) @ LBA \d+", {"_more": True}),
    ("disk_error", r"(?P<disk>ata\d+(?:\.\d+)?): (?:failed command: (?P<op>[A-Z]+)|exception Emask|failed to IDENTIFY|qc timeout|revalidation failed|disable|(?:cmd|status:|error:|irq_stat|SError:) )", {"_more": True}),
    ("disk_error", r"md/raid\S*: Disk failure on (?P<disk>[\w-]+), disabling device"),
    ("disk_error", r"megaraid_sas \S+: \d+ \([^)]*/(?:CRIT|FATAL|DEAD)\) - .*?\b(?P<disk>[PV]D \w+(?:/\d+)?)"),

    ("memory_error", r"EDAC \S+: \d+ (?P<type>CE|UE) .*?\bon (?:(?:unknown|any) memory|(?P<place>.+?))(?: \(|$)"),
    ("device_error", rf"\S+ (?P<port>{PCI}): AER: (?:Multiple )?(?P<type>\w+)(?: \([\w-]+\))? error (?:message )?received(?:(?: from|:) (?P<place>{PCI}))?"),
    ("device_error", rf"\S+ (?P<place>{PCI}): (?:AER: )?PCIe Bus Error: severity=(?P<type>\w+)"),
    ("device_error", rf"\S+ (?P<place>{PCI}): (?:AER: )?\s*(?:device \[[0-9a-f:]+\] error status|\[ ?\d+\] |TLP Header|aer_\w+[:=]|Error of this Agent|can't recover|device recovery)", {"_more": True}),
    ("gpu_error", r"NVRM: Xid \((?P<place>[^)]*)\): (?P<xid>\d+)"),
    ("gpu_error", r"NVRM: GPU (?:PCI:)?(?P<gpu>[0-9a-f:]+)(?:\.0)?: GPU has fallen off the bus", {"xid": 79}),
    ("too_hot", r"(?:mce: )?(?P<what>CPU\d+): \w+ temperature (?:is )?above threshold"),
    ("too_hot", r"thermal (?P<what>\S+): (?:\S+: )?critical temperature reached"),
    ("too_hot", r"(?:mce: )?(?P<what>CPU\d+): \w+ temperature/speed normal", {"_over": True}),

    ("file_system_error", r"(?:EXT[234]|LDISKFS)-fs error \(device (?P<device>[^)\s]+)\)"),
    ("file_system_error", r"(?:EXT[234]|LDISKFS)-fs \((?P<device>[^)\s]+)\): (?:Remounting filesystem read-only|error count since last fsck|(?:warning: )?mounting fs with errors|I/O error while writing superblock)"),
    ("file_system_error", r"Aborting journal on device (?P<device>\S+?)(?:-\d+)?\."),
    ("file_system_error", r"XFS \((?P<device>[^)\s]+)\): (?:Metadata (?:corruption|CRC error) detected|Internal error|Corruption (?:detected|of in-memory data)|Filesystem has been shut down"
                          r"|xfs_do_force_shutdown|[Ll]og I/O [Ee]rror|metadata I/O error|Please unmount the filesystem|Unmount and run xfs_repair|First \d+ bytes of corrupted)"),
    ("file_system_error", r"BTRFS (?:error|critical) \(device (?P<device>[^)\s]+)\)"),
    # "still trying" goes on until "OK". "timed out" is said for a program that does not wait, and nothing follows.
    ("storage_silent", r"(?:nfs|lockd|rpcbind): server (?P<server>\S+) not responding, timed out", {"_once": True}),
    ("storage_silent", r"(?:nfs|lockd|rpcbind): server (?P<server>\S+) not responding"),
    ("storage_silent", r"(?:nfs|lockd|rpcbind): server (?P<server>\S+) OK", {"_over": True}),
    ("storage_silent", r"Lustre(?:Error)?: (?:[\d-]+: )?(?P<server>[\w.@-]+?)(?:-(?:osc|mdc|lwp|osp)-\S+)?: Connection to \S+ \(at \S+\) was lost"),
    ("storage_silent", r"LustreError: 11-0: (?P<server>[\w.@-]+?)-(?:osc|mdc|lwp|osp)-\S+: operation \w+ to node \S+ failed", {"_more": True}),
    ("storage_silent", r"Lustre: (?P<server>[\w.@-]+?)(?:-(?:osc|mdc|lwp|osp)-\S+)?: Connection restored to ", {"_over": True}),
    ("storage_evicted", r"LustreError: (?:[\d-]+: )?(?P<target>[\w.@-]+?)(?:-(?:osc|mdc|lwp|osp)-\S+)?: This client was evicted by "),

    ("cable_out", rf"{LINK}[Dd]own\b"),
    ("cable_out", rf"{LINK}[Uu]p\b", {"_over": True}),
    ("cable_out", rf"[\w.-]+: (?:\(slave {CARD}\): )?link status definitely down(?: for interface (?P<card2>[\w.-]+))?"),
    ("cable_out", rf"[\w.-]+: (?:\(slave {CARD}\): )?link status definitely up(?: for interface (?P<card2>[\w.-]+))?", {"_over": True}),
    ("cable_out", rf"IPv6: ADDRCONF\(NETDEV_\w+\): {CARD}: link is not ready", {"_if_up": True}),
    ("cable_out", rf"IPv6: ADDRCONF\(NETDEV_\w+\): {CARD}: link becomes ready", {"_over": True}),
)
# A card of docker and its like comes and goes with every container.
VIRTUAL_CARD = re.compile(r"(?:veth|docker|br-|virbr|vnet|vif|tap|tun|cni|cali|flannel|cilium|lxc|lxd|podman|nerdctl|wg|vxlan|dummy|ifb|lo$)")
# The floppy drive that every virtual machine claims to have, the CD that the board management offers, and files that look like disks.
NO_DISK = re.compile(r"(?:fd|sr|loop|ram|zram|nbd)\d+")
# What stands on top of a disk, or before it. The line about the disk itself has the better name.
NEAR_DISK = re.compile(r"ata\d|dm-\d|md\d|$")

DUMPED = r".*?\bProcess (?P<pid>\d+) \((?P<program>.+?)\)"
PASSWORD_CHANGED = r"pam_unix\(\S+?:chauthtok\): password changed for (?P<user>\S+)"
SMART = r"Device: (?:/dev/)?(?:bus/\d+ \[)?(?P<disk>[\w+-]+)\]?(?: \[[^\]]*\])?, "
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
        ("too_hot", SMART.replace("disk", "what") + r"Temperature \d+ Celsius reached critical limit"),
    ),
    "mdadm": rules(
        ("disk_error", r"(?:Fail|FailSpare) event detected on md device \S+?, component device (?:/dev/)?(?P<disk>[\w-]+)"),
        ("disk_error", r"(?:DegradedArray|DeviceDisappeared|Fail\w*) event detected on md device (?:/dev/)?(?P<disk>[\w/-]+)"),
    ),
    "zed": rules(
        ("disk_error", r".*\bvdev(?:_path)?=(?:\S*/)?(?P<disk>[\w:.-]+).*\bvdev_state=(?:FAULTED|DEGRADED|UNAVAIL|REMOVED)"),
        ("disk_error", r".*\bvdev state changed\b.*(?:FAULTED|DEGRADED|UNAVAIL|REMOVED)"),
        ("disk_error", r".*\bclass=(?:io|checksum|data)\b.*\bvdev(?:_path)?=(?:\S*/)?(?P<disk>[\w:.-]+)", {"what": "read"}),
    ),
    "slurmctld": rules(
        ("node_silent", r".*?\bNodes (?P<nodes>\S+) not responding"),
        ("node_silent", r".*?\b[Nn]ode (?P<nodes>\S+) (?:now responding|returned to service)", {"_over": True, "_more": True}),
    ),
    "slurmstepd": rules(("out_of_memory", r".*?\bDetected \d+ oom[-_]kill event(?:\(s\))? in (?:StepId=|step )(?P<job>\d+)")),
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
        elif name == "xid":
            facts["xid"] = int(value[:6])
        else:
            facts[{"card2": "card", "port": "place"}.get(name, name)] = clean(value, {"what": LONGEST_TEXT, "nodes": LONGEST_LINE}.get(name, LONGEST_NAME))
    return facts


SSH = {"sshd", "sshd-session", "sshd-auth"}
ADDRESS = r"(?P<from>\S+)"
ACCEPTED = re.compile(rf"Accepted (?P<how>\S+) for (?P<user>.+?) from {ADDRESS} port \d+")
# What stands for one more password. The name can be a sentence with "from" in it, so the last address of the line is the true one.
TRIED = re.compile(rf"Failed (?:password|keyboard-interactive\S*|gssapi\S*) for (?:invalid user |illegal user )?(?P<user>.*) from {ADDRESS} port \d+(?: ssh2?)?")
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
NO_PASSWORD = re.compile(r"incorrect password|password is required|no tty present|terminal is required|must have a tty|authentication failure|account validation", re.I)

UNIT = r"\S+\.(?:service|socket|mount|automount|swap|timer|path|target)"
FAILED = re.compile(rf"(?P<unit>{UNIT}): Failed with result '(?P<result>[\w-]+)'")
NOT_STARTED = re.compile(rf"Failed to (?:start|mount|listen on|activate swap) (?:(?P<unit>{UNIT}) - )?(?P<name>.*?)\.?")
NOT_EVEN_TRIED = re.compile(rf"Dependency failed for (?:(?P<unit>{UNIT}) - )?(?P<name>.*?)\.?")
RESTARTED = re.compile(rf"(?P<unit>{UNIT}): Scheduled restart job, restart counter is at \d+")
STARTED = re.compile(rf"(?:Started|Finished|Mounted|Listening on|Activated swap) (?:(?P<unit>{UNIT}) - )?(?P<name>.*?)\.?")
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
REPORT_WORSE = re.compile(r"uncorrected|(?:severity|type): (?:fatal|recoverable)|machine check exception|\|ue\|", re.I)
REPORT_CORRECTED = re.compile(r"corrected|\|ce\|", re.I)
REPORT_PLACE = re.compile(rf"\s*fru_text: (?P<fru>\S.*)|.*\bdevice_id: (?P<device>{PCI})|.*\b(?P<bank>Bank \d+)")

# Lines that call themselves a warning or worse, and of which somebody who looks after the server never has to hear. By the program.
HARMLESS: dict[str, tuple[str, ...]] = {
    "kernel": (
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
        r"NVRM: loading NVIDIA ", r"NVRM: GPU at \S+: GPU-", r"NVRM: GPU Board Serial Number", r"(?:resource: )?resource sanity check: ", r"caller \S+ .*mapping multiple BARs",
        # Known weak points of a kind of processor, told at every start. Nothing has happened.
        r"(?:MDS|TAA|MMIO Stale Data|RETBleed|Spectre V2|VMSCAPE|SRSO|ITS)\b.*(?:data leaks? possible|vulnerable|SMT on)", r"Speculative Return Stack Overflow: ",
        # They say how often they left out a line that stands above.
        r"\S+: \d+ callbacks suppressed", r"Lustre(?:Error)?: (?:\d+:\d+:\(\S+\(\)\) )?Skipped \d+ previous similar message",
        # Lustre says on this level that it was connected, or taken away.
        r"Lustre: (?:Mounted|Unmounted) \S+",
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
    ),
    "systemd-resolved": (
        # It asks the name server in a simpler way, and gets its answer.
        r"Using degraded feature set ", r"Server returned error \w+, mitigating potential DNS violation",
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
    "hardware": re.compile(r"NVRM|nvidia|mce|EDAC|ata\d|sd |scsi|nvme|megaraid|mpt\d|pcieport|pci |PCI|usb|ipmi|thermal|\{\d+\}\[Hardware"),
    "storage": re.compile(r"nfs|NFS|lockd|RPC|rpc|Lustre|LNet|LDISKFS|XFS|EXT4|BTRFS|FAT-fs|CIFS|ceph|libceph|ZFS|mmfs|beegfs|md\b|md/|device-mapper|dm-\d|Buffer I/O|blk_|block |I/O error|critical "),
    "network": re.compile(r"mlx|igb|ixgbe|i40e|ice |bnxt|bnx2|tg3|e1000|r8169|bond\d|IPv[46]|TCP|net|NETDEV|infiniband|ib\d"),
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
KNOWN = {"sudo", "systemd", *SSH, *PROGRAMS}
# What to ask the journal for among the lines that do not call themselves a warning. Whatever the rules above can use of them has to be in it.
TALKERS = ("chronyd", "zed", "mdadm", "slurmstepd", "abrt-hook-ccpp", "abrt-notification", "systemd-coredump", "rsyslogd", "slurmd", "slurmdbd", "dockerd")
WORTH = "|".join((
    r"Linux version |segfault at |general protection |traps: |oom-kill:|killed as a result of limit|Killed process |[Ll]ink (is )?([Uu]p|[Dd]own|not ready|becomes|status definitely)",
    r"server \S+ (OK|not responding)|Connection (restored|to \S+ \(at )|temperature|NVRM: |AER: |PCIe Bus Error|Hardware Error|EDAC MC|I/O error|Sense Key|Add. Sense|Disk failure|/(CRIT|FATAL|DEAD)\) - ",
    r"Accepted |Failed (password|keyboard|gssapi)|[Ii]nvalid user |authenticating user |authentication (failure|success)|not allowed because|ROOT LOGIN|FAILED SU|COMMAND=",
    r"new user: |delete user |change user |password changed|password for '|System clock |Selected source|class=|event detected|dumped core|killed by |crashed in |[Nn]o space left on device|oom.kill event",
))
WORTH_OF_SLURM = r"not responding|now responding|returned to service|[Nn]o space left on device"


# ---------------------------------------------------------------------------
# The book of what happened
# ---------------------------------------------------------------------------


class Mark(NamedTuple):
    time: float
    count: int  # 0 when the line only tells more about something that is counted already.
    facts: dict[str, Any]


def _when(item: Mark | Line) -> float:
    return item.time


# Of these the order of the lines tells what happened, so two of them cannot be put together.
STORIES = {"service", "cable_out", "node_silent"}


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
        self.marks[:half] = [] if self.kind in STORIES else [
            Mark(second.time, first.count + second.count, {**first.facts, **second.facts}) for first, second in zip(self.marks[:half:2], self.marks[1:half:2])]


@dataclass(slots=True)
class Boot:
    """The time from one start of a server to its end."""

    first: float
    last: float
    named: bool  # The journal gives every start a name. In a file only the first line of the kernel shows it.
    signs: list[Line] = field(default_factory=list)  # The lines that say that the server was started, or how.
    whole: bool = False  # Its end was read. Without that nobody can say that it ended without a word.
    crashed: bool = False  # Windows says so itself.
    leaving: float = 0.0  # When it said that it is going to stop, and until when that counts.
    goodbye: float = 0.0
    end: deque[Line] = field(default_factory=lambda: deque(maxlen=6))

    def said_goodbye(self) -> bool:
        return self.last <= self.goodbye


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
SAME_MOMENT = {"too_hot": 1, "memory_error": 1, "device_error": 1, "gpu_error": 1, "file_system_error": 1, "clock_wrong": 1, "account_changed": 2}


class Book:
    """What happened on all servers in the last seven days. Lines may come in any order, as they come from several places."""

    def __init__(self, host: str) -> None:
        self.host = host
        self.things: dict[str, dict[tuple[str, str], Thing]] = {}
        self.boots: dict[str, dict[str, Boot]] = {}
        self.harmless: list[float] = []
        self.ordinary: list[dict[str, Any]] = []
        self.pushed_out: deque[float] = deque(maxlen=MOST_MARKS)
        self._attempts: OrderedDict[tuple[str, str], Attempt] = OrderedDict()
        self._victims: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
        self._names: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._groups: dict[str, Group] = {}
        self._units: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def add(self, lines: Iterable[Line], now: float) -> None:
        """Read more lines, in the order of their time."""
        with self._lock:
            lines = [line for line in lines if line.time >= now - KEPT]
            for line in lines:
                line.time = min(line.time, now)  # The clock of another server can be wrong.
            rows = [{"time": round(line.time, 3), "host": line.host, "source": line.source, "text": line.text, "priority": line.priority} for line in sorted(lines, key=_when)[-MOST_ORDINARY:]]
            # Some lines are read twice, because they answer two questions.
            once = {(row["time"], row["host"], row["source"], row["text"]): row for row in self.ordinary + rows}
            self.ordinary = sorted(once.values(), key=lambda row: row["time"])[-MOST_ORDINARY:]
            for line in lines:
                self._read(line)
            self._tidy(now)

    def ended(self, lines: list[Line]) -> None:
        """The last lines before a start of this server. Here they only show whether it said that it stops; what else they tell is read with all the others."""
        with self._lock:
            for line in lines:
                self._follow_boot(line)
                self.boots[line.host][line.boot].whole = True

    def failing(self) -> list[str]:
        """The units of this server that failed some time. Who reads only a part of the journal has to ask when they were started again."""
        with self._lock:
            return [name if re.fullmatch(UNIT, name) else f"{name}.service" for host, name in self.things.get("service", {}) if host == self.host]

    def _tidy(self, now: float) -> None:
        before = now - KEPT
        for things in self.things.values():
            for thing in things.values():
                thing.forget(before)
                while len(thing.marks) > MOST_MARKS:
                    thing.thin()
            for place in [place for place, thing in things.items() if not thing.marks and not thing.ends]:
                self.harmless += [line.time for line in things.pop(place).lines if line.priority is not None and line.priority <= 4]  # Nothing came of it.
            for place in sorted(things, key=lambda place: (bool(things[place].marks), things[place].last()))[:-MOST_THINGS]:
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
        for memory in (self._attempts, self._victims, self._names):
            while len(memory) > MOST_MARKS:
                memory.popitem(last=False)

    # --- reading a line ------------------------------------------------------

    def _read(self, line: Line) -> None:
        self._follow_boot(line)
        loud = line.priority is None or line.priority <= 4
        if loud and is_harmless(line):
            self.harmless += [line.time] if line.priority is not None else []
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
        if rule.kind == "cable_out" and VIRTUAL_CARD.match(facts.get("card", "lo")):
            return True
        if rule.kind == "disk_error":
            if NO_DISK.fullmatch(facts.get("disk", "")):
                return False
            key = whole_disk(facts.get("disk", ""))
        if "pid" in rule.pattern.groupindex:
            # The kernel and the program that collects crashes tell of the same one.
            about = self._about(rule.kind, line, found["pid"])
            facts["_process"], count, about["counted"] = found["pid"], 0 if about.get("counted") else None, True
        if line.source == "slurmstepd" and (known := self._thing_near("out_of_memory", line)):
            key, count = known.key, 0
        self._mark(rule.kind, line, facts, key, count)
        return True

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
        line.owner = clean((line.unit or line.owner).removesuffix(".service")) or ("" if line.doubtful else line.source)
        self._mark("other_error" if (line.priority or 0) <= 3 else "other_warning", line, {"program": line.source, "text": text, "_owner": line.owner}, f"{line.source} {without_numbers(text)}")

    # --- the kernel ----------------------------------------------------------

    def _kernel(self, line: Line) -> bool:
        group = self._groups.get(line.host)
        if group and not 0 <= line.time - group.time <= 5:
            group = None
        report = REPORT.match(line.text)
        if report:
            self._report(line, report["said"], group)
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
        if REPORT_WORSE.search(said):
            group.facts["corrected"] = False
        elif REPORT_CORRECTED.search(said):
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
            how = "password" if found["how"].startswith(("password", "keyboard")) else "key"
            self._mark("login", line, {"user": clean(found["user"]), "from": clean(found["from"]), "how": how})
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
        facts = {"from": attempt.address, "user": clean(said.get("user") or ""), "_process": line.process}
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
        why = "not_allowed" if NOT_ALLOWED.search(said) else "password" if NO_PASSWORD.search(said) else ""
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
        if found := FAILED.match(text):
            self._units[line.host] = (line.time, found["unit"])
            return self._service(line, found["unit"], "failed", why=WHY.get(found["result"]))
        if found := NOT_STARTED.fullmatch(text):
            time, last = self._units.get(line.host, (0.0, ""))
            return self._service(line, found["unit"] or line.unit or (last if 0 <= line.time - time <= 5 else ""), "failed", found["name"])
        if found := NOT_EVEN_TRIED.fullmatch(text):
            unit = found["unit"] or line.unit
            # What failed before it says so itself. Only a service that is missing now is worth a word.
            return self._service(line, unit, "failed", found["name"]) if unit.endswith(".service") else True
        if found := RESTARTED.match(text):
            return self._service(line, found["unit"], "again")
        if found := STARTED.fullmatch(text):
            return self._service(line, found["unit"] or line.unit or self._names.get((line.host, found["name"]), ""), "started", found["name"])
        if found := OUT_OF_MEMORY.match(text):
            return self._service_without_memory(line, found["unit"])
        found = ON_THE_WAY.match(text)
        return found is not None and self._service(line, found["unit"], "on the way")

    def _service(self, line: Line, unit: str, did: str, name: str = "", why: str | None = None) -> bool:
        """What systemd says about one service. What it means shows only in the order of it all, see _tell_service."""
        if not re.fullmatch(UNIT, unit) or PASSING_UNIT.fullmatch(unit):
            return False
        if QUIET_UNIT.fullmatch(unit):
            self.harmless += [line.time] if line.priority is not None and line.priority <= 4 else []
            return True
        service, name = clean(unit.removesuffix(".service")), clean(name)
        if did == "started" and (line.host, service) not in self.things.get("service", {}):
            return True
        if name:
            self._names[line.host, name] = unit
        self._note_service(line, service, did, {**({"name": name} if name not in {"", service, unit} else {}), **({"why": why} if why else {})})
        return True

    def _note_service(self, line: Line, service: str, did: str, facts: dict[str, Any]) -> None:
        thing = self._thing("service", line.host, service)
        if did != "on the way":
            # "Failed with result" and "Failed to start" are one failure.
            last = thing.marks[-1] if thing.marks else None
            same = did == "failed" and last is not None and last.facts["_did"] == "failed" and abs(line.time - last.time) <= 5
            insort(thing.marks, Mark(line.time, int(did != "started" and not same), {"_did": did, "service": service, **facts}), key=_when)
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
            boot.leaving = line.time if line.time > boot.goodbye else min(boot.leaving, line.time)
            boot.goodbye = max(boot.goodbye, line.time + seconds)
        if not boot.end or (line.time >= boot.end[-1].time and line != boot.end[-1]):
            boot.end.append(line)

    def _starts(self, host: str) -> list[tuple[Boot, Boot | None]]:
        """The starts of a server that are certain, each with the time before it."""
        boots = sorted(self.boots.get(host, {}).values(), key=lambda boot: boot.first)
        return [(boot, before) for before, boot in zip([None, *boots], boots) if boot.signs or (before is not None and before.named and boot.named)]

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
                # The fourth value of 7031 says what Windows does about it, and 1 means that it starts the service again.
                again = line.number == 7031 and value(3) == "1"
                self._note_service(line, value(0), "again" if again else "failed", {"name": value(0), **({} if line.number == 7000 else {"why": "crash"})})
            case "disk", 7 | 11 | 51 | 153:
                disk = re.search(r"Harddisk\d+", f"{' '.join(line.values)} {line.text}")
                what = {7: "read", 153: "timeout"}.get(line.number)
                self._mark("disk_error", line, {**({"disk": disk[0]} if disk else {}), **({"what": what} if what else {})})
            case "Microsoft-Windows-WHEA-Logger", 17 | 47:
                self._mark("device_error" if line.number == 17 else "memory_error", line, {"corrected": True})
            case "Application Error" | ".NET Runtime", 1000 | 1026:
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
            answer, problems = Answer(now, hours), list(problems)
            for problem in problems:
                answer.problem(problem, self.host)
            for kind, things in self.things.items():
                tell = getattr(self, f"_tell_{kind}", None) or self._tell_plain
                for thing in things.values():
                    tell(answer, thing)
            for host in self.boots:
                self._tell_starts(answer, host)
            answer.left_out += sum(1 for time in self.pushed_out if time >= answer.since)
            answer.spare(problems)
            return {**answer.result(), "ordinary": {"lines": self.ordinary[::-1]}, "harmless": len(self.harmless) - bisect_left(self.harmless, answer.since)}

    def _ended(self, thing: Thing, last: float) -> float | None:
        """When it was said to be over. What was wrong before the server was started anew is over too: if not, it says so again."""
        ends = thing.ends[bisect_left(thing.ends, last):][:1] + [boot.first for boot, _ in self._starts(thing.host) if boot.first > last][:1]
        return min(ends, default=None)

    def _tell_plain(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        answer.add(thing, marks, ended=self._ended(thing, marks[-1].time) if marks and thing.ends else None)

    def _tell_storage_silent(self, answer: Answer, thing: Thing) -> None:
        """This lasts until something says that it is over. Until then it belongs into every answer, however long ago it began."""
        if not thing.marks:
            return
        last = thing.marks[-1]
        ended = self._ended(thing, last.time)
        if ended is None and last.facts.get("_once") and answer.now - last.time > HOUR:
            ended = last.time
        answer.add(thing, thing.since(answer.since) or (thing.marks if ended is None else []), ended=ended)

    def _tell_login_refused(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        users = Counter(mark.facts["user"] for mark in marks if "user" in mark.facts)
        facts = {"users": [name for name, _ in users.most_common(5)], "user_count": len(users)} if users else {}
        answer.add(thing, marks, facts=facts, leave_out=("user",), level="warn" if sum(mark.count for mark in marks) >= MANY_REFUSALS else "info")

    def _tell_login(self, answer: Answer, thing: Thing) -> None:
        """A password that was right after many that were wrong was probably guessed."""
        plain, guessed, most = [], [], 0
        for mark in thing.since(answer.since):
            wrong = self.things.get("login_refused", {}).get((thing.host, mark.facts["from"])) if mark.facts["how"] == "password" else None
            before = 0
            if wrong:
                until = bisect_right(wrong.marks, mark.time, key=_when)
                before = sum(item.count for item in wrong.marks[max(0, until - 1000):until] if item.time >= mark.time - HOUR)
            (guessed if before >= MANY_REFUSALS else plain).append(mark)
            most = max(most, before)
        answer.add(thing, plain)
        answer.add(Thing("login_guessed", thing.host, thing.key, lines=thing.lines), guessed, facts={"failures": most}, leave_out=("how",))

    def _tell_out_of_memory(self, answer: Answer, thing: Thing) -> None:
        """A job that wanted more than it had asked for was stopped by its own limit. The server is well."""
        own: list[Mark] = []
        others: list[Mark] = []
        job, service = "", False
        for mark in thing.since(answer.since):
            stories = (self._victims.get(("out_of_memory", thing.host, process), {}) for process in (mark.facts.get("_process", "-"), ""))
            about = next((story for story in stories if story.get("group") and abs(story["time"] - mark.time) <= 300), {})
            of_job = OF_JOB.search(about.get("group", ""))
            job = mark.facts.get("job") or (of_job[1] if of_job else job)
            (own if "job" in mark.facts or (of_job and about["limited"]) else others).append(mark)
            service = service or "_service" in mark.facts or mark.facts.get("program") in SERVICES or OF_SERVICE.search(about.get("group", "")) is not None
        if own and not any(mark.count for mark in own):
            own, others = sorted(own + others, key=_when), []  # The kernel did not say which job it was, but slurmstepd did.
        facts = {"job": job} if job else {}
        answer.add(Thing(thing.kind, thing.host, f"{thing.key} job".strip(), lines=thing.lines), own, facts=facts, level="info", topic="jobs")
        answer.add(thing, others, facts={} if own else facts, level="bad" if service else "warn")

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
        better = [item for item in self.things.get(thing.kind, {}).values() if item.host == thing.host and not NEAR_DISK.match(item.key)]
        return [mark for mark in thing.since(answer.since) if not any(item.near(mark.time, 10) for item in better)]

    def _tell_hardware_report(self, answer: Answer, thing: Thing) -> None:
        for kind in ("memory_error", "device_error"):
            marks = [mark for mark in self._not_told_better(Thing(kind, thing.host, "", thing.marks), answer) if mark.facts.get("_device", False) == (kind == "device_error")]
            self._tell_memory_error(answer, Thing(kind, thing.host, "report", marks, lines=thing.lines))

    def _tell_memory_error(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        broken = any(mark.facts.get("corrected") is False for mark in marks)
        answer.add(thing, marks, facts={"corrected": False} if broken else {}, level="bad" if broken else "warn")

    _tell_device_error = _tell_memory_error

    def _tell_gpu_error(self, answer: Answer, thing: Thing) -> None:
        marks = thing.since(answer.since)
        number = marks[-1].facts["xid"] if marks else 0
        answer.add(thing, marks, level="bad" if number in XID_BAD else "info" if number in XID_OF_PROGRAMS else "warn")

    def _tell_cable_out(self, answer: Answer, thing: Thing) -> None:
        """Count how often a cable was out that had worked before."""
        starts = self._starts(thing.host)
        ends = [(before.leaving, before.last) for _, before in starts if before and before.said_goodbye()]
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
            expected = up is False or (up is None and ("_if_up" in mark.facts or time - start < 180)) or any(leaving <= time <= last for leaving, last in ends)
            outs += [] if expected else [mark]
            up = False
        if not outs:
            return
        recent = [mark for mark in outs if mark.time >= answer.since]
        often = most_in_an_hour([mark.time for mark in recent]) >= MANY_IN_AN_HOUR
        ended = self._ended(thing, outs[-1].time)
        if often and answer.now - outs[-1].time < HOUR:
            ended = None  # One that comes and goes is up again after every time. It counts as repaired when it stays.
        answer.add(thing, recent or (outs[-1:] if ended is None else []), facts={"times": max(1, len(recent))}, level="bad" if often else "warn", ended=ended)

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

    def _tell_service(self, answer: Answer, thing: Thing) -> None:
        """A failure after which systemd starts the service again is a restart. One without that is a service that stands still."""
        others = [other for kind in ("other_error", "other_warning") for other in self.things.get(kind, {}).values() if other.host == thing.host]
        reasons = [line for other in others for line in other.lines if line.owner == thing.key and self._failed_after(thing.host, thing.key, line.time)]
        lines = sorted(thing.lines + reasons, key=_when)
        # While a server is being shut down, many a service does not end the way it should. Nobody has to look after that.
        leaving = [(before.leaving, before.last) for _, before in self._starts(thing.host) if before and before.said_goodbye()]
        stopped: list[Mark] = []
        restarts: list[Mark] = []
        failure: list[Mark] = []
        starts: list[float] = []
        for mark in thing.marks:
            did = mark.facts["_did"]
            if any(begin <= mark.time <= end for begin, end in leaving):
                continue
            if did == "failed":
                stopped += failure if mark.count else []
                failure = [mark] if mark.count else [*failure, mark]
            elif did == "again":
                calm = not failure and "why" not in mark.facts
                restarts += [*(Mark(item.time, 0, item.facts) for item in failure), Mark(mark.time, 1, {**mark.facts, "_calm": True} if calm else mark.facts)]
                failure = []
            else:
                starts.append(mark.time)
                stopped, failure = stopped + failure, []
        stopped += failure
        known = {name: value for mark in thing.marks for name, value in mark.facts.items() if name in {"service", "name"}}
        self._tell_stopped(answer, Thing("service_failed", thing.host, thing.key, stopped, starts, lines), known)
        self._tell_restarts(answer, Thing("service_restarts", thing.host, thing.key, restarts, starts, lines), stopped[-1].time if stopped else 0.0)

    def _tell_stopped(self, answer: Answer, thing: Thing, known: dict[str, Any]) -> None:
        if thing.marks:
            ended = self._ended(thing, thing.marks[-1].time)
            answer.add(thing, thing.since(answer.since) or (thing.marks[-1:] if ended is None else []), facts=known, ended=ended)

    def _tell_restarts(self, answer: Answer, thing: Thing, stopped: float) -> None:
        marks = thing.since(answer.since)
        often = most_in_an_hour([mark.time for mark in marks if mark.count]) >= MANY_IN_AN_HOUR
        if not often:
            # It ended without a mistake and was started again, as it is told to: a console after a logout, the journal at every start of the server.
            marks = [mark for mark in marks if "_calm" not in mark.facts]
        times = [mark.time for mark in marks if mark.count]
        if not times:
            return
        # It runs for a moment after every start. Only an hour without a new one shows that it is well, or that systemd has given up.
        ended = stopped if stopped > times[-1] else None
        if ended is None and answer.now - times[-1] >= HOUR:
            ended = next((time for time in thing.ends if time >= times[-1]), times[-1])
        answer.add(thing, marks, facts={"times": len(times)}, leave_out=("why", "name"), level="bad" if often else "warn", ended=ended)

    def _tell_node_silent(self, answer: Answer, thing: Thing) -> None:
        """Nodes that fell silent together are one event. slurmctld names all silent ones again and again, until they answer."""
        outages: list[Outage] = []
        where: dict[str, Outage] = {}
        settled: dict[tuple[str, ...], list[Outage]] = {}
        for mark in thing.marks:
            names = nodes_of(mark.facts["nodes"])
            if "_over" in mark.facts:
                for name in names:
                    if name in where:
                        where.pop(name).back[name] = mark.time
                        settled = {}
                continue
            if names not in settled:
                new = [name for name in names if name not in where]
                together = next((outage for outage in outages if outage.open() and mark.time - outage.marks[0].time <= 600), None) if new else None
                if new and together is None:
                    together = Outage()
                    outages.append(together)
                for name in new:
                    where[name] = together
                    together.nodes.setdefault(name)
                    together.back.pop(name, None)
                settled[names] = list({id(where[name]): where[name] for name in names}.values())
            for outage in settled[names]:
                outage.marks.append(mark)
        same: dict[tuple[str, ...], list[Outage]] = {}
        for outage in outages:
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


@dataclass(slots=True)
class Outage:
    """Nodes that stopped to answer at about the same time."""

    nodes: dict[str, None] = field(default_factory=dict)
    marks: list[Mark] = field(default_factory=list)
    back: dict[str, float] = field(default_factory=dict)

    def open(self) -> bool:
        return len(self.back) < len(self.nodes)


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
PROBLEM_TOPICS = {"gpu.hot": "hardware", "part.failed": "hardware", "disk.failed": "storage", "disk.full": "storage", "storage.down": "storage", "target.down": "service", "aquila.off": "system", "cluster.silent": "network", "cluster.problem": "service"}


class Answer:
    """Collects the events that belong into one answer, and counts them for the strip of time."""

    def __init__(self, now: float, hours: float) -> None:
        self.now = now
        self.since = now - hours * HOUR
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
        kind, place, title = item["kind"], item["place"], item["title"]
        of_this_server = kind in {"slurm.down", "disk.full", "aquila.off", "cluster.silent", "cluster.problem"} or place.startswith("/") or place == "prometheus"
        size, begin, until = (self.now - self.since) / PIECES, max(item["since"], self.since), self.now if ended is None else ended
        self._events.append(({
            "id": event_id("problem", kind, f"{place}:{int(item['since'])}"), "kind": "problem", "level": "bad" if ended is None else "warn", "topic": PROBLEM_TOPICS.get(kind, "jobs"),
            "host": host if of_this_server else short_name(title.split(" ")[0]), "facts": {"title": title, "detail": item.get("detail") or ""},
            "count": 1, "first": round(item["since"], 3), "last": round(item["since"], 3), "over": ended is not None, "ended": None if ended is None else round(ended, 3), "lines": [],
        }, [begin + step * size for step in range(int((until - begin) / size) + 1)] + [until]))

    def spare(self, problems: list[dict[str, Any]]) -> None:
        """Leave out what the log says about a server when D-aquila noticed the same itself, at the same time."""
        def told(event: dict[str, Any]) -> bool:
            kind = {"node_silent": "node.down", "storage_silent": "storage.down"}.get(event["kind"])
            if kind is None:
                return False
            until = event["ended"] or self.now
            same = [item for item in problems if item["kind"] == kind and item["since"] <= until + 600 and (item.get("ended") or self.now) >= event["first"] - 600]
            silent = event["facts"].get("nodes") or [event["facts"].get("server", "")]
            return len(silent) >= event["facts"].get("node_count", 1) and all(any(is_named(name, item) for item in same) for name in silent)

        self._events = [(event, times) for event, times in self._events if not told(event)]

    def result(self) -> dict[str, Any]:
        strip = [[0, 0, 0] for _ in range(PIECES)]
        size = (self.now - self.since) / PIECES
        for event, times in self._events:
            for piece in {min(int((time - self.since) / size), PIECES - 1) for time in times if time >= self.since}:
                strip[piece][LEVELS.index(event["level"])] += 1
        # What somebody has to look at stays, however much else there is.
        events = sorted((event for event, _ in self._events), key=lambda event: (LEVELS.index(event["level"]), event["over"], -event["last"]))
        return {"events": sorted(events[:MOST_EVENTS], key=lambda event: -event["last"]), "left_out": self.left_out + len(events[MOST_EVENTS:]), "strip": strip}


def is_named(server: str, problem: dict[str, Any]) -> bool:
    """Is this problem about that server, or about the disk of Lustre that it holds?"""
    return re.search(rf"(?<![\w-]){re.escape(server)}(?![\w-])", f"{problem['place']} {problem['title']} {problem.get('detail') or ''}") is not None


def event_id(kind: str, host: str, key: str) -> str:
    """The same in every answer. What somebody typed into a login does not get into it."""
    name = key.replace(" ", ":")
    return f"{kind}:{host}:{name}" if re.fullmatch(r"[\w.:@/+-]{0,80}", name, re.A) else f"{kind}:{host}:{hashlib.sha256(key.encode('utf-8', 'replace')).hexdigest()[:16]}"
