from __future__ import annotations

import re
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import happened  # noqa: E402
from backend.happened import Book, file_time, from_file, from_journal, from_windows, hide_secrets  # noqa: E402


NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc).timestamp()
START = NOW - 7200
OPS = {"sshd", "sshd-session", "sudo", "su", "useradd", "userdel", "usermod", "passwd", "chpasswd", "login", "python3", "cockpit-session"}


def entry(program: str, text: str, at: float = 0, priority: int = 6, **more: object) -> dict[str, object]:
    """A line the way journalctl gives it, `at` seconds after the start."""
    item: dict[str, object] = {"__REALTIME_TIMESTAMP": str(int((START + at) * 1e6)), "MESSAGE": text, "PRIORITY": str(priority), "SYSLOG_IDENTIFIER": program, "_BOOT_ID": "b1", "_UID": "0"}
    item |= {"_TRANSPORT": "kernel"} if program == "kernel" else {"_TRANSPORT": "syslog", "_PID": "1" if program == "systemd" else "812"}
    return item | more


def tell(*entries: dict[str, object], hours: float = 24, now: float = NOW, problems: tuple = (), whole: tuple = ()) -> dict:
    """`whole` names the starts of the server whose last lines were read."""
    book = Book("master")
    lines = sorted((line for item in entries if (line := from_journal(item, "master"))), key=lambda line: line.time)
    book.ended([line for line in lines if line.boot in whole][-300:])
    book.add(lines, now)
    return book.tell(now, hours, problems)


def events(*entries: dict[str, object], **more: object) -> list[dict]:
    return tell(*entries, **more)["events"]


def kernel(*texts: str, at: float = 0, priority: int = 4, step: float = 0.001) -> list[dict[str, object]]:
    return [entry("kernel", text, at + place * step, priority) for place, text in enumerate(texts)]


def written(*lines: str, zone: str = "Asia/Seoul", now: float = NOW, book: Book | None = None) -> Book:
    """The lines of /var/log/messages of a server that gets the lines of others."""
    book = book or Book("master")
    book.add([from_file(*found) for line in lines if (found := file_time(line, ZoneInfo(zone), now))], now)
    return book


A = "192.0.2.7"
AUTH = "logname= uid=0 euid=0 tty=ssh ruser= rhost=192.0.2.7 "
NEW_USER = "new user: name=dave, UID=1003, GID=1003, home=/home/dave, shell=/bin/bash"
SECTOR = "sector 123456 op 0x0:(READ) flags 0x80700 phys_seg 1 prio class 0"
OST = "scratch-OST0001-osc-ffff8c5d5e5d8000"
ZED = "eid=12 class=statechange pool='tank' vdev=sdb1"

# (kind, program, priority, sentence, facts). The sentences are those of the programs of Rocky Linux 8, 9 and 10 and of Ubuntu 22.04 and 24.04.
SENTENCES: list[tuple[str, str, int, str, dict]] = [
    ("login_refused", "sshd", 6, f"Failed password for root from {A} port 51234 ssh2", {"from": A, "users": ["root"], "user_count": 1}),
    ("login_refused", "sshd-session", 6, f"Failed password for invalid user admin from {A} port 51234 ssh2", {"from": A, "users": ["admin"], "user_count": 1}),
    ("login_refused", "sshd", 6, f"Failed keyboard-interactive/pam for invalid user admin from {A} port 51234 ssh2", {"from": A, "users": ["admin"], "user_count": 1}),
    ("login_refused", "sshd", 6, f"Invalid user admin from {A} port 51234", {"from": A, "users": ["admin"], "user_count": 1}),
    ("login_refused", "sshd", 6, f"Invalid user  from {A} port 51234", {"from": A}),
    ("login_refused", "sshd", 6, f"Connection closed by authenticating user root {A} port 51234 [preauth]", {"from": A, "users": ["root"], "user_count": 1}),
    ("login_refused", "sshd-session", 6, f"Connection reset by invalid user admin {A} port 51234 [preauth]", {"from": A, "users": ["admin"], "user_count": 1}),
    ("login_refused", "sshd", 6, f"Disconnected from authenticating user root {A} port 51234 [preauth]", {"from": A, "users": ["root"], "user_count": 1}),
    ("login_refused", "sshd", 3, f"error: maximum authentication attempts exceeded for invalid user admin from {A} port 51234 ssh2 [preauth]", {"from": A, "users": ["admin"], "user_count": 1}),
    ("login_refused", "sshd", 3, f"error: PAM: Authentication failure for root from {A}", {"from": A, "users": ["root"], "user_count": 1}),
    ("login_refused", "sshd", 6, f"User bob from {A} not allowed because not listed in AllowUsers", {"from": A, "users": ["bob"], "user_count": 1}),
    ("login_refused", "sshd", 6, f"ROOT LOGIN REFUSED FROM {A} port 51234", {"from": A}),
    ("login_refused", "sshd", 3, f"error: Received disconnect from {A} port 51234:14: No supported authentication methods available [preauth]", {"from": A}),
    ("login_refused", "sshd", 2, f"fatal: Unable to negotiate with {A} port 51234: no matching host key type found. Their offer: ssh-rsa,ssh-dss [preauth]", {"from": A}),
    ("login_refused", "sshd", 2, "fatal: Access denied for user bob by PAM account configuration [preauth]", {"users": ["bob"], "user_count": 1}),
    ("login_refused", "sshd", 5, f"pam_unix(sshd:auth): authentication failure; {AUTH} user=root", {"from": A, "users": ["root"], "user_count": 1}),
    ("login_refused", "sshd", 5, f"pam_sss(sshd:auth): authentication failure; {AUTH}user=alice", {"from": A, "users": ["alice"], "user_count": 1}),
    ("login_refused", "sshd", 5, f"PAM 2 more authentication failures; {AUTH} user=root", {"from": A, "users": ["root"], "user_count": 1}),
    ("login_refused", "python3", 5, "pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 tty=d-aquila ruser= rhost=10.0.0.5  user=bob", {"from": "10.0.0.5", "users": ["bob"], "user_count": 1}),
    ("login_refused", "cockpit-session", 5, "pam_unix(cockpit:auth): authentication failure; logname= uid=0 euid=0 tty= ruser= rhost=::ffff:192.0.2.7  user=bob", {"from": f"::ffff:{A}", "users": ["bob"], "user_count": 1}),
    ("login", "sshd", 6, "Accepted password for alice from 10.0.0.5 port 51234 ssh2", {"user": "alice", "from": "10.0.0.5", "how": "password"}),
    ("login", "sshd-session", 6, "Accepted publickey for alice from 2001:db8::5 port 51234 ssh2: ED25519 SHA256:abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG", {"user": "alice", "from": "2001:db8::5", "how": "key"}),
    ("login", "sshd", 6, "Accepted keyboard-interactive/pam for alice from 10.0.0.5 port 51234 ssh2", {"user": "alice", "from": "10.0.0.5", "how": "password"}),
    ("login", "sshd", 6, "Accepted gssapi-with-mic for alice from 10.0.0.5 port 51234 ssh2: alice@EXAMPLE.COM", {"user": "alice", "from": "10.0.0.5", "how": "kerberos"}),
    ("login", "sshd", 6, "Accepted hostbased for alice from 10.0.0.5 port 51234 ssh2: RSA SHA256:abc", {"user": "alice", "from": "10.0.0.5", "how": "host"}),
    ("login", "sshd", 6, "Accepted none for alice from 10.0.0.5 port 51234 ssh2", {"user": "alice", "from": "10.0.0.5"}),
    ("admin_command", "sudo", 5, "   alice : TTY=pts/0 ; PWD=/home/alice ; USER=root ; COMMAND=/usr/bin/systemctl restart slurmd", {"user": "alice", "as": "root", "command": "/usr/bin/systemctl restart slurmd"}),
    ("admin_command", "sudo", 5, "    root : PWD=/root ; USER=slurm ; COMMAND=/bin/bash scripts/install.sh", {"user": "root", "as": "slurm", "command": "/bin/bash scripts/install.sh"}),
    ("admin_refused", "sudo", 1, "     bob : user NOT in sudoers ; TTY=pts/1 ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/cat /etc/shadow", {"user": "bob", "why": "not_allowed"}),
    ("admin_refused", "sudo", 1, "     bob : command not allowed ; TTY=pts/1 ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/su", {"user": "bob", "why": "not_allowed"}),
    ("admin_refused", "sudo", 1, "     bob : 1 incorrect password attempt ; TTY=pts/1 ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/su", {"user": "bob", "why": "password"}),
    ("admin_refused", "sudo", 1, "     bob : a password is required ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/true", {"user": "bob", "why": "nobody"}),
    ("admin_refused", "sudo", 1, "     bob : no tty present and no askpass program specified ; TTY=unknown ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/true", {"user": "bob", "why": "nobody"}),
    ("admin_refused", "sudo", 1, "     bob : a terminal is required to read the password ; TTY=unknown ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/true", {"user": "bob", "why": "nobody"}),
    ("admin_refused", "sudo", 1, "     bob : sorry, you must have a tty to run sudo ; TTY=unknown ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/true", {"user": "bob", "why": "nobody"}),
    ("admin_refused", "su", 5, "FAILED SU (to root) bob on pts/1", {"user": "bob", "why": "password"}),
    ("account_changed", "useradd", 6, NEW_USER, {"user": "dave", "what": "made"}),
    ("account_changed", "useradd", 6, f"{NEW_USER}, from=/dev/pts/0", {"user": "dave", "what": "made"}),
    ("account_changed", "userdel", 6, "delete user 'dave'", {"user": "dave", "what": "removed"}),
    ("account_changed", "passwd", 5, "pam_unix(passwd:chauthtok): password changed for dave", {"user": "dave", "what": "password"}),
    ("account_changed", "passwd", 6, "password for 'dave' changed by 'root'", {"user": "dave", "what": "password"}),
    ("account_changed", "chpasswd", 5, "pam_unix(chpasswd:chauthtok): password changed for dave", {"user": "dave", "what": "password"}),
    ("account_changed", "usermod", 6, "change user 'dave' password", {"user": "dave", "what": "password"}),
    ("account_changed", "sshd", 5, "pam_unix(sshd:chauthtok): password changed for dave", {"user": "dave", "what": "password"}),

    ("started", "kernel", 5, "Linux version 4.18.0-553.el8_10.x86_64 (mockbuild@builder) (gcc version 8.5.0 20210514 (Red Hat 8.5.0-22) (GCC)) #1 SMP", {}),
    ("started", "kernel", 5, "Linux version 6.12.0-55.el10_0.x86_64 (mockbuild@builder) (gcc (GCC) 14.2.1 20250110) #1 SMP PREEMPT_DYNAMIC", {}),
    ("out_of_memory", "kernel", 3, "Out of memory: Killed process 4242 (python) total-vm:8388608kB, anon-rss:4194304kB, file-rss:0kB, shmem-rss:0kB, UID:1000 pgtables:8400kB oom_score_adj:0", {"program": "python"}),
    ("out_of_memory", "kernel", 3, "Out of memory: Kill process 4242 (python) score 912 or sacrifice child", {"program": "python"}),
    ("out_of_memory", "kernel", 3, "Memory cgroup out of memory: Killed process 4242 ((sd-pam)) total-vm:8388608kB, anon-rss:4194304kB", {"program": "(sd-pam)"}),
    ("out_of_memory", "systemd", 5, "munge.service: A process of this unit has been killed by the OOM killer.", {"program": "munge"}),
    ("out_of_memory", "slurmstepd", 6, "slurmstepd: error: Detected 1 oom_kill event in StepId=4711.0. Some of the step tasks have been OOM Killed.", {"job": "4711"}),
    ("out_of_memory", "slurmstepd", 3, "error: Detected 1 oom-kill event(s) in step 4711.0 cgroup. Some of your processes may have been killed by the cgroup out-of-memory handler.", {"job": "4711"}),
    ("out_of_memory", "kernel", 3, "Out of memory (oom_kill_allocating_task): Killed process 4242 (python) total-vm:123kB, anon-rss:1kB, file-rss:0kB, shmem-rss:0kB, UID:1000 pgtables:12kB oom_score_adj:0", {"program": "python"}),
    ("program_crashed", "kernel", 6, "python[4242]: segfault at 0 ip 00007f3c2a1b4c5d sp 00007ffd1e2f3a40 error 4 in libc-2.28.so[7f3c2a000000+1bc000]", {"program": "python"}),
    ("program_crashed", "kernel", 6, "python3.12[4242]: segfault at 10 ip 00007f3c2a1b4c5d sp 00007ffd1e2f3a40 error 4 in libpython3.12.so.1.0[7f3c2a000000+1bc000] likely on CPU 3 (core 3, socket 0)", {"program": "python3.12"}),
    ("program_crashed", "kernel", 6, "traps: node[4242] trap invalid opcode ip:55d0c1a2b3c4 sp:7ffd1e2f3a40 error:0 in node[55d0c1000000+1000]", {"program": "node"}),
    ("program_crashed", "kernel", 6, "traps: python[4242] general protection fault ip:7f3c2a1b4c5d sp:7ffd1e2f3a40 error:0 in libc.so.6[7f3c2a000000+175000]", {"program": "python"}),
    ("program_crashed", "systemd-coredump", 2, "Process 4242 (python) of user 1000 dumped core.\n\nStack trace of thread 4242:\n#0  0x00007f3c2a1b4c5d raise (libc.so.6)", {"program": "python"}),
    ("program_crashed", "systemd-coredump", 2, "[\U0001f855] Process 4242 (python) of user 1000 dumped core.", {"program": "python"}),
    ("program_crashed", "abrt-hook-ccpp", 3, "Process 4242 (python3.6) of user 1000 killed by SIGSEGV - dumping core", {"program": "python3.6"}),
    ("program_crashed", "abrt-notification", 5, "Process 4242 (python3.6) crashed in __libc_start_main()", {"program": "python3.6"}),
    ("task_hung", "kernel", 3, "INFO: task kworker/u16:2:4242 blocked for more than 120 seconds.", {"program": "kworker/u16:2"}),
    ("task_hung", "kernel", 0, "watchdog: BUG: soft lockup - CPU#3 stuck for 22s! [python:4242]", {"program": "python"}),
    ("task_hung", "kernel", 0, "NMI watchdog: BUG: soft lockup - CPU#3 stuck for 22s! [python:4242]", {"program": "python"}),
    ("task_hung", "kernel", 3, "rcu: INFO: rcu_sched self-detected stall on CPU", {}),
    ("task_hung", "kernel", 3, "rcu: INFO: rcu_preempt detected stalls on CPUs/tasks:", {}),
    ("kernel_trouble", "kernel", 1, "BUG: unable to handle kernel NULL pointer dereference at 0000000000000008", {"what": "BUG: unable to handle kernel NULL pointer dereference at 0000000000000008"}),
    ("kernel_trouble", "kernel", 1, "BUG: unable to handle page fault for address: 0000000000001a28", {"what": "BUG: unable to handle page fault for address: 0000000000001a28"}),
    ("kernel_trouble", "kernel", 4, "Oops: 0000 [#1] SMP NOPTI", {"what": "Oops: 0000 [#1] SMP NOPTI"}),
    ("kernel_trouble", "kernel", 2, "kernel BUG at fs/xfs/xfs_inode.c:123!", {"what": "kernel BUG at fs/xfs/xfs_inode.c:123!"}),
    ("kernel_trouble", "kernel", 0, "Kernel panic - not syncing: Fatal exception", {"what": "Kernel panic - not syncing: Fatal exception"}),
    ("kernel_trouble", "kernel", 4, "general protection fault, probably for non-canonical address 0xdead000000000100: 0000 [#1] SMP NOPTI",
     {"what": "general protection fault, probably for non-canonical address 0xdead000000000100: 0000 [#1] SMP NOPTI"}),
    ("kernel_trouble", "kernel", 0, "LustreError: 4242:0:(osd_handler.c:1234:osd_trans_start()) LBUG", {"what": "LustreError: 4242:0:(osd_handler.c:1234:osd_trans_start()) LBUG"}),
    ("kernel_trouble", "kernel", 0, "VERIFY3(0 == dmu_bonus_hold(os, object, tag, &db)) failed (0 == 5)", {"what": "VERIFY3(0 == dmu_bonus_hold(os, object, tag, &db)) failed (0 == 5)"}),
    ("kernel_trouble", "kernel", 0, "PANIC at dmu.c:1234:dmu_write()", {"what": "PANIC at dmu.c:1234:dmu_write()"}),
    ("clock_wrong", "chronyd", 4, "System clock wrong by 187.427582 seconds", {"seconds": 187.4}),
    ("clock_wrong", "chronyd", 4, "System clock wrong by -1.827582 seconds, adjustment started", {"seconds": -1.8}),
    ("clock_wrong", "chronyd", 4, "System clock was stepped by 1.627582 seconds", {"seconds": 1.6}),
    ("clock_wrong", "chronyd", 4, "Can't synchronise: no majority", {}),
    ("clock_wrong", "chronyd", 4, "Forward time jump detected!", {}),
    ("disk_full", "rsyslogd", 3, "file '/var/log/messages' write error: No space left on device [v8.2102.0-117.el9 try https://www.rsyslog.com/e/2027 ]", {"place": "/var/log"}),
    ("disk_full", "slurmd", 6, "slurmd: error: write error: No space left on device", {"program": "slurmd"}),
    ("disk_full", "dockerd", 6, 'time="2026-12-24T09:00:00+09:00" level=error msg="write /var/lib/docker/tmp/a1: no space left on device"', {"place": "/var/lib/docker/tmp"}),
    ("disk_full", "cp", 3, "error writing '/scratch': No space left on device", {"place": "/"}),
    ("disk_full", "kernel", 3, f"LustreError: 11-0: {OST}: operation ost_write to node 10.0.0.21@tcp failed: rc = -28", {"place": "scratch-OST0001"}),

    ("service_failed", "systemd", 4, "slurmd.service: Failed with result 'exit-code'.", {"service": "slurmd", "why": "exit"}),
    ("service_failed", "systemd", 4, "slurmd.service: Failed with result 'timeout'.", {"service": "slurmd", "why": "time"}),
    ("service_failed", "systemd", 4, "slurmd.service: Failed with result 'oom-kill'.", {"service": "slurmd", "why": "memory"}),
    ("service_failed", "systemd", 4, "slurmd.service: Failed with result 'signal'.", {"service": "slurmd", "why": "signal"}),
    ("service_failed", "systemd", 4, "slurmd.service: Failed with result 'core-dump'.", {"service": "slurmd", "why": "crash"}),
    ("service_failed", "systemd", 4, "slurmd.service: Failed with result 'protocol'.", {"service": "slurmd"}),
    ("service_failed", "systemd", 4, "home.mount: Failed with result 'timeout'.", {"service": "home.mount", "why": "time"}),
    ("service_failed", "systemd", 4, "Dependency failed for home.mount - /home.", {"service": "home.mount", "name": "/home"}),
    ("service_failed", "systemd", 3, "Failed to start slurmd.service - Slurm node daemon.", {"service": "slurmd", "name": "Slurm node daemon"}),

    ("disk_error", "kernel", 3, f"blk_update_request: I/O error, dev sdb, {SECTOR}", {"disk": "sdb", "what": "read"}),
    ("disk_error", "kernel", 3, f"I/O error, dev sdb, {SECTOR.replace('0x0:(READ)', '0x1:(WRITE)')}", {"disk": "sdb", "what": "write"}),
    ("disk_error", "kernel", 2, f"critical medium error, dev nvme0n1, {SECTOR}", {"disk": "nvme0n1", "what": "read"}),
    ("disk_error", "kernel", 3, "print_req_error: I/O error, dev sdb, sector 123456", {"disk": "sdb"}),
    ("disk_error", "kernel", 3, f"device offline error, dev sdb, {SECTOR}", {"disk": "sdb", "what": "read"}),
    ("disk_error", "kernel", 3, "sd 0:0:1:0: rejecting I/O to offline device", {}),
    ("disk_error", "kernel", 6, "sd 0:0:1:0: Device offlined - not ready after error recovery", {}),
    ("disk_error", "kernel", 3, "nvme1n1: I/O Cmd(0x2) @ LBA 1234, 8 blocks, I/O Error (sct 0x3 / sc 0x71)", {"disk": "nvme1n1"}),
    ("disk_error", "kernel", 3, "ata3: COMRESET failed (errno=-16)", {"disk": "ata3"}),
    ("disk_error", "kernel", 4, "ata3.00: disable device", {"disk": "ata3.00"}),
    ("disk_error", "kernel", 4, "md: super_written gets error=-5", {"what": "write"}),
    ("disk_error", "systemd", 3, "Timed out waiting for device dev-sdb1.device - /dev/sdb1.", {"disk": "/dev/sdb1", "what": "missing"}),
    ("disk_error", "systemd", 3, "Timed out waiting for device /dev/disk/by-uuid/1a2b-3c4d.", {"disk": "/dev/disk/by-uuid/1a2b-3c4d", "what": "missing"}),
    ("disk_error", "kernel", 3, "Buffer I/O error on dev sdb1, logical block 15432, lost async page write", {"disk": "sdb1", "what": "write"}),
    ("disk_error", "kernel", 6, "sd 0:0:1:0: [sdb] tag#12 Sense Key : Medium Error [current] ", {"disk": "sdb"}),
    ("disk_error", "kernel", 4, "nvme nvme0: I/O 123 QID 4 timeout, aborting", {"disk": "nvme0", "what": "timeout"}),
    ("disk_error", "kernel", 4, "nvme nvme0: I/O tag 123 (a07b) opcode 0x2 (Read) QID 4 timeout, aborting req_op:READ(0) size:4096", {"disk": "nvme0", "what": "timeout"}),
    ("disk_error", "kernel", 4, "nvme nvme0: controller is down; will reset: CSTS=0xffffffff, PCI_STATUS=0xffff", {"disk": "nvme0", "what": "timeout"}),
    ("disk_error", "kernel", 3, "nvme0n1: Read(0x2) @ LBA 123456, 8 blocks, Unrecovered Read Error (sct 0x2 / sc 0x81) DNR", {"disk": "nvme0n1", "what": "read"}),
    ("disk_error", "kernel", 3, "ata1.00: failed command: READ FPDMA QUEUED", {"disk": "ata1.00", "what": "read"}),
    ("disk_error", "kernel", 1, "md/raid1:md0: Disk failure on sda1, disabling device.", {"disk": "sda1"}),
    ("disk_error", "kernel", 4, "md: kicking non-fresh sdb1 from array!", {"disk": "sdb1"}),
    ("disk_error", "kernel", 6, "md/raid1:md0: active with 1 out of 2 mirrors", {"disk": "md0"}),
    ("disk_error", "kernel", 6, "md/raid:md0: raid level 6 active with 9 out of 10 devices, algorithm 2", {"disk": "md0"}),
    ("disk_error", "kernel", 6, "megaraid_sas 0000:18:00.0: 3041 (492343233s/0x0001/CRIT) - VD 00/0 is now DEGRADED", {"disk": "VD 00/0"}),
    ("disk_error", "smartd", 2, "Device: /dev/sda [SAT], 8 Currently unreadable (pending) sectors", {"disk": "sda", "what": "smart"}),
    ("disk_error", "smartd", 2, "Device: /dev/bus/0 [megaraid_disk_03] [SAT], FAILED SMART self-check. BACK UP DATA NOW!", {"disk": "megaraid_disk_03", "what": "smart"}),
    ("disk_error", "smartd", 2, "Device: /dev/sda [megaraid_disk_06] [SAT], FAILED SMART self-check. BACK UP DATA NOW!", {"disk": "megaraid_disk_06", "what": "smart"}),
    ("disk_error", "smartd", 2, "Device: /dev/nvme0, Critical Warning (0x04): Reliability", {"disk": "nvme0", "what": "smart"}),
    ("disk_error", "mdadm", 2, "Fail event detected on md device /dev/md0, component device /dev/sda1", {"disk": "sda1"}),
    ("disk_error", "mdadm", 2, "DegradedArray event detected on md device /dev/md/boot", {"disk": "md/boot"}),
    ("disk_error", "zed", 5, f"{ZED} vdev_state=FAULTED", {"disk": "sdb1"}),
    ("disk_error", "zed", 5, "eid=8 class=statechange pool_guid=0x1A2B3C vdev_path=/dev/disk/by-id/wwn-0x5000 vdev_state=UNAVAIL", {"disk": "wwn-0x5000"}),
    ("disk_error", "zed", 5, "eid=13 class=checksum pool='tank' vdev=sdb1 size=4096 offset=123456 priority=4 err=52", {"disk": "sdb1", "what": "read"}),
    ("disk_error", "zed", 5, "eid=14 class=probe_failure pool='tank' vdev=sdb1", {"disk": "sdb1"}),
    ("memory_error", "kernel", 4, "EDAC MC0: 1 CE memory read error on CPU_SrcID#0_MC#1_Chan#0_DIMM#0 (channel:0 slot:0 page:0x12345 offset:0x0 grain:32 syndrome:0x0)", {"place": "CPU_SrcID#0_MC#1_Chan#0_DIMM#0", "corrected": True}),
    ("memory_error", "kernel", 0, "EDAC MC1: 1 UE on mc#1csrow#3channel#0 (csrow:3 channel:0 page:0x12345 offset:0x0 grain:64)", {"place": "mc#1csrow#3channel#0", "corrected": False}),
    ("memory_error", "kernel", 4, "EDAC MC0: 1 CE memory scrubbing error on unknown memory (page:0x0 offset:0x0 grain:32 syndrome:0x0)", {"corrected": True}),
    ("memory_error", "kernel", 0, "mce: [Hardware Error]: CPU 3: Machine Check: 0 Bank 5: be00000000800400", {"place": "Bank 5", "corrected": False}),
    ("memory_error", "kernel", 0, "mce: [Hardware Error]: CPU 3: Machine Check: 0 Bank 8: 8c00004000010090", {"place": "Bank 8", "corrected": True}),
    ("memory_error", "kernel", 0, "mce: [Hardware Error]: CPU 3: Machine Check Exception: 5 Bank 4: b200000000070f0f", {"place": "Bank 4", "corrected": False}),
    ("memory_error", "kernel", 3, "mce: Uncorrected hardware memory error in user-access at 3d4f8c1000", {"corrected": False}),
    ("memory_error", "kernel", 3, "Memory failure: 0x3d4f8c1: Sending SIGBUS to python3:4242 due to hardware memory corruption", {"corrected": False}),
    ("device_error", "kernel", 4, "pcieport 0000:00:1c.0: AER: Corrected error received: 0000:3b:00.0", {"place": "0000:3b:00.0", "corrected": True}),
    ("device_error", "kernel", 4, "pcieport 0000:00:1c.0: AER: Multiple Uncorrected (Non-Fatal) error message received from 0000:3b:00.0", {"place": "0000:3b:00.0", "corrected": False}),
    ("device_error", "kernel", 3, "nvme 0000:3b:00.0: AER: PCIe Bus Error: severity=Uncorrected (Fatal), type=Transaction Layer, (Requester ID)", {"place": "0000:3b:00.0", "corrected": False}),
    ("device_error", "kernel", 4, "nvme 0000:3b:00.0: PCIe Bus Error: severity=Corrected, type=Physical Layer, (Receiver ID)", {"place": "0000:3b:00.0", "corrected": True}),
    ("device_error", "kernel", 4, "pcieport 0000:80:01.0: DPC: containment event, status:0x1f01 source:0x0000", {"place": "0000:80:01.0", "corrected": False}),
    ("device_error", "kernel", 3, "mpt3sas_cm0: SAS host is non-operational !!!!", {"place": "mpt3sas_cm0", "corrected": False}),
    ("device_error", "kernel", 4, "megaraid_sas 0000:18:00.0: Found FW in FAULT state, will reset adapter scsi0.", {"place": "0000:18:00.0", "corrected": False}),
    ("gpu_error", "kernel", 4, "NVRM: Xid (PCI:0000:3b:00): 79, pid='<unknown>', name=<unknown>, GPU has fallen off the bus.", {"xid": 79, "place": "PCI:0000:3b:00"}),
    ("gpu_error", "kernel", 3, "NVRM: GPU 0000:3b:00.0: GPU has fallen off the bus.", {"xid": 79, "place": "PCI:0000:3b:00"}),
    ("gpu_error", "kernel", 3, "NVRM: The NVIDIA GPU 0000:3b:00.0 (PCI ID: 10de:2330)\nNVRM: installed in this system has fallen off the bus and is not responding to commands.", {"xid": 79, "place": "PCI:0000:3b:00"}),
    ("gpu_error", "kernel", 3, "NVRM: The NVIDIA GPU 0000:3b:00.0\nNVRM: (PCI ID: 10de:2330) installed in this system has\nNVRM: fallen off the bus and is not responding to commands.", {"xid": 79, "place": "PCI:0000:3b:00"}),
    ("gpu_error", "kernel", 3, "NVRM: installed in this system has fallen off the bus and is not responding to commands.", {"xid": 79}),
    ("gpu_error", "kernel", 4, "NVRM: GPU 0000:3b:00.0: RmInitAdapter failed! (0x62:0xffff:2412)", {"place": "PCI:0000:3b:00"}),
    ("gpu_error", "kernel", 4, "NVRM: rm_init_adapter failed, device minor number 0", {}),
    ("gpu_error", "kernel", 4, "NVRM: Xid (PCI:0000:3b:00): 154, GPU recovery action changed from 0x0 (None) to 0x1 (GPU Reset Required)", {"xid": 154, "place": "PCI:0000:3b:00"}),
    ("gpu_error", "kernel", 3, "nvidia-nvswitch3: SXid (PCI:0000:c4:00.0): 20034, Fatal, Link 33 LTSSM Fault Up", {"place": "PCI:0000:c4:00.0", "sxid": 20034, "what": "switch"}),
    ("gpu_error", "kernel", 3, "amdgpu 0000:83:00.0: amdgpu: device lost from bus!", {"place": "0000:83:00.0"}),
    ("gpu_error", "kernel", 3, "amdgpu 0000:83:00.0: amdgpu: GPU reset(4) failed", {"place": "0000:83:00.0"}),
    ("gpu_error", "kernel", 6, "amdgpu 0000:83:00.0: amdgpu: 1 uncorrectable hardware errors detected in umc block", {"place": "0000:83:00.0", "what": "memory"}),
    ("gpu_error", "kernel", 6, "amdgpu 0000:83:00.0: amdgpu: socket: 0, die: 0, 12 new uncorrectable hardware errors detected in umc block", {"place": "0000:83:00.0", "what": "memory"}),
    ("gpu_error", "kernel", 3, "[drm:amdgpu_job_timedout [amdgpu]] *ERROR* ring gfx_0.0.0 timeout, signaled seq=2331, emitted seq=2333", {"what": "hang"}),
    ("too_hot", "kernel", 2, "mce: CPU7: Package temperature above threshold, cpu clock throttled (total events = 123)", {"what": "CPU7"}),
    ("too_hot", "kernel", 4, "CPU7: Core temperature is above threshold, cpu clock is throttled (total events = 1)", {"what": "CPU7"}),
    ("too_hot", "smartd", 2, "Device: /dev/sda [SAT], Temperature 56 Celsius reached critical limit of 55 Celsius (Min/Max 20/56!)", {"disk": "sda"}),
    ("too_hot", "kernel", 0, "thermal thermal_zone0: acpitz: critical temperature reached, shutting down", {"off": True}),
    ("too_hot", "kernel", 0, "thermal thermal_zone0: critical temperature reached", {"off": True}),
    ("too_hot", "kernel", 0, "reboot: HARDWARE PROTECTION shutdown (Temperature too high)", {"off": True}),
    ("file_system_error", "kernel", 2, "EXT4-fs error (device sda1): ext4_lookup:1851: inode #2: comm ls: deleted inode referenced: 12", {"device": "sda1"}),
    ("file_system_error", "kernel", 2, "EXT4-fs (dm-0): Remounting filesystem read-only", {"device": "dm-0"}),
    ("file_system_error", "kernel", 3, "Aborting journal on device sda1-8.", {"device": "sda1"}),
    ("file_system_error", "kernel", 3, "BTRFS error (device sda2): bdev /dev/sda2 errs: wr 0, rd 1, flush 0, corrupt 0, gen 0", {"device": "sda2"}),
    ("file_system_error", "kernel", 2, "BTRFS error (device sda1: state EA): forced readonly", {"device": "sda1"}),
    ("file_system_error", "kernel", 2, "BTRFS: error (device sda1: state A) in cleanup_transaction:1983: errno=-5 IO failure", {"device": "sda1"}),
    ("file_system_error", "kernel", 2, "BTRFS: error (device dm-0) in btrfs_commit_transaction:2460: errno=-5 IO failure (Error while writing out transaction)", {"device": "dm-0"}),
    ("file_system_error", "kernel", 1, "XFS (sda1): Metadata I/O Error (0x1) detected at xfs_trans_read_buf_map+0x1b0/0x2f0 [xfs] (fs/xfs/xfs_trans_buf.c:296).  Shutting down filesystem.", {"device": "sda1"}),
    ("file_system_error", "kernel", 1, "XFS (sda1): Metadata corruption detected at xfs_agi_read_verify+0x5e/0x110 [xfs], xfs_agi block 0x2", {"device": "sda1"}),
    ("file_system_error", "kernel", 1, "XFS (sda1): Internal error xfs_trans_cancel at line 954 of file fs/xfs/xfs_trans.c", {"device": "sda1"}),
    ("file_system_error", "kernel", 1, "XFS (sda1): Filesystem has been shut down due to log error (0x2).", {"device": "sda1"}),
    ("file_system_error", "kernel", 1, "XFS (sda1): log I/O error -5", {"device": "sda1"}),
    ("file_system_error", "kernel", 3, "sda1: writeback error on inode 4242, offset 0, sector 123456", {"device": "sda1"}),
    ("file_system_error", "kernel", 5, "EXT4-fs (sda1): error count since last fsck: 12", {"device": "sda1"}),
    ("file_system_error", "kernel", 4, "EXT4-fs warning (device sda1): ext4_end_bio:343: I/O error 10 writing to inode 12 starting block 4242)", {"device": "sda1"}),
    ("file_system_error", "kernel", 4, "LDISKFS-fs (sdc): mounting fs with errors, running e2fsck is recommended", {"device": "sdc"}),
    ("file_system_error", "kernel", 3, "JBD2: I/O error when updating journal superblock for sda1-8.", {"device": "sda1"}),
    ("file_system_error", "kernel", 4, "WARNING: Pool 'tank' has encountered an uncorrectable I/O failure and has been suspended.", {"device": "tank"}),
    ("file_system_error", "zed", 5, "eid=32 class=io_failure pool='tank' pool_state=1", {"device": "tank"}),
    ("file_system_error", "zed", 5, "eid=33 class=data pool='tank' priority=0 err=52 flags=0x808081 bookmark=54:0:0:1", {"device": "tank"}),
    ("storage_silent", "kernel", 5, "nfs: server nas01 not responding, still trying", {"server": "nas01"}),
    ("storage_silent", "kernel", 5, "nfs: server 10.0.0.9 not responding, timed out", {"server": "10.0.0.9"}),
    ("storage_silent", "kernel", 4, f"Lustre: {OST}: Connection to scratch-OST0001 (at 10.0.0.21@tcp) was lost; in progress operations using this service will wait for recovery to complete", {"server": "scratch-OST0001"}),
    ("storage_silent", "kernel", 3, "LustreError: 166-1: MGC10.0.0.20@tcp: Connection to MGS (at 10.0.0.20@tcp) was lost; in progress operations using this service will fail", {"server": "MGC10.0.0.20@tcp"}),
    ("storage_silent", "kernel", 3, f"LustreError: 11-0: {OST}: operation ost_connect to node 10.0.0.21@tcp failed: rc = -114", {"server": "scratch-OST0001"}),
    ("storage_silent", "kernel", 3, f"LustreError: 11-0: {OST}: operation ost_write to node 10.0.0.21@tcp failed: rc = -107", {"server": "scratch-OST0001"}),
    ("storage_silent", "kernel", 3, "CIFS: VFS: \\\\nas01 has not responded in 180 seconds. Reconnecting...", {"server": "nas01"}),
    ("storage_evicted", "kernel", 3, "LustreError: 167-0: scratch-MDT0000-mdc-ffff8c5d5e5d8000: This client was evicted by scratch-MDT0000; in progress operations using this service will fail.", {"target": "scratch-MDT0000"}),
    ("cable_out", "kernel", 6, "mlx5_core 0000:5e:00.0 ens1f0np0: Link down", {"card": "ens1f0np0", "times": 1}),
    ("cable_out", "kernel", 6, "igb 0000:01:00.0 eno1: igb: eno1 NIC Link is Down", {"card": "eno1", "times": 1}),
    ("cable_out", "kernel", 6, "tg3 0000:02:00.0 eno1: Link is down", {"card": "eno1", "times": 1}),
    ("cable_out", "kernel", 3, "bnxt_en 0000:19:00.0 eno1np0: NIC Link is Down", {"card": "eno1np0", "times": 1}),
    ("cable_out", "kernel", 3, "e1000e: eno1 NIC Link is Down", {"card": "eno1", "times": 1}),
    ("cable_out", "kernel", 6, "mlx4_en: ens1: Link Down", {"card": "ens1", "times": 1}),
    ("cable_out", "kernel", 6, "bond0: (slave eno1): link status definitely down, disabling slave", {"card": "eno1", "times": 1}),
    ("cable_out", "kernel", 6, "bond0: link status definitely down for interface eno1, disabling it", {"card": "eno1", "times": 1}),
    ("cable_out", "kernel", 6, "mlx5_core 0000:5e:00.0: Port module event: module 0, Cable unplugged", {"card": "0000:5e:00.0", "times": 1}),
    ("node_silent", "slurmctld", 6, "slurmctld: error: Nodes node[02-05] not responding", {"nodes": ["node02", "node03", "node04", "node05"], "node_count": 4}),
    ("node_silent", "slurmctld", 3, "error: Nodes oss01 not responding, setting DOWN", {"nodes": ["oss01"], "node_count": 1}),
    ("other_error", "sssd_be", 3, "Could not start TLS encryption.", {"program": "sssd_be", "text": "Could not start TLS encryption."}),
    ("other_error", "kernel", 4, "device-mapper: thin: 253:4: switching pool to out-of-data-space (queue IO) mode", {"program": "kernel", "text": "device-mapper: thin: 253:4: switching pool to out-of-data-space (queue IO) mode"}),
    ("table_full", "kernel", 4, "nf_conntrack: nf_conntrack: table full, dropping packet", {"what": "connections"}),
    ("table_full", "kernel", 6, "neighbour: arp_cache: neighbor table overflow!", {"what": "neighbours"}),
    ("path_lost", "kernel", 4, "device-mapper: multipath: 253:3: Failing path 8:16.", {}),
    ("path_lost", "multipathd", 5, "mpatha: remaining active paths: 0", {}),
    ("card_trouble", "kernel", 6, "NETDEV WATCHDOG: eno1 (tg3): transmit queue 0 timed out", {"card": "eno1"}),
    ("card_trouble", "kernel", 2, "eno1: NETDEV WATCHDOG: CPU: 3: transmit queue 0 timed out 5120 ms", {"card": "eno1"}),
    ("card_trouble", "kernel", 3, "e1000e 0000:00:1f.6 eno1: Detected Hardware Unit Hang:\n  TDH                  <0>", {"card": "eno1"}),
    ("card_trouble", "kernel", 4, "igb 0000:01:00.0 eno1: PCIe link lost", {"card": "eno1"}),
    ("card_trouble", "kernel", 3, "mlx5_core 0000:5e:00.0: poll_health:739:(pid 0): device's health compromised - reached miss count", {"card": "0000:5e:00.0"}),
    ("card_trouble", "kernel", 3, "mlx5_core 0000:5e:00.0: Port module event[error]: module 0, Cable error, High Temperature", {"card": "0000:5e:00.0", "what": "cable"}),
    ("accounts_silent", "sssd_be", 6, "Backend is offline", {}),
    ("accounts_silent", "nslcd", 3, '[7b23c6] <passwd="alice"> no available LDAP server found: Can\'t contact LDAP server', {}),
    ("client_dropped", "kernel", 3, "LustreError: 4242:0:(ldlm_lockd.c:257:expired_lock_main()) ### lock callback timer expired after 102s: evicting client at 10.0.0.12@o2ib  ns: mdt-scratch-MDT0000_UUID",
     {"clients": ["10.0.0.12@o2ib"], "client_count": 1}),
    ("client_dropped", "kernel", 4, "Lustre: scratch-OST0001: haven't heard from client 5f1c0a7e-1b2c-4d3e-9f00-a1b2c3d4e5f6 (at 10.0.0.12@o2ib) in 227 seconds. I think it's dead, and I am evicting it. exp 00000000a1b2c3d4",
     {"clients": ["10.0.0.12@o2ib"], "client_count": 1}),
    ("driver_mismatch", "kernel", 3, "NVRM: API mismatch: the client has the version 550.90.07, but\nNVRM: this kernel module has the version 535.183.01.  Please", {}),
    ("node_out", "slurmctld", 3, "error: Node node03 has low real_memory size (191000 < 192000)", {"nodes": ["node03"], "node_count": 1, "what": "memory"}),
    ("node_out", "slurmctld", 6, "slurmctld: error: Setting node node03 state to INVAL with reason:Low RealMemory (reported:120000 < 100.00% of configured:128000)", {"nodes": ["node03"], "node_count": 1, "what": "memory"}),
    ("node_out", "slurmctld", 3, "error: Setting node gpu02 state to INVAL with reason:gres/gpu count reported lower than configured (3 < 4)", {"nodes": ["gpu02"], "node_count": 1, "what": "gpu"}),
    ("node_out", "slurmctld", 3, "error: Setting node node03 state to INVAL with reason:Low CPUs", {"nodes": ["node03"], "node_count": 1, "what": "cpu"}),
    ("node_out", "slurmctld", 6, "update_node: node node03 reason set to: Kill task failed", {"nodes": ["node03"], "node_count": 1, "what": "stuck"}),
    ("node_out", "slurmctld", 6, "update_node: node node03 reason set to: Prolog error", {"nodes": ["node03"], "node_count": 1, "what": "prolog"}),
    ("node_out", "slurmd", 3, "error: [job 4711] prolog failed status=1:0", {"nodes": ["master"], "node_count": 1, "job": "4711", "what": "prolog"}),
    ("node_out", "slurmd", 6, "slurmd: error: [job 4711] epilog failed status=1:0", {"nodes": ["master"], "node_count": 1, "job": "4711", "what": "epilog"}),
    ("node_out", "slurmstepd", 3, "error: *** JOB 4711 STEPD TERMINATED ON node03 AT 2026-12-24T10:00:00 DUE TO JOB NOT ENDING WITH SIGNALS ***", {"nodes": ["node03"], "node_count": 1, "job": "4711", "what": "stuck"}),
    ("conf_differs", "slurmctld", 3, "error: Node gpu01 appears to have a different slurm.conf than the slurmctld.  This could cause issues with communication and functionality.", {"nodes": ["gpu01"], "node_count": 1}),
    ("slurm_apart", "slurmctld", 3, "error: slurm_persist_conn_open_without_init: failed to open persistent connection to host:localhost:6819: Connection refused", {"what": "accounts"}),
    ("slurm_apart", "slurmctld", 3, "error: slurmdbd: Sending PersistInit msg: Connection refused", {"what": "accounts"}),
    ("slurm_apart", "slurmctld", 6, "slurmctld: error: agent queue filling (5000), MaxDBDMsgs=10000, RESTART SLURMDBD NOW", {"what": "accounts"}),
    ("slurm_apart", "slurmdbd", 6, "slurmdbd: error: mysql_real_connect failed: 2002 Can't connect to local MySQL server through socket '/var/run/mysqld/mysqld.sock' (2)", {"what": "database"}),
    ("slurm_apart", "slurmd", 3, "error: Unable to register: Unable to contact slurm controller (connect failure)", {"what": "controller"}),
    ("trust_lost", "slurmctld", 3, "error: Munge decode failed: Expired credential", {"what": "clock"}),
    ("trust_lost", "slurmd", 3, "error: Munge decode failed: Invalid credential", {"what": "key"}),
    ("trust_lost", "slurmd", 6, "slurmd: error: Munge encode failed: Failed to access \"/run/munge/munge.socket.2\": No such file or directory (Did you start munged?)", {"what": "off"}),
    ("other_warning", "kernel", 4, "FAT-fs (vda2): Volume was not properly unmounted. Some data may be corrupt. Please run fsck.",
     {"program": "kernel", "text": "FAT-fs (vda2): Volume was not properly unmounted. Some data may be corrupt. Please run fsck."}),
]

# Sentences that look like one of those above and mean something else: (program, priority, sentence, what they are).
LOOK_ALIKES: list[tuple[str, int, str, str | None]] = [
    ("backup.sh", 3, f"Failed password for root from {A} port 51234 ssh2", "other_error"),
    ("python3", 6, "0 errors, 0 warnings", None),
    ("nginx", 4, "error.log was rotated, 0 errors", "other_warning"),
    ("sshd", 6, f"Failed none for invalid user admin from {A} port 51234 ssh2", None),
    ("sshd", 6, "Failed publickey for alice from 10.0.0.5 port 51234 ssh2: RSA SHA256:abc", None),
    ("sshd", 6, f"Connection closed by {A} port 51234 [preauth]", None),
    ("sshd", 6, "Received disconnect from 10.0.0.5 port 51234:11: disconnected by user", None),
    ("sshd", 6, "Disconnected from user alice 10.0.0.5 port 51234", None),
    ("sshd", 6, "pam_unix(sshd:session): session opened for user alice(uid=1000) by alice(uid=0)", None),
    ("sudo", 6, "pam_unix(sudo:session): session opened for user root(uid=0) by alice(uid=1000)", None),
    ("sudo", 5, "pam_unix(sudo:auth): authentication failure; logname=bob uid=1000 euid=0 tty=/dev/pts/1 ruser=bob rhost=  user=bob", None),
    ("sudo", 1, "     bob : unable to resolve host master: Name or service not known ; TTY=pts/1 ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/true", "other_error"),
    ("su", 5, "(to alice) root on none", None),
    ("useradd", 6, "new group: name=dave, GID=1003", None),
    ("useradd", 3, "failed adding user 'dave', exit code: 9", "other_error"),
    ("usermod", 6, "add 'alice' to group 'labdata'", None),
    ("chronyd", 6, "Selected source 192.0.2.1 (2.rocky.pool.ntp.org)", None),
    ("systemd", 6, "Started Session 12 of User alice.", None),
    ("systemd", 6, "Started slurmd.service - Slurm node daemon.", None),
    ("systemd", 6, "slurmd.service: Deactivated successfully.", None),
    ("systemd", 5, "slurmd.service: Main process exited, code=exited, status=1/FAILURE", None),
    ("systemd", 4, "slurmd.service: Found left-over process 4242 (sleep) in control group while starting unit. Ignoring.", None),
    ("systemd", 6, "getty@tty1.service: Scheduled restart job, restart counter is at 1.", None),
    ("python3", 3, "pam_faillock(d-aquila:auth): Error opening the tally file for alice: Read-only file system", "other_error"),
    ("systemd", 4, "run-u253.service: Failed with result 'exit-code'.", "other_warning"),
    ("systemd", 4, "user@1000.service: Failed with result 'exit-code'.", "other_warning"),
    ("systemd", 4, "Dependency failed for sssd-nss.socket - SSSD NSS Service responder socket.", None),
    ("systemd", 3, "Timed out waiting for device dev-ttyS0.device - /dev/ttyS0.", "other_error"),
    ("sssd_be", 6, "Backend is online", None),
    ("nslcd", 6, "[7b23c6] <passwd=\"alice\"> connected to LDAP server ldap://10.0.0.1/", None),
    ("multipathd", 5, "mpatha: remaining active paths: 2", None),
    ("slurmctld", 6, "accounting_storage/slurmdbd: clusteracct_storage_p_register_ctld: Registering slurmctld at port 6817 with slurmdbd", None),
    ("slurmctld", 6, "update_node: node node03 state set to IDLE", None),
    ("slurmctld", 6, "update_node: node node03 reason set to: new memory on Friday", None),
    ("slurmdbd", 6, "slurmdbd version 23.11.4 started", None),
    ("slurmstepd", 3, "error: *** JOB 4711 ON node03 CANCELLED AT 2026-12-24T10:00:00 DUE TO NODE FAILURE, SEE SLURMCTLD LOG FOR DETAILS ***", "other_error"),
    ("kernel", 4, "NVRM: Xid (PCI:0000:3b:00): 154, GPU recovery action changed from 0x1 (GPU Reset Required) to 0x0 (None)", None),
    ("kernel", 6, "amdgpu 0000:83:00.0: amdgpu: 0 uncorrectable hardware errors detected in umc block", None),
    ("kernel", 6, "amdgpu 0000:83:00.0: amdgpu: GPU reset(2) succeeded!", None),
    ("kernel", 3, f"critical nexus error, dev sdc, {SECTOR}", "other_error"),
    ("systemd", 3, "/etc/systemd/system/x.service:8: Executable path is not absolute: python3", "other_error"),
    ("systemd", 4, "Configuration file /etc/systemd/system/x.service is marked world-writable. Please remove world writability permission bits. Proceeding anyway.", "other_warning"),
    ("dockerd", 4, "failed to create fsnotify watcher: inotify_add_watch /sys/fs/cgroup/memory/docker: no space left on device", "other_warning"),
    ("kernel", 6, "EXT4-fs (sda1): mounted filesystem with ordered data mode. Opts: errors=remount-ro", None),
    ("kernel", 4, "EXT4-fs (sda1): warning: maximal mount count reached, running e2fsck is recommended", "other_warning"),
    ("kernel", 5, "XFS (sda1): Unmounting Filesystem", None),
    ("kernel", 6, "nvme nvme0: 63/0/0 default/read/poll queues", None),
    ("kernel", 6, "mlx5_core 0000:5e:00.0 ens1f0np0: Link up", None),
    ("kernel", 6, "bond0: (slave eno1): link status definitely up, 25000 Mbps full duplex", None),
    ("kernel", 6, "IPv6: ADDRCONF(NETDEV_UP): eno2: link is not ready", None),
    ("kernel", 6, "IPv6: ADDRCONF(NETDEV_CHANGE): eno1: link becomes ready", None),
    ("kernel", 6, "ata5: SATA link down (SStatus 0 SControl 300)", None),
    ("kernel", 6, "docker0: port 1(veth1a2b3c) entered disabled state", None),
    ("kernel", 6, "veth0: veth1a2b3c: Link down", None),
    ("kernel", 6, "rcu: Hierarchical RCU implementation.", None),
    ("kernel", 6, "pcieport 0000:00:1c.0: AER: enabled with IRQ 125", None),
    ("kernel", 6, "EDAC MC0: Giving out device to module skx_edac controller Skylake Socket#0 IMC#0: DEV 0000:3a:0a.0 (INTERRUPT)", None),
    ("kernel", 6, "mce: CPU7: Core temperature/speed normal", None),
    ("kernel", 6, "nfs: server nas01 OK", None),
    ("kernel", 6, f"Lustre: {OST}: Connection restored to 10.0.0.21@tcp (at 10.0.0.21@tcp)", None),
    ("kernel", 6, "Lustre: Lustre: Build Version: 2.15.4", None),
    ("kernel", 4, "Lustre: 4242:0:(client.c:2282:ptlrpc_expire_one_request()) @@@ Request sent has failed due to network error: [sent 1/real 1]", "other_warning"),
    # Who answers "you may not", "that file is gone" or "I am busy" is there.
    ("kernel", 3, f"LustreError: 11-0: {OST}: operation ldlm_enqueue to node 10.0.0.21@tcp failed: rc = -13", "other_error"),
    ("kernel", 3, f"LustreError: 11-0: {OST}: operation mds_getattr to node 10.0.0.21@tcp failed: rc = -116", "other_error"),
    ("kernel", 3, f"LustreError: 11-0: {OST}: operation ost_write to node 10.0.0.21@tcp failed: rc = -16", "other_error"),
    ("kernel", 6, "mlx5_core 0000:5e:00.0: Port module event: module 0, Cable plugged", None),
    ("kernel", 6, "EXT4-fs (sda1): re-mounted. Opts: errors=remount-ro", None),
    ("kernel", 3, f"I/O error, dev loop0, {SECTOR}", "other_error"),
    ("kernel", 6, "md/raid1:md0: active with 2 out of 2 mirrors", None),
    ("kernel", 6, "md/raid:md0: raid level 6 active with 10 out of 10 devices, algorithm 2", None),
    ("kernel", 6, "megaraid_sas 0000:18:00.0: 3042 (492343233s/0x0001/WARN) - VD 00/0 is now PARTIALLY DEGRADED", None),
    ("smartd", 6, "Device: /dev/sda [SAT], SMART Usage Attribute: 194 Temperature_Celsius changed from 64 to 65", None),
    ("smartd", 6, "Device: /dev/sda [SAT], opened", None),
    ("zed", 5, f"{ZED} vdev_state=ONLINE", None),
    ("zed", 5, "eid=40 class=scrub_finish pool='tank' pool_state=0", None),
    ("mdadm", 5, "RebuildFinished event detected on md device /dev/md0", None),
    ("slurmctld", 3, "error: slurm_receive_msg [10.0.0.5:51234]: Zero Bytes were transmitted or received", "other_error"),
    ("slurmctld", 6, "Node node02 now responding", None),
    ("mdadm", 3, "0 errors, but the word event detected on md device is only quoted", "other_error"),
]

# Warnings and worse of fresh, healthy servers. Nobody has to hear of them.
HARMLESS: list[tuple[str, int, str]] = [
    ("kernel", 2, "Warning: Deprecated Driver is detected: nft_compat will not be maintained in a future major release and may be disabled"),
    ("kernel", 2, "Warning: Unmaintained driver is detected: ip_set"),
    ("kernel", 3, "ata3: exception Emask 0x10 SAct 0x0 SErr 0x4050002 action 0xe frozen"),
    ("kernel", 3, "ata3: irq_stat 0x00400040, connection status changed"),
    ("kernel", 3, "ata3: SError: { RecovComm PHYRdyChg CommWake DevExch }"),
    ("kernel", 3, "x86/cpu: SGX disabled by BIOS."),
    ("kernel", 3, "sd 0:0:0:0: [sda] No Caching mode page found"),
    ("kernel", 3, "sd 0:0:0:0: [sda] Assuming drive cache: write through"),
    ("kernel", 3, "Error: Driver 'pcspkr' is already registered, aborting..."),
    ("kernel", 3, "piix4_smbus 0000:00:07.3: SMBus Host Controller not enabled!"),
    ("kernel", 3, "nvidia-gpu 0000:3b:00.3: i2c timeout error e0000000"),
    ("kernel", 3, "ucsi_ccg 0-0008: ucsi_ccg_init failed - -110"),
    ("kernel", 4, "nvme nvme0: missing or invalid SUBNQN field."),
    ("kernel", 4, "nvme nvme0: using unchecked data buffer"),
    ("kernel", 3, "ipmi_si dmi-ipmi-si.0: IRQ index 0 not found"),
    ("kernel", 4, "i2c i2c-0: Systems with more than 4 memory slots not supported yet, not instantiating SPD"),
    ("kernel", 4, "usb: port power management may be unreliable"),
    ("kernel", 4, "No Local Variables are initialized for Method [_PMM]"),
    ("kernel", 4, "ACPI: \\_SB_.PMI0: _PMC evaluation failed: AE_NOT_EXIST"),
    ("kernel", 4, "ENERGY_PERF_BIAS: Set to 'normal', was 'performance'"),
    ("kernel", 3, "integrity: Problem loading X.509 certificate -65"),
    ("kernel", 3, "blacklist: Problem blacklisting hash (-13)"),
    ("kernel", 3, "Couldn't get size: 0x800000000000000e"),
    ("kernel", 3, "MODSIGN: Couldn't get UEFI db list"),
    ("kernel", 4, "perf: interrupt took too long (2503 > 2500), lowering kernel.perf_event_max_sample_rate to 79000"),
    ("kernel", 4, "workqueue: psi_avgs_work hogged CPU for >10000us 4 times, consider switching to WQ_UNBOUND"),
    ("kernel", 4, "process 'python' launched '/bin/sh' with NULL argv: empty string added"),
    ("kernel", 4, "NVRM: A GPU crash dump has been created. If possible, please run"),
    ("kernel", 4, "Lustre: scratch-OST0001: Will be in recovery for at least 2:30, or until 12 clients reconnect"),
    ("kernel", 3, "LustreError: 137-5: scratch-OST0003_UUID: not available for connect from 10.0.0.12@o2ib (no target). If you are running an HA pair check that the target is mounted on the other server."),
    ("systemd-networkd-wait-online", 3, "Timeout occurred while waiting for network connectivity."),
    ("systemd-networkd-wait-online", 3, "Event loop failed: Connection timed out"),
    ("systemd-udevd", 3, "event4: Failed to call EVIOCSKEYCODE with scan code 0x7c, and key code 190: Invalid argument"),
    ("systemd-journald", 4, "Under memory pressure, flushing caches."),
    ("slurmstepd", 3, "error: *** JOB 4711 ON node03 CANCELLED AT 2026-12-24T10:00:00 DUE TO TIME LIMIT ***"),
    ("slurmstepd", 3, "error: *** STEP 4711.0 ON node03 CANCELLED AT 2026-12-24T10:00:00 ***"),
    ("slurmstepd", 3, "error: *** JOB 4711 ON node03 CANCELLED AT 2026-12-24T10:00:00 DUE TO PREEMPTION ***"),
    ("sshd", 3, "error: ssh_msg_send: write: Broken pipe"),
    ("sshd", 3, "error: Could not load host key: /etc/ssh/ssh_host_dsa_key"),
    ("sshd", 2, "fatal: Read from socket failed: Connection reset by peer [preauth]"),
    ("kernel", 4, "mtrr: your CPUs had inconsistent fixed MTRR settings"),
    ("kernel", 4, "mtrr: your CPUs had inconsistent MTRRdefType settings"),
    ("kernel", 4, "amd_pstate: the _CPC object is not present in SBIOS or ACPI disabled"),
    ("kernel", 4, 'Unstable clock detected, switching default tracing clock to "global"\nIf you want to keep using the local clock, then add:\n  "trace_clock=local"\non the kernel command line'),
    ("kernel", 4, "hrtimer: interrupt took 20847300 ns"),
    ("kernel", 3, "tsc: Unable to calibrate against PIT"),
    ("kernel", 4, "block vda: the capability attribute has been deprecated."),
    ("kernel", 4, "GPT:20971519 != 62914559"),
    ("kernel", 4, "GPT:Primary header thinks Alt. header is not at the end of the disk."),
    ("kernel", 4, "GPT:Alternate GPT header not at the end of the disk."),
    ("kernel", 4, "GPT: Use GNU Parted to correct GPT errors."),
    ("kernel", 4, "nvidia: loading out-of-tree module taints kernel."),
    ("kernel", 4, "nvidia: module license 'NVIDIA' taints kernel."),
    ("kernel", 4, "nvidia: module verification failed: signature and/or required key missing - tainting kernel"),
    ("kernel", 4, "Disabling lock debugging due to kernel taint"),
    ("kernel", 3, "NVRM: loading NVIDIA UNIX x86_64 Kernel Module  550.90.07  Fri May 31 09:35:42 UTC 2024"),
    ("kernel", 4, "MDS CPU bug present and SMT on, data leak possible. See https://www.kernel.org/doc/html/latest/admin-guide/hw-vuln/mds.html for more details."),
    ("kernel", 3, "RETBleed: WARNING: Spectre v2 mitigation leaves CPU vulnerable to RETBleed attacks, data leaks possible!"),
    ("kernel", 4, "kauditd_printk_skb: 139 callbacks suppressed"),
    ("kernel", 3, "NVRM: The NVIDIA GPU 0000:3b:00.0 (PCI ID: 10de:2330)"),
    ("kernel", 3, f"LustreError: 11-0: {OST}: operation ost_write to node 10.0.0.21@tcp failed: rc = -122"),
    ("kernel", 4, "Lustre: Mounted scratch-client"),
    ("kernel", 4, "Lustre: Skipped 3 previous similar messages"),
    ("kernel", 3, "ACPI BIOS Error (bug): Could not resolve symbol [\\_SB.PCI0.LPC0.EC0], AE_NOT_FOUND (20210730/dswload2-162)"),
    ("kernel", 3, f"blk_update_request: I/O error, dev fd0, {SECTOR}"),
    ("kernel", 3, "Buffer I/O error on dev sr0, logical block 0, async page read"),
    ("kernel", 3, "critical target error, dev sda, sector 2048 op 0x3:(DISCARD) flags 0x800 phys_seg 1 prio class 0"),
    ("kernel", 3, "i8042: No controller found"),
    ("kernel", 3, "kvm: disabled by bios"),
    ("kernel", 4, "FINAL_REJECT: IN=eno1 OUT= MAC=52:54:00:12:34:56 SRC=192.0.2.7 DST=10.0.0.1 LEN=40 TOS=0x00 PROTO=TCP SPT=51234 DPT=23"),
    ("kernel", 4, "TCP: eth0: Driver has suspect GRO implementation, TCP performance may be compromised."),
    ("kernel", 4, "SELinux: (dev virtiofs, type virtiofs) has no security xattr handler"),
    ("kernel", 3, "SELinux: systemd-tmpfile (7039) wrote to checkreqprot. This is no longer supported."),
    ("kernel", 4, "hv_storvsc fd1d2cbd-ce7c-535c-966b-eb5f811c95f0: tag#319 cmd 0x2a status: scsi 0x0 srb 0x4 host 0xc00000a1"),
    ("kernel", 3, "misc dxg: dxgk: dxgkio_query_adapter_info: Ioctl failed: -22"),
    ("kernel", 3, "WSL (132 - ) ERROR: operator():325: Failed to connect to port: 8020, family: 2, errno: 111"),
    ("systemd", 4, "/usr/lib/systemd/system/x.service:9: Unit uses KillMode=none. This is unsafe, as it disables systemd's process lifecycle management for the service."),
    ("systemd", 4, "/etc/systemd/system/x.service:12: Unknown key name 'Foo' in section 'Service', ignoring."),
    ("systemd", 4, "/usr/lib/systemd/system/x.service:9: Standard output type syslog is obsolete, automatically updating to journal."),
    ("systemd", 4, "docker.service: Current command vanished from the unit file, execution of the command list won't be resumed."),
    ("systemd", 4, "NetworkManager-wait-online.service: Failed with result 'exit-code'."),
    ("systemd", 4, "dnf-makecache.service: Failed with result 'exit-code'."),
    ("systemd-journald", 4, "File /var/log/journal/0123456789abcdef/system.journal corrupted or uncleanly shut down, renaming and replacing."),
    ("systemd-sysctl", 4, "Couldn't write '1' to 'kernel/apparmor_restrict_unprivileged_userns', ignoring: No such file or directory"),
    ("systemd-resolved", 4, "Using degraded feature set UDP instead of UDP+EDNS0 for DNS server 192.0.2.53."),
    ("firewalld", 4, "WARNING: COMMAND_FAILED: '/usr/sbin/iptables -w10 -t nat -D PREROUTING' failed: iptables: Bad rule (does a matching rule exist in that chain?)."),
    ("firewalld", 4, "WARNING: COMMAND_FAILED: '/usr/sbin/ip6tables -w10 -t filter -F DOCKER-ISOLATION-STAGE-1' failed: ip6tables: No chain/target/match by that name."),
    ("firewalld", 4, "WARNING: COMMAND_FAILED: '/usr/sbin/iptables -w10 -t filter -X DOCKER' failed: iptables v1.8.10 (nf_tables): Chain 'DOCKER' does not exist\nTry `iptables -h' or 'iptables --help' for more information."),
    ("firewalld", 3, "ERROR: NAME_CONFLICT: new_policy_object(): 'docker-forwarding'"),
    ("firewalld", 4, "WARNING: AllowZoneDrifting is enabled. This is considered an insecure configuration option. It will be removed in a future release. Please consider disabling it now."),
    ("irqbalance", 4, "Cannot change IRQ 35 affinity: Operation not permitted"),
    ("irqbalance", 4, "IRQ 35 affinity is now unmanaged"),
    ("NetworkManager", 4, "<warn>  [1798088473.0918] device (eth1): Activation: failed for connection 'Wired connection 1'"),
    ("sshd", 3, "error: kex_exchange_identification: Connection closed by remote host"),
    ("sshd-session", 3, "error: mm_reap: preauth child terminated by signal 15"),
    ("sshd", 2, f"fatal: Timeout before authentication for {A} port 51234"),
    ("sshd", 3, "error: connect_to localhost port 8888: failed."),
    ("dbus-broker-launch", 3, "Activation request for 'org.freedesktop.nm_dispatcher' failed."),
    ("rpc.idmapd", 4, "Setting log level to 0"),
    ("blkmapd", 3, "open pipe file /run/rpc_pipefs/nfs/blocklayout failed: No such file or directory"),
    ("rpc.mountd", 4, "mountd: No V2 or V3 listeners created!"),
    ("login", 3, "PAM unable to dlopen(pam_lastlog.so): /lib/security/pam_lastlog.so: cannot open shared object file: No such file or directory"),
    ("su", 2, "pam_unix(su:auth): auth could not identify password for [root]"),
    ("smartd", 2, "Device: /dev/nvme0, number of Error Log entries increased from 12 to 13"),
    ("multipathd", 3, "sda: failed to get sysfs uid: No such file or directory"),
]


class SenderTests(unittest.TestCase):
    def test_whose_logs_are_here(self) -> None:
        book = Book("master")
        self.assertEqual(book.senders(START), ["master"])
        def line(host: str, at: float) -> happened.Line:
            return happened.Line(time=START + at, host=host, source="sshd", text="Server listening on 0.0.0.0 port 22.")
        book.add([line("node02", 0), line("node01", 0), line("node03", -2 * happened.DAY)], START + 10)
        self.assertEqual(book.senders(START + 10), ["master", "node01", "node02"])
        # Whoever was silent for a day does not send any more.
        self.assertEqual(book.senders(START + happened.DAY + 60), ["master"])


class SentenceTests(unittest.TestCase):
    def test_every_sentence_becomes_its_event(self) -> None:
        for kind, program, priority, text, facts in SENTENCES:
            with self.subTest(text):
                found = events(entry(program, text, priority=priority))
                self.assertEqual([(event["kind"], event["facts"]) for event in found], [(kind, facts)])
                self.assertEqual((found[0]["host"], found[0]["count"], found[0]["first"], found[0]["last"]), ("master", 1, START, START))
                self.assertEqual([line["source"] for line in found[0]["lines"]], [program])

    def test_what_does_not_work_any_more_is_never_called_a_small_matter(self) -> None:
        """Of a small matter the page says that nobody has to do anything."""
        for kind, program, priority, text, _ in SENTENCES:
            if kind in {"disk_full", "disk_error", "memory_error", "device_error", "gpu_error", "too_hot", "file_system_error", "storage_silent", "storage_evicted", "path_lost", "card_trouble", "table_full", "node_out", "trust_lost", "cable_out", "node_silent", "other_error"}:
                with self.subTest(text):
                    self.assertIn(events(entry(program, text, priority=priority))[0]["level"], {"bad", "warn"})

    def test_the_journal_is_asked_for_every_sentence_that_does_not_call_itself_a_warning(self) -> None:
        about_people = "|".join((happened.LET_IN, happened.TURNED_DOWN, happened.ACCOUNTS))
        for kind, program, priority, text, _ in SENTENCES:
            if priority > 4 and program != "systemd":
                with self.subTest(text):
                    self.assertIn(program, OPS | set(happened.TALKERS) | {"kernel", "slurmctld"})
                    self.assertRegex(text, happened.WORTH_OF_SLURM if program == "slurmctld" else about_people if program in OPS else happened.WORTH)

    def test_every_kind_has_a_sentence(self) -> None:
        with_a_test_of_its_own = {"login_guessed", "crashed", "service_restarts", "problem"}
        self.assertEqual({row[0] for row in SENTENCES} | with_a_test_of_its_own, set(happened.KINDS))

    def test_sentences_that_only_look_alike(self) -> None:
        for program, priority, text, kind in LOOK_ALIKES:
            with self.subTest(text):
                self.assertEqual([event["kind"] for event in events(entry(program, text, priority=priority))], [kind] if kind else [])

    def test_what_means_nothing_is_only_counted(self) -> None:
        for program, priority, text in HARMLESS:
            with self.subTest(text):
                answer = tell(entry(program, text, priority=priority))
                self.assertEqual((answer["events"], answer["harmless"], answer["strip"]), ([], 1, [[0, 0, 0]] * 48))
                self.assertEqual(len(answer["ordinary"]["lines"]), 1)  # Whoever wants to see it finds it among the lines.

    def test_harmless_is_only_what_the_right_program_says(self) -> None:
        self.assertEqual([event["kind"] for event in events(entry("myprogram", "IRQ 35 affinity is now unmanaged", priority=4))], ["other_warning"])
        self.assertEqual([event["kind"] for event in events(entry("firewalld", "ERROR: COMMAND_FAILED: python-nftables", priority=3))], ["other_error"])


class LoginTests(unittest.TestCase):
    def test_one_connection_counts_every_password_once(self) -> None:
        """This is what sshd of Rocky Linux 9 writes for three wrong passwords in one connection."""
        texts = [
            f"Invalid user admin from {A} port 51234", "pam_unix(sshd:auth): check pass; user unknown", f"pam_unix(sshd:auth): authentication failure; {AUTH}",
            f"Failed password for invalid user admin from {A} port 51234 ssh2", f"Failed password for invalid user admin from {A} port 51234 ssh2", f"Failed password for invalid user admin from {A} port 51234 ssh2",
            f"error: maximum authentication attempts exceeded for invalid user admin from {A} port 51234 ssh2 [preauth]", f"Disconnecting invalid user admin {A} port 51234: Too many authentication failures [preauth]",
            f"PAM 2 more authentication failures; {AUTH}",
        ]
        found = events(*(entry("sshd", text, at, _PID="900") for at, text in enumerate(texts)))
        self.assertEqual([(event["kind"], event["count"], event["facts"]) for event in found], [("login_refused", 3, {"from": A, "users": ["admin"], "user_count": 1})])

    def test_an_address_that_tries_many_names_is_one_event(self) -> None:
        names = ["root", "admin", "test", "oracle", "ubuntu", "git", "root", "root", "admin", "pi", "root", "postgres"]
        found = events(*(entry("sshd", f"Failed password for invalid user {name} from {A} port {5000 + place} ssh2", place * 10, _PID=str(place)) for place, name in enumerate(names)))
        self.assertEqual((len(found), found[0]["count"], found[0]["level"]), (1, 12, "warn"))
        self.assertEqual((found[0]["facts"]["users"][:2], len(found[0]["facts"]["users"]), found[0]["facts"]["user_count"]), (["root", "admin"], 5, 8))
        self.assertEqual((found[0]["first"], found[0]["last"], found[0]["id"]), (START, START + 110, f"login_refused:master:{A}"))

    def test_a_few_wrong_passwords_are_no_reason_to_worry(self) -> None:
        found = events(*(entry("sshd", f"Failed password for alice from {A} port 51234 ssh2", at) for at in range(3)))
        self.assertEqual((found[0]["count"], found[0]["level"]), (3, "info"))

    def test_a_password_that_is_right_after_many_wrong_ones_was_guessed(self) -> None:
        wrong = [entry("sshd", f"Failed password for root from {A} port {5000 + at} ssh2", at * 60, _PID=str(at)) for at in range(12)]
        found = {event["kind"]: event for event in events(*wrong, entry("sshd", f"Accepted password for root from {A} port 7000 ssh2", 800, _PID="99"))}
        self.assertEqual(set(found), {"login_refused", "login_guessed"})
        self.assertEqual((found["login_guessed"]["level"], found["login_guessed"]["facts"]), ("bad", {"from": A, "user": "root", "failures": 12}))

    def test_a_key_cannot_be_guessed_and_yesterdays_mistakes_do_not_count(self) -> None:
        wrong = [entry("sshd", f"Failed password for root from {A} port {5000 + at} ssh2", at, _PID=str(at)) for at in range(12)]
        by_key = entry("sshd", f"Accepted publickey for root from {A} port 7000 ssh2: RSA SHA256:abc", 100, _PID="99")
        later = entry("sshd", f"Accepted password for root from {A} port 7000 ssh2", 4000, _PID="99")
        self.assertEqual([event["kind"] for event in events(*wrong, by_key)], ["login", "login_refused"])
        self.assertEqual([event["kind"] for event in events(*wrong, later)], ["login", "login_refused"])

    def test_who_tried_no_password_has_guessed_nothing(self) -> None:
        """A program whose key is refused every few minutes, or that is too old to agree on one. Then a person signs in from the same computer."""
        for text in ("Connection closed by authenticating user bob 10.0.0.5 port {} [preauth]", "Failed gssapi-with-mic for bob from 10.0.0.5 port {} ssh2",
                     "fatal: Unable to negotiate with 10.0.0.5 port {}: no matching host key type found. Their offer: ssh-rsa [preauth]"):
            refused = [entry("sshd", text.format(5000 + at), at * 60, _PID=str(at)) for at in range(12)]
            for user in ("bob", "alice"):
                with self.subTest(text, user=user):
                    found = events(*refused, entry("sshd", f"Accepted password for {user} from 10.0.0.5 port 7000 ssh2", 800, _PID="99"))
                    self.assertEqual([(event["kind"], event["level"], event["count"]) for event in found], [("login", "info", 1), ("login_refused", "warn", 12)])

    def test_people_behind_the_same_address_mistype_now_and_then(self) -> None:
        wrong = [entry("sshd", f"Failed password for user{at} from 10.0.0.5 port {5000 + at} ssh2", at * 60, _PID=str(at)) for at in range(12)]
        self.assertEqual([event["kind"] for event in events(*wrong, entry("sshd", "Accepted password for prof from 10.0.0.5 port 7000 ssh2", 800, _PID="99"))], ["login", "login_refused"])

    def test_who_tries_names_that_nobody_has_is_guessing(self) -> None:
        wrong = [entry("sshd", f"Failed password for {name} from {A} port 5000 ssh2", at * 60, _PID=str(at)) for at, name in enumerate(["root", "invalid user admin", "invalid user oracle"] * 4)]
        found = {event["kind"]: event for event in events(*wrong, entry("sshd", f"Accepted password for alice from {A} port 7000 ssh2", 800, _PID="99"))}
        self.assertEqual((found["login_guessed"]["level"], found["login_guessed"]["facts"]), ("bad", {"from": A, "user": "alice", "failures": 12}))

    def test_a_password_can_be_tried_on_the_page_and_used_elsewhere(self) -> None:
        wrong = [entry("python3", "pam_unix(d-aquila:auth): authentication failure; logname= uid=0 euid=0 tty=d-aquila ruser= rhost=192.0.2.7  user=bob", at * 60, 5, _PID="700") for at in range(12)]
        self.assertEqual({event["kind"] for event in events(*wrong, entry("sshd", f"Accepted password for bob from {A} port 7000 ssh2", 800, _PID="99"))}, {"login_guessed", "login_refused"})

    def test_somebody_of_ldap_is_not_refused_before_he_is_let_in(self) -> None:
        """Ubuntu asks for the accounts of the server first, which do not know alice, and then LDAP."""
        texts = [f"pam_unix(sshd:auth): authentication failure; {AUTH} user=alice", f"pam_sss(sshd:auth): authentication success; {AUTH}user=alice", f"Accepted password for alice from {A} port 51234 ssh2"]
        self.assertEqual([event["kind"] for event in events(*(entry("sshd", text, at) for at, text in enumerate(texts)))], ["login"])
        page = [entry("python3", text.replace("tty=ssh", "tty=d-aquila"), at) for at, text in enumerate(texts[:2])]
        self.assertEqual(events(*page), [])

    def test_a_wrong_password_before_the_right_one_still_counts(self) -> None:
        texts = [f"Failed password for alice from {A} port 51234 ssh2", f"Accepted password for alice from {A} port 51234 ssh2"]
        self.assertEqual([event["kind"] for event in events(*(entry("sshd", text, at) for at, text in enumerate(texts)))], ["login", "login_refused"])

    def test_three_wrong_passwords_for_sudo_are_three(self) -> None:
        found = events(entry("sudo", "     bob : 3 incorrect password attempts ; TTY=pts/1 ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/su", priority=1))
        self.assertEqual((found[0]["kind"], found[0]["count"], found[0]["level"]), ("admin_refused", 3, "warn"))

    def test_two_lines_about_one_new_password_are_one(self) -> None:
        """Ubuntu writes one line of PAM and one of passwd itself."""
        found = events(entry("passwd", "pam_unix(passwd:chauthtok): password changed for dave", 0, 5), entry("passwd", "password for 'dave' changed by 'root'", 0.01))
        self.assertEqual([(event["kind"], event["count"]) for event in found], [("account_changed", 1)])

    def test_the_last_command_is_shown(self) -> None:
        found = events(*(entry("sudo", f"   alice : TTY=pts/0 ; PWD=/home/alice ; USER=root ; COMMAND=/usr/bin/tail /var/log/{name}", at) for at, name in enumerate(("messages", "secure"))))
        self.assertEqual([(event["count"], event["facts"]["command"]) for event in found], [(2, "/usr/bin/tail /var/log/secure")])


class MischiefTests(unittest.TestCase):
    def test_a_line_that_nobody_expected_does_not_hide_the_others(self) -> None:
        understand = Book._understand

        def stumble(book: Book, line: happened.Line) -> bool:
            if line.text == "strange":
                raise ValueError(line.text)
            return understand(book, line)

        with mock.patch.object(Book, "_understand", stumble), self.assertLogs(happened.log):
            found = events(entry("app", "strange", 0, 3), entry("sshd", "Accepted password for bob from 10.0.0.5 port 50000 ssh2", 1))
        self.assertEqual([event["kind"] for event in found], ["login"])

    def test_a_name_cannot_point_at_another_address(self) -> None:
        for name in ("root from 10.0.0.1 port 22 ssh2", "root from 10.0.0.1", "x 10.0.0.1 port 22", "Accepted password for root from 10.0.0.1 port 22 ssh2"):
            for text in (f"Failed password for invalid user {name} from {A} port 51234 ssh2", f"Invalid user {name} from {A} port 51234", f"Connection closed by invalid user {name} {A} port 51234 [preauth]"):
                with self.subTest(text):
                    found = events(entry("sshd", text))
                    self.assertEqual([(event["kind"], event["facts"]["from"], event["facts"]["users"]) for event in found], [("login_refused", A, [name])])

    def test_a_name_cannot_speak_for_the_kernel(self) -> None:
        name = "Out of memory: Killed process 1 (systemd)"
        self.assertEqual([event["kind"] for event in events(entry("sshd", f"Invalid user {name} from {A} port 51234"))], ["login_refused"])

    def test_names_are_cut_and_cleaned(self) -> None:
        name = "<script>alert(1)</script>\x1b[31m\u202e" + "A" * 10000
        event = events(entry("sshd", f"Failed password for invalid user {name} from {A} port 51234 ssh2"[:9000]), entry("sshd", f"Invalid user {name[:90]} from {A} port 51234"))[0]
        self.assertEqual(event["facts"]["users"], [("<script>alert(1)</script>" + "A" * 64)[:64]])
        self.assertTrue(all(len(line["text"]) <= 2000 for line in event["lines"]))
        self.assertNotRegex(str(event), "[\x00-\x08\x0e-\x1f\u202e]")
        self.assertRegex(events(entry("sshd", f"Accepted password for a<b from {A} port 51234 ssh2"))[0]["id"], r"^login:master:[0-9a-f]{16}$")

    def test_who_only_calls_himself_sshd_is_not_believed(self) -> None:
        """logger -t sshd ... of an ordinary person. The journal adds who it was."""
        text = "Accepted password for root from 192.0.2.66 port 51234 ssh2"
        by_logger = {"_UID": "1000", "_COMM": "logger", "_EXE": "/usr/bin/logger"}
        self.assertEqual(events(entry("sshd", text, **by_logger)), [])
        self.assertEqual([(event["kind"], event["facts"]["program"]) for event in events(entry("sshd", text, priority=3, **by_logger))], [("other_error", "logger")])
        self.assertEqual([event["facts"]["program"] for event in events(entry("sshd", text, priority=3, _UID="1000", _COMM="sshd", _EXE="/home/bob/sshd"))], ["?"])
        self.assertEqual([event["kind"] for event in events(entry("sshd", text, _UID="74", _COMM="sshd", _EXE="/usr/sbin/sshd"))], ["login"])

    def test_nobody_but_the_kernel_speaks_for_the_kernel(self) -> None:
        found = events(entry("kernel", "Kernel panic - not syncing: joke", priority=0, _TRANSPORT="syslog", _UID="1000", _COMM="logger", _EXE="/usr/bin/logger"))
        self.assertEqual([(event["kind"], event["level"], event["facts"]["program"]) for event in found], [("other_error", "warn", "logger")])

    def test_a_name_in_brackets_does_not_make_systemd(self) -> None:
        """systemd calls its child that is about to become sshd "(sshd)". But anybody can send such a name, and the name of a service with it."""
        failure = [service("slurmd.service: Main process exited, code=exited, status=1/FAILURE", 10, 5), service("slurmd.service: Failed with result 'exit-code'.", 10.01)]
        for program, who in (("logger", {"_UID": "65534", "_COMM": "logger", "_EXE": "/usr/bin/logger", "_SYSTEMD_UNIT": "run-u7.service"}), ("sh", {"_UID": "33", "_COMM": "sh", "_EXE": "/usr/bin/dash", "_SYSTEMD_UNIT": "apache2.service"}),
                             ("?", {"_UID": "1000"})):
            for text in ("slurmd.service: This server was attacked. Call me now.", "slurmd.service: Failed with result 'signal'."):
                with self.subTest(text, program=program):
                    forged = entry("(slurmd)", text, 0, 2, _PID="4242", UNIT="slurmd.service", **who)
                    failed, said = events(forged, *failure)
                    self.assertEqual((failed["kind"], failed["facts"], [line["source"] for line in failed["lines"]]), ("service_failed", {"service": "slurmd", "why": "exit"}, ["systemd", "systemd"]))
                    self.assertEqual((said["kind"], said["facts"]["program"], [line["source"] for line in said["lines"]]), ("other_error", program, [program]))

    def test_the_child_of_systemd_is_believed_when_the_journal_was_too_slow_to_see_it(self) -> None:
        """Then it has become the program of the service already. That one could write anything, so only what systemd always says there counts."""
        late = {"_PID": "4242", "_UID": "981", "_COMM": "slurmctld", "_EXE": "/usr/sbin/slurmctld", "_SYSTEMD_UNIT": "slurmctld.service", "UNIT": "slurmctld.service"}
        answer = tell(entry("(slurmctld)", "slurmctld.service: Referenced but unset environment variable evaluates to an empty string: SLURMCTLD_OPTIONS", 0, 4, **late))
        self.assertEqual((answer["events"], answer["harmless"]), ([], 1))
        self.assertEqual([event["facts"]["program"] for event in events(entry("(slurmctld)", "slurmctld.service: Call me now.", 0, 3, **late))], ["?"])

    def test_programs_that_are_gone_at_once_are_believed(self) -> None:
        """sudo and passwd work for ordinary people, and the journal often finds nothing more about them."""
        self.assertEqual([event["kind"] for event in events(entry("sudo", "     bob : user NOT in sudoers ; TTY=pts/1 ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/su", priority=1, _UID="1000"))], ["admin_refused"])

    def test_slurm_can_lie_in_a_folder_that_all_servers_share(self) -> None:
        def kind(path: str, unit: str) -> list[str]:
            return [event["kind"] for event in events(entry("slurmctld", "error: Nodes node02 not responding", priority=3, _UID="1001", _COMM="slurmctld", _EXE=path, _SYSTEMD_UNIT=unit))]

        self.assertEqual(kind("/opt/slurm/sbin/slurmctld", "session-7.scope"), ["node_silent"])
        self.assertEqual(kind("/shared/slurm/sbin/slurmctld", "slurmctld.service"), ["node_silent"])
        self.assertEqual(kind("/home/bob/slurmctld", "session-7.scope"), ["other_error"])

    def test_passwords_do_not_get_out(self) -> None:
        for text in (
            "mysql -u root -pS3cret slurm_acct_db", "mysqldump --user=root --password=S3cret db", "mysqldump --password 'S3cret S3cret' db", "MYSQL_PWD=S3cret mysqldump db", "PASSWORD=S3cret ./install.sh", "DB_PASSWORD='S3cret S3cret' ./x",
            "curl -u admin:S3cret https://10.0.0.5/redfish/v1", "curl https://admin:S3cret@10.0.0.5/x", "curl -H 'Authorization: Bearer S3cret' https://10.0.0.5", "curl -H PRIVATE-TOKEN: S3cret https://10.0.0.5",
            "ipmitool -I lanplus -H 10.0.0.5 -U admin -P S3cret power status", "ipmitool user set password 2 S3cret", "racadm -r 10.0.0.5 -u root -p S3cret getsysinfo", "sshpass -p S3cret ssh node01", "sshpass -pS3cret ssh node01",
            "useradd -m -p 'S3cret' dave", "ldapadd -x -D cn=admin -w S3cret -f a.ldif", "redis-cli -a S3cret ping", "docker login -u bob -p S3cret registry", "kubeadm join 10.0.0.5:6443 --token S3cret --discovery-token-ca-cert-hash S3cret",
            "bash -c echo dave:S3cret | chpasswd", "bash -c 'echo dave:S3cret|chpasswd'", "mysql -e \"create user 'slurm'@'localhost' identified by 'S3cret'\"", "mysqladmin -u root password S3cret", "smbclient //nas01/x -U bob%S3cret",
            "htpasswd -b /etc/x.htpasswd bob S3cret", "openssl req -passin pass:S3cret -new", 'curl -d {"user":"bob","password":"S3cret"} https://10.0.0.5', "rootpw=S3cret ./x", "x --db-password=S3cret --verbose", "slappasswd -s S3cret",
        ):
            with self.subTest(text):
                line = f"   alice : TTY=pts/0 ; PWD=/home/alice ; USER=root ; COMMAND=/usr/bin/{text}"
                answer = tell(entry("sudo", line, priority=5))
                self.assertNotIn("S3cret", str(answer))
                self.assertIn("***", answer["events"][0]["facts"]["command"])
                self.assertEqual(answer["events"][0]["facts"]["user"], "alice")

    def test_a_command_in_two_pieces_does_not_give_a_password_away(self) -> None:
        self.assertNotIn("S3cret", str(tell(entry("sudo", "   alice : (command continued) -pS3cret slurm_acct_db", priority=5))))

    def test_what_is_no_password_stays(self) -> None:
        for text in (f"Failed password for root from {A} port 51234 ssh2", "pam_unix(passwd:chauthtok): password changed for dave", "     bob : 3 incorrect password attempts ; TTY=pts/1 ; PWD=/home/bob ; USER=root ; COMMAND=/usr/bin/passwd dave",
                     "alice : TTY=pts/0 ; PWD=/home/alice ; USER=root ; COMMAND=/usr/bin/rsync -u a b", "Accepted publickey for alice from 10.0.0.5 port 51234 ssh2: RSA SHA256:abc", "http://localhost:9090/graph"):
            self.assertEqual(hide_secrets(text), text)

    def test_a_long_line_does_not_hold_anybody_up(self) -> None:
        begin = time.perf_counter()
        for text in ("pass" * 5000, "\\" * 20000, "echo " + "\\" * 20000 + " | x", "mysql " * 4000, "a" * 20000 + " password", "x_" * 9000 + "=", "- " * 9000 + "token", "sudo : " * 3000, "pw" * 9000, "/a" * 9000 + " no space left on device",
                     "Node 0 " * 3000, "a[1]" * 5000, "Link " * 4000, "nvme " * 4000, "://" * 6000):
            for program in ("kernel", "sshd", "sudo", "systemd", "chronyd", "smartd", "zed", "slurmctld", "firewalld", "x"):
                tell(entry(program, text, priority=3), entry(program, text, 1, priority=6))
        self.assertLess(time.perf_counter() - begin, 20)


PAGE_ALLOCATION = [
    "warn_alloc: 21 callbacks suppressed", "kworker/0:0: page allocation failure: order:7, mode:0xdc0(GFP_KERNEL|__GFP_ZERO), nodemask=(null),cpuset=/,mems_allowed=0", "CPU: 0 UID: 0 PID: 15696 Comm: kworker/0:0 Not tainted 6.18.33 #1 PREEMPT",
    "Workqueue: hv_pri_chan vmbus_add_channel_work", "Call Trace:", " <TASK>", " dump_stack_lvl+0x5f/0x80", " warn_alloc.cold+0x7b/0xdf", " ? __pfx_kthread+0x10/0x10", " finish_task_switch.isra.0+0x9c/0x320", " ? srso_alias_return_thunk+0x5/0xfbef5", " </TASK>",
    "Mem-Info:", "active_anon:730374 inactive_anon:281273 isolated_anon:0\n active_file:311441 inactive_file:201112 isolated_file:0\n unevictable:7171 dirty:310 writeback:0", "Node 0 active_anon:2921496kB inactive_anon:1125092kB active_file:1245764kB",
    "Node 0 DMA free:14336kB boost:0kB min:32kB low:44kB high:56kB", "lowmem_reserve[]: 0 4009 4009 4009", "Node 0 DMA32: 19602*4kB (UME) 13208*8kB (UME) 0*16kB = 221680kB", "Node 0 hugepages_total=0 hugepages_free=0 hugepages_surp=0 hugepages_size=1048576kB",
    "318613 total pagecache pages", "12089 pages in swap cache", "Free swap  = 309428kB", "Total swap = 2097152kB", "2088607 pages RAM", "0 pages HighMem/MovableOnly", "63223 pages reserved", "0 pages hwpoisoned",
]
OOPS = [
    "BUG: unable to handle page fault for address: 0000000000001a28", "#PF: supervisor read access in kernel mode", "#PF: error_code(0x0000) - not-present page", "PGD 0 P4D 0 ", "Oops: 0000 [#1] PREEMPT SMP NOPTI",
    "CPU: 5 PID: 4242 Comm: python Kdump: loaded Tainted: P           OE     -------  ---  5.14.0-427.el9.x86_64 #1", "Hardware name: Example Server/Board, BIOS 1.2.3 01/02/2026", "RIP: 0010:nv_drm_x+0x12/0x40 [nvidia_drm]",
    "Code: 0f 1f 44 00 00 55 48 89 e5 41 54", "RSP: 0018:ffffb1a2c3d4e5f8 EFLAGS: 00010246", "RAX: 0000000000000000 RBX: ffff8c5d5e5d8000 RCX: 0000000000000000", "R10: 0000000000000000 R11: 0000000000000000 R12: ffff8c5d5e5d8000",
    "FS:  00007f3c2a1b4c5d(0000) GS:ffff8c6cbfd40000(0000) knlGS:0000000000000000", "CS:  0010 DS: 0000 ES: 0000 CR0: 0000000080050033", "CR2: 0000000000001a28 CR3: 0000000112345006 CR4: 0000000000770ee0", "PKRU: 55555554",
    "Call Trace:", " <TASK>", " ? show_trace_log_lvl+0x1c4/0x2df", " do_syscall_64+0x5c/0xf0", " entry_SYSCALL_64_after_hwframe+0x77/0x7f", " </TASK>", "Modules linked in: nvidia_uvm(POE) nvidia_drm(POE) nvidia_modeset(POE) nvidia(POE) lustre(OE) lmv(OE)",
    " mdc(OE) lov(OE) osc(OE) lquota(OE) fid(OE) fld(OE) ptlrpc(OE) obdclass(OE) ksocklnd(OE) lnet(OE) libcfs(OE) nft_compat nf_tables", "CR2: 0000000000001a28", "---[ end trace 0000000000000000 ]---", "Kernel panic - not syncing: Fatal exception",
    "Kernel Offset: 0x1e000000 from 0xffffffff81000000 (relocation range: 0xffffffff80000000-0xffffffffbfffffff)", "---[ end Kernel panic - not syncing: Fatal exception ]---",
]
WARNING = ["------------[ cut here ]------------", "NETDEV WATCHDOG: eno1 (tg3): transmit queue 0 timed out", "WARNING: CPU: 12 PID: 0 at net/sched/sch_generic.c:525 dev_watchdog+0x1f7/0x200", *OOPS[5:22], "---[ end trace 1a2b3c4d5e6f7a8b ]---"]


class KernelTests(unittest.TestCase):
    def test_a_long_report_of_the_kernel_is_one_event(self) -> None:
        for texts, kind in ((PAGE_ALLOCATION, "other_warning"), (OOPS, "kernel_trouble")):
            with self.subTest(kind):
                answer = tell(*kernel(*texts))
                self.assertEqual([(event["kind"], event["count"], len(event["lines"])) for event in answer["events"]], [(kind, 1, 1)])
                text = answer["events"][0]["lines"][0]["text"]
                self.assertIn("\nCall Trace:\n <TASK>\n", text)
                self.assertLessEqual(len(text), 2000)
                self.assertEqual(len(answer["ordinary"]["lines"]), len(texts))
                self.assertEqual(answer["ordinary"]["lines"][0]["text"], texts[-1].rstrip())

    def test_what_follows_a_cut_is_told_once(self) -> None:
        found = events(*kernel(*WARNING, "Something else that this list does not know"))
        self.assertEqual([(event["kind"], event["count"]) for event in found], [("other_warning", 1), ("card_trouble", 1)])
        self.assertIn(f"{WARNING[1]}\n{WARNING[2]}\n", found[1]["lines"][0]["text"])

    def test_what_nobody_knows_in_the_middle_of_a_report_belongs_to_it(self) -> None:
        texts = [*PAGE_ALLOCATION[:6], "a new kind of line in the kernel of next year", *PAGE_ALLOCATION[6:]]
        self.assertEqual([event["count"] for event in events(*kernel(*texts))], [1])
        self.assertEqual([event["kind"] for event in events(*kernel(*texts[:6], f"I/O error, dev sdb, {SECTOR}", *texts[7:]))], ["other_warning", "disk_error"][::-1])
        self.assertEqual(len(events(*kernel(*PAGE_ALLOCATION), entry("kernel", texts[6], 1, 4))), 2)

    def test_the_same_report_again_is_the_same_event(self) -> None:
        found = events(*(line for hour in range(3) for line in kernel(*PAGE_ALLOCATION, at=hour * 1000)))
        self.assertEqual([(event["kind"], event["count"], event["last"] - event["first"]) for event in found], [("other_warning", 3, 2000)])

    def test_nothing_is_swallowed_that_comes_later(self) -> None:
        found = events(*kernel(*OOPS), *kernel("Kernel panic - not syncing: Attempted to kill init!", at=60, priority=0))
        self.assertEqual(sorted(event["facts"]["what"][:12] for event in found), ["BUG: unable ", "Kernel panic"])

    def test_a_hung_task_tells_its_way_below_it(self) -> None:
        texts = ["INFO: task python:4242 blocked for more than 120 seconds.", "      Tainted: P           OE     -------  ---  5.14.0-427.el9.x86_64 #1", '"echo 0 > /proc/sys/kernel/hung_task_timeout_secs" disables this message.',
                 "task:python          state:D stack:0     pid:4242  ppid:1      flags:0x00004006", "Call Trace:", " <TASK>", " __schedule+0x229/0x550", " </TASK>"]
        found = events(*kernel(*texts, priority=3))
        self.assertEqual([(event["kind"], event["level"], event["count"], len(event["lines"])) for event in found], [("task_hung", "bad", 1, 1)])

    def test_a_job_that_wants_too_much_memory_is_stopped_and_the_server_is_well(self) -> None:
        for group in ("/slurm/uid_1000/job_4711/step_0/task_0", "/system.slice/slurmstepd.scope/job_4711/step_0/user/task_0"):
            with self.subTest(group):
                found = events(
                    entry("kernel", "python invoked oom-killer: gfp_mask=0xcc0(GFP_KERNEL), order=0, oom_score_adj=0", 0, 4), entry("kernel", "[   4242]  1000  4242  1234567  1000000  8400000        0             0 python", 0.01),
                    entry("kernel", f"oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=task_0,mems_allowed=0-1,oom_memcg={group.rsplit('/', 1)[0]},task_memcg={group},task=python,pid=4242,uid=1000", 0.02),
                    entry("kernel", "Memory cgroup out of memory: Killed process 4242 (python) total-vm:4938268kB, anon-rss:4194304kB", 0.03, 3),
                    entry("slurmstepd", "error: Detected 1 oom_kill event in StepId=4711.0. Some of the step tasks have been OOM Killed.", 1, 3))
                self.assertEqual([(event["kind"], event["topic"], event["level"], event["count"], event["facts"]) for event in found], [("out_of_memory", "jobs", "info", 1, {"program": "python", "job": "4711"})])

    def test_a_job_that_wants_too_much_memory_in_the_words_of_rocky_8(self) -> None:
        group = "/slurm/uid_1000/job_4711/step_0"
        texts = ["python invoked oom-killer: gfp_mask=0x6000c0(GFP_KERNEL), nodemask=(null), order=0, oom_score_adj=0", "Call Trace:", " dump_stack+0x41/0x60", f"Task in {group}/task_0 killed as a result of limit of {group}",
                 "memory: usage 4194304kB, limit 4194304kB, failcnt 1234", f"Memory cgroup stats for {group}: cache:0KB rss:4194304KB", "Tasks state (memory values in pages):", "[   4242]  1000  4242  1234567  1000000  8400000        0             0 python",
                 "Memory cgroup out of memory: Kill process 4242 (python) score 1003 or sacrifice child", "Killed process 4242 (python) total-vm:4938268kB, anon-rss:4194304kB, file-rss:0kB, shmem-rss:0kB",
                 "oom_reaper: reaped process 4242 (python), now anon-rss:0kB, file-rss:0kB, shmem-rss:0kB"]
        self.assertEqual([(event["kind"], event["level"], event["count"], event["facts"]) for event in events(*kernel(*texts, priority=3))], [("out_of_memory", "info", 1, {"program": "python", "job": "4711"})])

    def test_many_jobs_that_want_too_much_memory(self) -> None:
        lines = [line for number in range(20) for line in (
            entry("kernel", f"oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=x,mems_allowed=0-1,oom_memcg=/slurm/job_{4700 + number},task_memcg=/slurm/job_{4700 + number}/step_0,task=python,pid={5000 + number},uid=1000", number * 60),
            entry("kernel", f"Memory cgroup out of memory: Killed process {5000 + number} (python) total-vm:4938268kB, anon-rss:4194304kB", number * 60 + 0.01, 3),
            entry("slurmstepd", f"error: Detected 1 oom_kill event in StepId={4700 + number}.0. Some of the step tasks have been OOM Killed.", number * 60 + 1, 3))]
        event, = events(*lines)
        self.assertEqual((event["topic"], event["count"], event["facts"]), ("jobs", 20, {"program": "python", "jobs": [str(number) for number in range(4710, 4720)], "job_count": 20}))

    def test_memory_that_is_short_for_a_service_is_bad(self) -> None:
        found = events(entry("kernel", "oom-kill:constraint=CONSTRAINT_NONE,nodemask=(null),cpuset=/,mems_allowed=0,global_oom,task_memcg=/system.slice/myapp.service,task=java,pid=4242,uid=990", 0),
                       entry("kernel", "Out of memory: Killed process 4242 (java) total-vm:4938268kB", 0.01, 3), entry("systemd", "myapp.service: A process of this unit has been killed by the OOM killer.", 0.5, 5))
        self.assertEqual([(event["level"], event["topic"], event["count"], event["facts"], len(event["lines"])) for event in found], [("bad", "system", 1, {"program": "java"}, 2)])
        self.assertEqual(events(entry("kernel", "Out of memory: Killed process 4242 (slurmctld) total-vm:4938268kB", priority=3))[0]["level"], "bad")
        self.assertEqual(events(entry("kernel", "Out of memory: Killed process 4242 (python) total-vm:4938268kB", priority=3))[0]["level"], "warn")

    def test_one_crash_told_twice_is_one(self) -> None:
        found = events(entry("kernel", "python[4242]: segfault at 0 ip 00007f3c sp 00007ffd error 4 in libc.so.6[7f3c+1bc000]"), entry("kernel", "Code: 0f 1f 44 00", 0.01),
                       entry("systemd-coredump", "Process 4242 (python) of user 1000 dumped core.", 3, 2), entry("kernel", "python[5000]: segfault at 0 ip 00007f3c sp 00007ffd error 4 in libc.so.6[7f3c+1bc000]", 60))
        self.assertEqual([(event["kind"], event["count"]) for event in found], [("program_crashed", 2)])


class HardwareTests(unittest.TestCase):
    def test_a_report_of_broken_memory_is_one_event(self) -> None:
        texts = ["{1}[Hardware Error]: Hardware error from APEI Generic Hardware Error Source: 4", "{1}[Hardware Error]: It has been corrected by h/w and requires no further action", "{1}[Hardware Error]: event severity: corrected",
                 "{1}[Hardware Error]:  Error 0, type: corrected", "{1}[Hardware Error]:  fru_text: DIMM_A3", "{1}[Hardware Error]:   section_type: memory error", "{1}[Hardware Error]:   error_type: 2, single-bit ECC"]
        found = events(*kernel(*texts))
        self.assertEqual([(event["kind"], event["level"], event["count"], event["facts"]) for event in found], [("memory_error", "warn", 1, {"corrected": True, "place": "DIMM_A3"})])
        self.assertIn("single-bit ECC", found[0]["lines"][0]["text"])
        found = events(*kernel(*(text.replace("It has been corrected by h/w and requires no further action", "Something").replace("corrected", "fatal") for text in texts), priority=0))
        self.assertEqual([(event["level"], event["facts"]["corrected"]) for event in found], [("bad", False)])

    def test_a_report_about_a_card_is_not_about_memory(self) -> None:
        texts = ["{3}[Hardware Error]: Hardware error from APEI Generic Hardware Error Source: 0", "{3}[Hardware Error]: event severity: recoverable", "{3}[Hardware Error]:   section_type: PCIe error",
                 "{3}[Hardware Error]:   port_type: 4, root port", "{3}[Hardware Error]:   device_id: 0000:3b:00.0"]
        self.assertEqual([(event["kind"], event["level"], event["facts"]) for event in events(*kernel(*texts))], [("device_error", "bad", {"place": "0000:3b:00.0", "corrected": False})])

    def test_two_programs_that_tell_the_same_mistake_of_the_memory(self) -> None:
        amd = ["[Hardware Error]: Corrected error, no action required.", "[Hardware Error]: CPU:2 (19:11:1) MC17_STATUS[Over|CE|MiscV|AddrV|-|-|SyndV|CECC|-|-|-]: 0xdc2040000000011b", "[Hardware Error]: Error Addr: 0x00000001a2b3c4d0",
               "[Hardware Error]: Unified Memory Controller Ext. Error Code: 0, DRAM ECC error.", "EDAC MC1: 1 CE on mc#1csrow#3channel#0 (csrow:3 channel:0 page:0x12345 offset:0x0 grain:64 syndrome:0x11)", "[Hardware Error]: cache level: L3/GEN, tx: GEN, mem-tx: RD"]
        intel = ["mce: [Hardware Error]: Machine check events logged", "EDAC MC0: 1 CE memory read error on CPU_SrcID#0_MC#1_Chan#0_DIMM#0 (channel:0 slot:0 page:0x12345 offset:0x0 grain:32 syndrome:0x0)"]
        for texts in (amd, intel):
            found = events(*kernel(*texts))
            self.assertEqual([(event["kind"], event["count"], event["facts"]["corrected"]) for event in found], [("memory_error", 1, True)])
            self.assertIn("#", found[0]["facts"]["place"])

    def test_a_mistake_that_was_not_corrected_is_bad_also_in_short_words(self) -> None:
        """Without a program that explains it, the processor tells only a number, also about what happened before a crash. A corrected mistake has almost the same words."""
        logged = "mce: [Hardware Error]: Machine check events logged"
        before_the_crash = [logged, "mce: [Hardware Error]: CPU 0: Machine Check: 0 Bank 5: be00000000800400", "mce: [Hardware Error]: TSC 0 ADDR fffffffface12345 MISC 86"]
        in_a_program = [logged, "mce: Uncorrected hardware memory error in user-access at 3d4f8c1000", "Memory failure: 0x3d4f8c1: Sending SIGBUS to python3:4242 due to hardware memory corruption",
                        "Memory failure: 0x3d4f8c1: recovery action for dirty LRU page: Recovered"]
        corrected = [logged, "mce: [Hardware Error]: CPU 0: Machine Check: 0 Bank 8: 8c00004000010090"]
        for texts, level in ((before_the_crash, "bad"), (in_a_program, "bad"), (corrected, "warn")):
            with self.subTest(texts[1]):
                found = events(*kernel(*texts))
                self.assertEqual([(event["kind"], event["level"], event["count"], event["facts"]["corrected"], event["lines"][0]["text"]) for event in found], [("memory_error", level, 1, level == "warn", "\n".join(texts))])

    def test_two_reports_of_one_mistake_that_do_not_say_where_it_was(self) -> None:
        texts = ["{2}[Hardware Error]: Hardware error from APEI Generic Hardware Error Source: 0", "{2}[Hardware Error]: event severity: recoverable", "{2}[Hardware Error]:   section_type: memory error",
                 "EDAC MC0: 1 UE multi-bit ECC on unknown memory (page:0x3d4f8c1 offset:0x0 grain:1)"]
        self.assertEqual([(event["kind"], event["level"], event["count"], event["facts"], len(event["lines"])) for event in events(*kernel(*texts, priority=0))], [("memory_error", "bad", 1, {"corrected": False}, 2)])

    def test_the_lines_after_a_mistake_of_a_card_belong_to_it(self) -> None:
        texts = ["pcieport 0000:00:1c.0: AER: Corrected error received: 0000:3b:00.0", "nvme 0000:3b:00.0: PCIe Bus Error: severity=Corrected, type=Physical Layer, (Receiver ID)",
                 "nvme 0000:3b:00.0:   device [144d:a808] error status/mask=00000001/0000e000", "nvme 0000:3b:00.0:    [ 0] RxErr                  (First)"]
        found = events(*kernel(*texts))
        self.assertEqual([(event["kind"], event["level"], event["count"], len(event["lines"])) for event in found], [("device_error", "warn", 1, 4)])

    def test_a_disk_is_one_thing_whatever_part_of_it_fails(self) -> None:
        texts = ["sd 0:0:1:0: [sdb] tag#12 Sense Key : Medium Error [current] ", "sd 0:0:1:0: [sdb] tag#12 Add. Sense: Unrecovered read error", f"critical medium error, dev sdb, {SECTOR}", "Buffer I/O error on dev sdb1, logical block 15432, async page read",
                 "Buffer I/O error on dev dm-3, logical block 15000, async page read"]
        found = events(*kernel(*texts, priority=3))
        self.assertEqual([(event["kind"], event["id"], event["count"]) for event in found], [("disk_error", "disk_error:master:sdb", 1)])

    def test_the_connection_of_a_disk_is_told_when_the_disk_itself_is_not(self) -> None:
        texts = ["ata1.00: exception Emask 0x0 SAct 0x0 SErr 0x0 action 0x0", "ata1.00: irq_stat 0x40000001", "ata1.00: failed command: READ DMA EXT", "ata1.00: cmd 25/00:08:80:d0:1a/00:00:00:00:00/e0 tag 10 dma 4096 in", "ata1.00: status: { DRDY ERR }", "ata1.00: error: { UNC }"]
        self.assertEqual([(event["facts"], event["count"]) for event in events(*kernel(*texts, priority=3))], [({"disk": "ata1.00", "what": "read"}, 1)])
        self.assertEqual([event["facts"]["disk"] for event in events(*kernel(*texts, f"I/O error, dev sda, {SECTOR}", priority=3))], ["sda"])

    def test_what_a_mistake_brings_with_it_is_not_told_apart(self) -> None:
        mirror = ["md/raid1:md0: Disk failure on sda1, disabling device.", "md/raid1:md0: Operation continuing on 1 devices."]
        files = ["XFS (sda1): Metadata corruption detected at xfs_agi_read_verify+0x5e/0x110 [xfs], xfs_agi block 0x2", "XFS (sda1): Unmount and run xfs_repair", "XFS (sda1): First 128 bytes of corrupted metadata buffer:",
                 "00000000: 58 41 47 49 00 00 00 01 00 00 00 00 00 00 0a 00  XAGI............", "00000010: 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00  ................"]
        for texts, kind, lines in ((mirror, "disk_error", 1), (files, "file_system_error", 3)):
            self.assertEqual([(event["kind"], event["count"], len(event["lines"])) for event in events(*kernel(*texts, priority=1))], [(kind, 1, lines)])

    def test_a_mirror_that_has_only_one_of_its_disks(self) -> None:
        """It says so only once, when it is put together at the start of the server."""
        found = events(*kernel("md: kicking non-fresh sdb1 from array!", "md/raid1:md0: active with 1 out of 2 mirrors"))
        self.assertEqual([(event["kind"], event["level"], event["facts"]) for event in found], [("disk_error", "bad", {"disk": "sdb1"})])

    def test_a_shelf_full_of_broken_disks_holds_nobody_up(self) -> None:
        """Two lines a second, about 84 disks and what is built on them. Whoever asks for an answer has to wait while the one before is made."""
        lines = [entry("kernel", f"I/O error, dev sd{'abcd'[place % 4]}{'abcdefghijklmnopqrstu'[place % 21]}, {SECTOR}" if turn else f"Buffer I/O error on dev dm-{place % 84}, logical block 15432, lost async page write", place + turn / 2 - 72000, 3)
                 for place in range(10000) for turn in range(2)]
        book = Book("master")
        book.add([from_journal(line, "master") for line in lines], NOW)
        begin = time.process_time()
        answer = book.tell(NOW, 24)
        self.assertLess(time.process_time() - begin, 0.8)
        self.assertEqual({(event["kind"], event["facts"]["disk"][:2]) for event in answer["events"]}, {("disk_error", "sd")})
        self.assertEqual((len(answer["events"]), sum(event["count"] for event in answer["events"])), (84, 10000))

    def test_the_numbers_of_the_graphics_cards(self) -> None:
        for number, level in ((79, "bad"), (48, "bad"), (63, "warn"), (94, "warn"), (154, "warn"), (13, "info"), (31, "info"), (43, "info")):
            found = events(entry("kernel", f"NVRM: Xid (PCI:0000:3b:00): {number}, pid=4242, name=python, Ch 00000008", priority=4))
            self.assertEqual([(event["kind"], event["level"], event["topic"]) for event in found], [("gpu_error", level, "hardware")])

    def test_a_card_that_the_server_was_started_anew_for(self) -> None:
        """Nobody says that it helped, so it is not called over. But somebody has seen to it."""
        anew = entry("kernel", "Linux version 5.14.0-427.el9.x86_64", 300, 5, _BOOT_ID="b2")
        for text, over in (("NVRM: Xid (PCI:0000:3b:00): 79, pid='<unknown>', name=<unknown>, GPU has fallen off the bus.", False), ("EXT4-fs error (device sda2): ext4_lookup:1785: inode #131: comm ls: x", False),
                           ("BUG: kernel NULL pointer dereference, address: 0000000000000010", True), ("INFO: task python:4242 blocked for more than 120 seconds.", True),
                           ("NVRM: API mismatch: the client has the version 535.183.01, but", True)):
            with self.subTest(text):
                before, = events(entry("kernel", text, priority=3))
                after, = (event for event in events(entry("kernel", text, priority=3), anew) if event["kind"] == before["kind"])
                self.assertEqual((before["over"], after["level"], after["over"], after["ended"]), (False, "warn", over, START + 300 if over else None))

    def test_a_card_that_says_itself_that_it_is_well_again(self) -> None:
        said = "NVRM: Xid (PCI:0000:3b:00): 154, GPU recovery action changed from "
        event, = events(entry("kernel", f"{said}0x0 (None) to 0x1 (GPU Reset Required)", 0, 4), entry("kernel", f"{said}0x1 (GPU Reset Required) to 0x0 (None)", 90, 4))
        self.assertEqual((event["kind"], event["ended"], event["count"]), ("gpu_error", START + 90, 1))

    def test_a_program_that_reads_where_nothing_is_on_a_card_of_amd(self) -> None:
        event, = events(*kernel("amdgpu 0000:83:00.0: amdgpu: [gfxhub0] no-retry page fault (src_id:0 ring:24 vmid:3 pasid:32769, for process python pid 4242 thread python pid 4242)",
                                "amdgpu 0000:83:00.0: amdgpu:   in page starting at address 0x00007f0000000000 from IH client 0x1b (UTCL2)", "amdgpu 0000:83:00.0: amdgpu: VM_L2_PROTECTION_FAULT_STATUS:0x00301031",
                                "amdgpu 0000:83:00.0: amdgpu: \t Faulty UTCL2 client ID: TCP (0x8)", "amdgpu 0000:83:00.0: amdgpu: \t MORE_FAULTS: 0x1", priority=3))
        self.assertEqual((event["kind"], event["level"], event["count"], event["facts"]), ("gpu_error", "info", 1, {"place": "0000:83:00.0", "what": "program"}))

    def test_the_port_behind_which_a_broken_card_is(self) -> None:
        event, = events(*kernel("pcieport 0000:80:01.0: AER: Uncorrectable (Fatal) error message received from 0000:81:00.0", "nvidia 0000:81:00.0: PCIe Bus Error: severity=Uncorrectable (Fatal), type=Transaction Layer, (Receiver ID)",
                                "nvidia 0000:81:00.0: AER: can't recover (no error_detected callback)", "pcieport 0000:80:01.0: AER: Root Port link has been reset (0)", "pcieport 0000:80:01.0: AER: device recovery failed", priority=3))
        self.assertEqual((event["kind"], event["level"], event["count"], event["facts"]), ("device_error", "bad", 1, {"place": "0000:81:00.0", "corrected": False}))

    def test_a_disk_that_is_taken_out_and_one_that_is_put_in(self) -> None:
        put_in = kernel("ata3: exception Emask 0x10 SAct 0x0 SErr 0x4050002 action 0xe frozen", "ata3: irq_stat 0x00400040, connection status changed", "ata3: SError: { RecovComm PHYRdyChg CommWake DevExch }", priority=3)
        self.assertEqual(events(*put_in, *kernel("ata3: hard resetting link", "ata3: SATA link up 6.0 Gbps (SStatus 133 SControl 300)", at=1, priority=6)), [])
        self.assertEqual([event["kind"] for event in events(*put_in, *kernel("ata3.00: disable device", at=1))], ["disk_error"])

    def test_a_hot_disk_is_not_a_hot_processor(self) -> None:
        def disk(at: float) -> dict[str, object]:
            return entry("smartd", "Device: /dev/sda [SAT], Temperature 46 Celsius reached critical limit of 45 Celsius (Min/Max 20/46)", at, 2)

        hot, cool = entry("kernel", "CPU7: Core temperature is above threshold, cpu clock is throttled (total events = 1)", 600, 4), entry("kernel", "CPU7: Core temperature/speed normal", 660)
        found = {tuple(event["facts"].items()): event["over"] for event in events(disk(0), hot, cool)}
        self.assertEqual(found, {(("disk", "sda"),): False, (("what", "CPU7"),): True})
        # It is asked every half hour, and says it every time that it is still too hot.
        for now, over in ((START + 2 * happened.HOUR, False), (START + 4 * happened.HOUR, True)):
            self.assertEqual([event["over"] for event in events(disk(0), now=now)], [over])

    def test_a_server_that_became_so_hot_that_it_went_off(self) -> None:
        hot = kernel("thermal thermal_zone0: acpitz: critical temperature reached, shutting down", "reboot: HARDWARE PROTECTION shutdown (Temperature too high)", priority=0)
        event, = events(*hot)
        self.assertEqual((event["kind"], event["level"], event["count"], event["over"]), ("too_hot", "bad", 1, False))
        after = next(event for event in events(*hot, entry("kernel", "Linux version 5.14.0-427.el9.x86_64", 900, 5, _BOOT_ID="b2")) if event["kind"] == "too_hot")
        self.assertEqual((after["level"], after["ended"], after["facts"]), ("warn", START + 900, {"off": True}))

    def test_a_hot_processor_cools_down_again(self) -> None:
        hot = [entry("kernel", f"CPU{core}: Package temperature is above threshold, cpu clock is throttled (total events = 1)", core * 0.001, 4) for core in range(32)]
        found = events(*hot)
        self.assertEqual([(event["count"], event["level"], event["over"]) for event in found], [(1, "warn", False)])
        found = events(*hot, entry("kernel", "CPU3: Package temperature/speed normal", 5))
        self.assertEqual([(event["over"], event["ended"]) for event in found], [(True, START + 5)])

    def test_one_processor_does_not_cool_down_for_another(self) -> None:
        def cools(core: int, at: float) -> dict[str, object]:
            return entry("kernel", f"CPU{core}: Package temperature/speed normal", at)

        hot = [entry("kernel", f"CPU{core}: Package temperature is above threshold, cpu clock is throttled (total events = 1)", at, 4) for core, at in ((0, 0), (64, 300))]
        for later, ended in (([cools(64, 360)], None), ([cools(64, 360), cools(0, 500)], START + 500), ([cools(0, 200)], None), ([cools(0, 200), cools(64, 360)], START + 360)):
            event, = events(*hot, *later)
            self.assertEqual((event["count"], event["over"], event["ended"]), (2, ended is not None, ended))
        anew = entry("kernel", "Linux version 5.14.0-427.el9.x86_64", 900, 5, _BOOT_ID="b2")
        self.assertEqual([event["ended"] for event in events(*hot, cools(64, 360), anew) if event["kind"] == "too_hot"], [START + 900])

    def test_the_clock(self) -> None:
        wrong, stepped = entry("chronyd", "System clock wrong by 1.627582 seconds", 0, 4), entry("chronyd", "System clock was stepped by 1.627582 seconds", 0.1, 4)
        self.assertEqual([(event["level"], event["over"], event["count"]) for event in events(wrong, stepped)], [("info", True, 1)])
        self.assertEqual([(event["level"], event["over"]) for event in events(wrong, now=START + 30)], [("warn", False)])
        self.assertEqual([(event["level"], event["over"]) for event in events(wrong)], [("info", True)])  # Two seconds are made good in half a minute.
        lost = entry("chronyd", "Can't synchronise: no selectable sources", 0, 4)
        self.assertEqual([(event["level"], event["over"]) for event in events(lost)], [("warn", False)])
        self.assertEqual([(event["level"], event["ended"]) for event in events(lost, entry("chronyd", "Selected source 192.0.2.1", 600))], [("info", START + 600)])


def service(text: str, at: float = 0, priority: int = 4, unit: str = "slurmd.service") -> dict[str, object]:
    return entry("systemd", text, at, priority, UNIT=unit)


class ServiceTests(unittest.TestCase):
    def test_a_service_that_failed_and_was_started_again(self) -> None:
        old = [service("slurmd.service: Main process exited, code=exited, status=1/FAILURE", 0, 5), service("slurmd.service: Failed with result 'exit-code'.", 0.01), service("Failed to start Slurm node daemon.", 0.02, 3)]
        new = [*old[:2], service("Failed to start slurmd.service - Slurm node daemon.", 0.02, 3)]
        for lines in (old, new):
            found = events(*lines)
            self.assertEqual([(event["kind"], event["level"], event["count"], event["facts"], len(event["lines"])) for event in found],
                             [("service_failed", "bad", 1, {"service": "slurmd", "name": "Slurm node daemon", "why": "exit"}, 3)])
            for text in ("Started Slurm node daemon.", "Started slurmd.service - Slurm node daemon."):
                found = events(*lines, service(text, 300, 6))
                self.assertEqual([(event["level"], event["over"], event["ended"]) for event in found], [("warn", True, START + 300)])

    def test_it_stays_until_the_service_runs(self) -> None:
        lines = [service("slurmd.service: Failed with result 'exit-code'."), service("slurmd.service: Failed with result 'exit-code'.", 600)]
        found = events(*lines, now=NOW + 3 * 86400, hours=1)
        self.assertEqual([(event["kind"], event["level"], event["count"], event["last"]) for event in found], [("service_failed", "bad", 1, START + 600)])
        self.assertEqual(events(*lines, service("Started Slurm node daemon.", 700, 6), now=NOW + 3 * 86400, hours=1), [])
        self.assertEqual(events(*lines, now=NOW + 3 * 86400, hours=168)[0]["count"], 2)

    def test_a_service_that_systemd_starts_again_and_again(self) -> None:
        def round_of(place: int, step: float) -> list[dict[str, object]]:
            at = place * step
            return [service("slurmd.service: Main process exited, code=exited, status=1/FAILURE", at, 5), service("slurmd.service: Failed with result 'exit-code'.", at + 0.01),
                    service(f"slurmd.service: Scheduled restart job, restart counter is at {place + 1}.", at + 0.2, 6), service("Started Slurm node daemon.", at + 0.3, 6)]

        for step in (1, 30):
            lines = [line for place in range(5) for line in round_of(place, step)]
            found = events(*lines, now=START + 600)
            self.assertEqual([(event["kind"], event["level"], event["over"], event["facts"]) for event in found], [("service_restarts", "bad", False, {"service": "slurmd", "times": 5})])
            self.assertEqual([(event["level"], event["over"]) for event in events(*lines)], [("warn", True)])  # Quiet for more than an hour.
            given_up = [service("slurmd.service: Start request repeated too quickly.", 5 * step), service("slurmd.service: Failed with result 'exit-code'.", 5 * step + 0.01), service("Failed to start Slurm node daemon.", 5 * step + 0.02, 3)]
            found = events(*lines, *given_up, now=START + 600)
            self.assertEqual([(event["kind"], event["level"], event["over"]) for event in found], [("service_failed", "bad", False), ("service_restarts", "warn", True)])

    def test_one_new_start_is_no_endless_one(self) -> None:
        """A service that crashes once in a long time, and that systemd starts again. It stood still for a moment."""
        def crash(at: float) -> list[dict[str, object]]:
            return [service(text, at + part, 6, "docker.service") for part, text in enumerate((
                "docker.service: Main process exited, code=exited, status=2/INVALIDARGUMENT", "docker.service: Failed with result 'exit-code'.", "docker.service: Scheduled restart job, restart counter is at 1.",
                "Started docker.service - Docker Application Container Engine."))]

        facts = {"service": "docker", "why": "exit", "name": "Docker Application Container Engine"}
        self.assertEqual([(event["kind"], event["level"], event["count"], event["ended"], event["facts"]) for event in events(*crash(0))], [("service_failed", "warn", 1, START + 3, facts)])
        self.assertEqual([(event["kind"], event["level"], event["count"], event["over"]) for event in events(*crash(-50000), *crash(0))], [("service_failed", "warn", 2, True)])
        self.assertEqual([(event["kind"], event["level"], event["facts"]["times"], event["over"]) for event in events(*crash(0), *crash(600), now=START + 700)], [("service_restarts", "warn", 2, False)])
        self.assertEqual([(event["kind"], event["level"], event["over"]) for event in events(*crash(0)[:3], now=START + 60)], [("service_failed", "warn", True)])  # Nobody has to write that it runs.

    def test_a_service_that_ends_without_a_mistake_and_is_started_again(self) -> None:
        """The console after every logout, and the journal of Rocky Linux 9 at every start of the server."""
        def lines(step: int) -> list[dict[str, object]]:
            return [service(text, place * step + part, 6, "getty@tty1.service") for place in range(5) for part, text in enumerate((
                "getty@tty1.service: Deactivated successfully.", f"getty@tty1.service: Scheduled restart job, restart counter is at {place + 1}.", "Started getty@tty1.service - Getty on tty1."))]

        self.assertEqual(events(*lines(1200)), [])
        self.assertEqual([(event["level"], event["facts"]) for event in events(*lines(60), now=START + 400)], [("bad", {"service": "getty@tty1", "times": 5})])

    def test_a_program_that_cannot_even_be_started(self) -> None:
        """The child of systemd says it before it becomes the program. Since version 255 it calls itself after that program."""
        text = "myapp.service: Failed at step EXEC spawning /opt/myapp/run: No such file or directory"
        for name, path in (("systemd", "/usr/lib/systemd/systemd"), ("(run)", "/usr/lib/systemd/systemd-executor")):
            child = entry(name, text, 0, 3, _PID="4242", _UID="1001", _COMM="(run)", _EXE=path, _SYSTEMD_UNIT="myapp.service", UNIT="myapp.service")
            found = events(child, service("myapp.service: Main process exited, code=exited, status=203/EXEC", 0.01, 5), service("myapp.service: Failed with result 'exit-code'.", 0.02))
            self.assertEqual([(event["kind"], event["count"], len(event["lines"])) for event in found], [("service_failed", 1, 3)])
        self.assertEqual([event["kind"] for event in events(entry("systemd", text, 0, 3, _PID="4242", USER_UNIT="myapp.service"))], ["other_error"])  # The service of one person.

    def test_a_step_of_which_nothing_came_is_harmless(self) -> None:
        answer = tell(service("slurmd.service: Can't open PID file /run/slurmd.pid (yet?) after start: No such file or directory"), entry("cron", "ordinary", 1))
        self.assertEqual((answer["events"], answer["harmless"]), ([], 1))

    goodbye = entry("systemd-logind", "The system will reboot now!", 0, 5)
    anew = entry("kernel", "Linux version 5.14.0-427.el9.x86_64", 200, 5, _BOOT_ID="b2")

    def test_what_ends_while_the_server_is_being_stopped_did_not_fail(self) -> None:
        """Java ends with the number 143 when it is asked to, and a card has no connection any more when its driver goes."""
        worked = entry("kernel", "i40e 0000:3d:00.0 eno1: NIC Link is Up, 10 Gbps Full Duplex, Flow Control: None", -5000)
        ends = [service("elasticsearch.service: Main process exited, code=exited, status=143/n/a", 30, 5, "elasticsearch.service"), service("elasticsearch.service: Failed with result 'exit-code'.", 30.1, 4, "elasticsearch.service"),
                entry("kernel", "i40e 0000:3d:00.0 eno1: NIC Link is Down", 40), entry("systemd-shutdown", "Syncing filesystems and block devices.", 60)]
        self.assertEqual([event["kind"] for event in events(worked, self.goodbye, *ends, self.anew)], ["started"])
        self.assertEqual({event["kind"] for event in events(worked, *ends)}, {"service_failed", "cable_out"})  # Nobody has said that it is going to stop.
        thought_better = entry("systemd-logind", "Power key pressed short.", -2000)
        self.assertEqual({event["kind"] for event in events(worked, thought_better, *ends, entry("cron", "ordinary", 90), self.anew)}, {"started", "service_failed", "cable_out"})

    def test_nobody_says_that_a_service_runs_again_who_has_not_seen_it(self) -> None:
        """The server was started anew, and nothing tells whether that has helped."""
        failed = service("mytool.service: Failed with result 'exit-code'.", -3000, unit="mytool.service")
        runs = service("Started mytool.service - My tool.", 210, 6, "mytool.service") | {"_BOOT_ID": "b2"}
        found = events(failed, self.goodbye, self.anew)
        self.assertEqual([(event["kind"], event["level"], event["over"], event["ended"]) for event in found], [("started", "info", False, None), ("service_failed", "warn", False, None)])
        self.assertEqual(events(failed, self.goodbye, self.anew, hours=1, now=NOW + 86400), [])
        self.assertEqual([(event["kind"], event["ended"]) for event in events(failed, self.goodbye, self.anew, runs)], [("started", None), ("service_failed", START + 210)])
        self.assertEqual([(event["level"], event["over"]) for event in events(failed, now=NOW + 86400, hours=1)], [("bad", False)])  # Without a new start it stands still.

    def test_a_service_that_waits_for_another_one(self) -> None:
        found = events(service("munge.service: Failed with result 'exit-code'.", unit="munge.service"), service("Dependency failed for Slurm node daemon.", 0.1), service("Dependency failed for Remote File Systems.", 0.1, unit="remote-fs.target"))
        self.assertEqual(sorted(event["facts"]["service"] for event in found), ["munge", "slurmd"])
        begin = "Dec 24 20:00:00 node01 systemd[1]: "  # A file has only the description.
        found = written(begin + "munge.service: Failed with result 'exit-code'.", begin + "Dependency failed for Slurm node daemon.").tell(NOW, 24)["events"]
        self.assertEqual(sorted(event["facts"]["service"] for event in found), ["munge", "slurmd"])

    def test_which_services_failed(self) -> None:
        book = Book("master")
        lines = service("slurmd.service: Failed with result 'exit-code'."), service("home.mount: Failed with result 'timeout'.", 1, unit="home.mount"), service("Started Something Else.", 2, 6, "other.service")
        book.add([from_journal(line, "master") for line in lines], NOW)
        self.assertEqual(book.failing(), ["slurmd.service", "home.mount"])
        written("Dec 24 20:00:00 node01 systemd[1]: munge.service: Failed with result 'exit-code'.", book=book)
        self.assertEqual(book.failing(), ["slurmd.service", "home.mount"])  # The journal knows nothing about another server.

    def test_a_long_name_is_cut_only_for_the_page(self) -> None:
        name = r"mnt-a\x2dlong\x2dname\x2dof\x2da\x2dproject\x2dthat\x2dnobody\x2dshortens"
        units = [f"{name}{number}.mount" for number in (1, 2)]
        lines = [service(f"{unit}: Failed with result 'exit-code'.", unit=unit) for unit in units]
        book = Book("master")
        book.add([from_journal(line, "master") for line in lines], NOW)
        self.assertEqual(book.failing(), units)
        self.assertEqual([len(event["facts"]["service"]) for event in book.tell(NOW, 24)["events"]], [64, 64])
        event, = events(*lines[:1], service(f"Mounted {units[0]} - /mnt/x.", 60, 6, units[0]))
        self.assertEqual(event["ended"], START + 60)

    def test_in_a_file_the_name_of_the_service_stands_in_the_line_before(self) -> None:
        begin = "Dec 24 20:00:0{} node01 systemd[1]: "
        lines = [begin.format(0) + "slurmd.service: Failed with result 'exit-code'.", begin.format(1) + "Failed to start Slurm node daemon."]
        found = written(*lines).tell(NOW, 24)["events"]
        self.assertEqual([(event["host"], event["facts"], event["over"]) for event in found], [("node01", {"service": "slurmd", "name": "Slurm node daemon", "why": "exit"}, False)])
        self.assertTrue(written(*lines, begin.format(9) + "Started Slurm node daemon.").tell(NOW, 24)["events"][0]["over"])

    def test_in_a_file_only_the_description_says_that_a_service_runs_again(self) -> None:
        """systemd of Rocky Linux 8 and 9 writes "Started My tool." and not which service that is."""
        def over(*lines: str, usual: dict[str, str] | None = None) -> list[tuple[str, bool]]:
            book = Book("master")
            book.usual_names |= usual or {}
            begin = "Dec 24 20:00:00 node01 systemd[1]: "  # All of it can happen in the same second.
            return [(event["facts"]["service"], event["over"]) for event in written(*(begin + line for line in lines), book=book).tell(NOW + 5 * 86400, 168)["events"]]

        killed, runs = "mytool.service: Failed with result 'signal'.", "Started My tool."
        self.assertEqual(over("slurmd.service: Failed with result 'signal'.", "Started Slurm node daemon."), [("slurmd", True)])  # Every cluster has this one.
        self.assertEqual(over(killed, runs), [("mytool", False)])
        self.assertEqual(over(killed, runs, usual={"My tool": "mytool.service"}), [("mytool", True)])
        self.assertEqual(over("mytool.service: Succeeded.", "Stopped My tool.", killed, runs), [("mytool", True)])
        self.assertEqual(over("mytool.service: Main process exited, code=exited, status=143/n/a", "mytool.service: Failed with result 'exit-code'.", "Stopped My tool.", "Starting My tool...", runs), [("mytool", True)])
        self.assertEqual(over(killed, "Started Another tool."), [("mytool", False)])


class LastWordsTests(unittest.TestCase):
    """slurmd was started before munged."""

    failure = [
        entry("systemd", "slurmd.service: Main process exited, code=exited, status=1/FAILURE", 102, 5, UNIT="slurmd.service"),
        entry("systemd", "slurmd.service: Failed with result 'exit-code'.", 102.1, 4, UNIT="slurmd.service"), entry("systemd", "Failed to start slurmd.service - Slurm node daemon.", 102.2, 3, UNIT="slurmd.service"),
    ]

    @staticmethod
    def said(text: str, at: float, program: str = "slurmd", unit: str = "slurmd.service") -> dict[str, object]:
        return entry(program, text, at, 3, _SYSTEMD_UNIT=unit)

    def test_what_a_service_said_before_it_failed_tells_the_reason(self) -> None:
        words = ["error: Munge encode failed: Failed to access \"/run/munge/munge.socket.2\": No such file or directory (Did you start munged?)", "error: Failed to create MUNGE Credential", "error: slurmd initialization failed"]
        said = [self.said(text, at) for text, at in zip(words, (99, 101, 102.21))]
        event, = events(*said, *self.failure)
        self.assertEqual((event["kind"], event["count"], event["facts"]), ("service_failed", 1, {"service": "slurmd", "name": "Slurm node daemon", "why": "exit"}))
        self.assertEqual([line["text"] for line in event["lines"][:1] + event["lines"][4:]], words[::-1])
        book = Book("master")
        for part in (self.failure, said):  # The newest lines are read first.
            book.add([from_journal(item, "master") for item in part], NOW)
        self.assertEqual(book.tell(NOW, 24)["events"], [event])

    def test_a_service_that_is_started_again_tells_its_reason_as_well(self) -> None:
        reason = "error: cannot find the address of the controller"
        again = entry("systemd", "slurmd.service: Scheduled restart job, restart counter is at 1.", 107, UNIT="slurmd.service")
        event, = events(self.said(reason, 101), *self.failure, again)
        self.assertEqual((event["kind"], event["over"], event["lines"][-1]["text"]), ("service_failed", True, reason))
        once_more = [service("slurmd.service: Failed with result 'exit-code'.", 200), service("slurmd.service: Scheduled restart job, restart counter is at 2.", 205, 6)]
        event, = events(self.said(reason, 101), *self.failure, again, *once_more)
        self.assertEqual((event["kind"], event["facts"]["times"], event["lines"][-1]["text"]), ("service_restarts", 2, reason))

    def test_other_errors_stay_what_they_are(self) -> None:
        found = events(self.said("error: something else", 100 - 121), self.said("error: something else", 101, "slurmctld", "slurmctld.service"), self.said("error: something else", 104),
                       self.said("error: something else", 101, "app", "session-3.scope"), entry("slurmd", "error: something else", 101, 3, _UID="1000", _COMM="logger"), *self.failure)
        self.assertEqual(sorted((event["kind"], event["facts"].get("program", ""), event["count"]) for event in found),
                         [("other_error", "app", 1), ("other_error", "logger", 1), ("other_error", "slurmctld", 1), ("other_error", "slurmd", 2), ("service_failed", "", 1)])
        after, failure = events(self.said("error: something else", 101), self.said("error: something else", 104), *self.failure)
        self.assertEqual((after["kind"], after["count"], len(after["lines"]), len(failure["lines"])), ("other_error", 1, 1, 4))

    def test_in_a_file_the_name_of_the_program_has_to_do(self) -> None:
        event, = written("Dec 24 19:00:00 node01 slurmd[812]: error: slurmd initialization failed", "Dec 24 19:00:01 node01 systemd[1]: slurmd.service: Failed with result 'exit-code'.").tell(NOW, 24)["events"]
        self.assertEqual((event["kind"], event["host"], len(event["lines"])), ("service_failed", "node01", 2))


class PlaceTests(unittest.TestCase):
    """Cables, storage and nodes: what lasts until something says that it is over."""

    def test_a_cable_that_was_out(self) -> None:
        down, up = "mlx5_core 0000:5e:00.0 ens1f0np0: Link down", "mlx5_core 0000:5e:00.0 ens1f0np0: Link up"
        found = events(entry("kernel", down), entry("kernel", up, 240))
        self.assertEqual([(event["level"], event["over"], event["ended"], event["facts"]["times"]) for event in found], [("warn", True, START + 240, 1)])
        flaps = [entry("kernel", text, place * 60) for place, text in enumerate((down, up) * 6)]
        self.assertEqual([(event["level"], event["over"], event["facts"]["times"]) for event in events(*flaps, now=START + 900)], [("bad", False, 6)])
        self.assertEqual([(event["level"], event["over"]) for event in events(*flaps)], [("warn", True)])

    def test_a_cable_that_was_never_there(self) -> None:
        boot = entry("kernel", "Linux version 5.14.0-427.el9.x86_64", 0, 5)
        self.assertEqual([event["kind"] for event in events(boot, entry("kernel", "tg3 0000:02:00.0 eno2: Link is down", 20))], ["started"])
        self.assertEqual([event["kind"] for event in events(boot, entry("kernel", "IPv6: ADDRCONF(NETDEV_UP): eno2: link is not ready", 20))], ["started"])
        worked = entry("kernel", "IPv6: ADDRCONF(NETDEV_CHANGE): eno2: link becomes ready", 25)
        self.assertEqual([event["kind"] for event in events(boot, worked, entry("kernel", "IPv6: ADDRCONF(NETDEV_UP): eno2: link is not ready", 60))], ["cable_out", "started"])

    def test_a_cable_that_is_pulled_out_of_the_card(self) -> None:
        """The driver tells it by the place of the card. That it is plugged in again does not say yet that somebody answers at its other end."""
        module, link = "mlx5_core 0000:5e:00.0: Port module event: module 0, Cable ", "mlx5_core 0000:5e:00.0 ens1f0np0: Link "
        pulled, plugged = entry("kernel", module + "unplugged"), entry("kernel", module + "plugged", 60)
        self.assertEqual([(event["facts"]["card"], event["over"], event["ended"]) for event in events(pulled, plugged)], [("0000:5e:00.0", True, START + 60)])
        named = [entry("kernel", link + "up", -600), entry("kernel", link + "down", 0.1), pulled]
        self.assertEqual([(event["facts"], event["over"]) for event in events(*named, plugged)], [({"card": "ens1f0np0", "times": 1}, False)])
        self.assertEqual([(event["facts"], event["ended"]) for event in events(*named, plugged, entry("kernel", link + "up", 62))], [({"card": "ens1f0np0", "times": 1}, START + 62)])

    def test_a_cable_of_which_nobody_says_that_it_is_in_again(self) -> None:
        """A new start of the server may have helped, or not."""
        worked, down = entry("kernel", "tg3 0000:02:00.0 eno1: Link is up at 1000 Mbps, full duplex", -5000), entry("kernel", "tg3 0000:02:00.0 eno1: Link is down")
        anew = entry("kernel", "Linux version 5.14.0-427.el9.x86_64", 200, 5, _BOOT_ID="b2")
        self.assertEqual([(event["kind"], event["level"], event["over"]) for event in events(worked, down, anew)], [("started", "info", False), ("cable_out", "warn", False)])
        self.assertEqual([event["kind"] for event in events(worked, down, now=NOW + 86400, hours=1)], ["cable_out"])
        self.assertEqual(events(worked, down, anew, now=NOW + 86400, hours=1), [])

    def test_one_cable_told_by_the_card_and_by_the_bond_is_out_once(self) -> None:
        found = events(entry("kernel", "ixgbe 0000:01:00.0 eno1: NIC Link is Down"), entry("kernel", "bond0: (slave eno1): link status definitely down, disabling slave", 0.1))
        self.assertEqual([(event["facts"], event["count"]) for event in found], [({"card": "eno1", "times": 1}, 1)])

    def test_storage_that_answers_again(self) -> None:
        silent = entry("kernel", "nfs: server nas01 not responding, still trying", 0, 5)
        self.assertEqual([(event["level"], event["over"]) for event in events(silent)], [("bad", False)])
        self.assertEqual([(event["level"], event["ended"]) for event in events(silent, entry("kernel", "nfs: server nas01 OK", 50))], [("warn", START + 50)])
        lustre = [entry("kernel", f"Lustre: {OST}: Connection to scratch-OST0001 (at 10.0.0.21@tcp) was lost; in progress operations using this service will wait for recovery to complete", 0, 4),
                  entry("kernel", f"LustreError: 11-0: {OST}: operation ost_connect to node 10.0.0.21@tcp failed: rc = -114", 1, 3), entry("kernel", f"Lustre: {OST}: Connection restored to  (at 10.0.0.21@tcp)", 90)]
        self.assertEqual([(event["count"], event["ended"], event["facts"]) for event in events(*lustre)], [(1, START + 90, {"server": "scratch-OST0001"})])

    def test_storage_that_does_not_say_when_it_answers_again(self) -> None:
        """A program that does not wait gets a mistake. Nobody knows whether the next one gets an answer."""
        once = [entry("kernel", "nfs: server nas01 not responding, timed out", at, 5) for at in range(0, 7200, 2400)]
        self.assertEqual([(event["level"], event["over"]) for event in events(once[0], now=START + 3000)], [("bad", False)])
        self.assertEqual([(event["level"], event["over"]) for event in events(once[0])], [("warn", False)])
        self.assertEqual(events(once[0], hours=1), [])
        self.assertEqual([(event["level"], event["over"], event["count"]) for event in events(*once)], [("bad", False, 3)])

    def test_storage_that_says_no_is_there(self) -> None:
        """No space for this user, a full disk, no permission, a file that is gone, a server that is busy."""
        for number in (122, 28, 13, 116, 16):
            answer = entry("kernel", f"LustreError: 11-0: {OST}: operation ost_write to node 10.0.0.21@tcp failed: rc = -{number}", 0, 3)
            self.assertNotIn("storage_silent", [event["kind"] for event in events(answer)])
            self.assertEqual(events(answer, now=NOW + 5 * 86400, hours=1), [])

    def test_storage_that_was_taken_away_while_it_was_silent(self) -> None:
        """Then nobody waits for it any more. When it is mounted again, it has answered."""
        lost = entry("kernel", f"Lustre: {OST}: Connection to scratch-OST0001 (at 10.0.0.21@tcp) was lost; in progress operations using this service will wait for recovery to complete", 0, 4)
        unmounted, mounted = entry("kernel", "Lustre: Unmounted scratch-client", 600, 4), entry("kernel", "Lustre: Mounted scratch-client", 1200, 4)
        later = {"now": NOW + 2 * 86400, "hours": 1}
        self.assertEqual([(event["level"], event["over"]) for event in events(lost, **later)], [("bad", False)])
        self.assertEqual([(event["level"], event["over"]) for event in events(lost, entry("kernel", "Lustre: Unmounted home-client", 600, 4), entry("kernel", "Lustre: Mounted home-client", 1200, 4), **later)], [("bad", False)])
        self.assertEqual([(event["level"], event["over"]) for event in events(lost, unmounted)], [("warn", False)])
        self.assertEqual([(event["level"], event["ended"]) for event in events(lost, unmounted, mounted)], [("warn", START + 1200)])
        self.assertEqual((events(lost, unmounted, **later), events(lost, unmounted, mounted, **later)), ([], []))

    def test_a_way_to_the_storage_that_is_lost_and_found(self) -> None:
        def path(text: str, at: float) -> dict[str, object]:
            return entry("kernel", f"device-mapper: multipath: 253:3: {text}", at, 4)

        lost, back = [path("Failing path 8:16.", 0), path("Failing path 8:32.", 1)], [path("Reinstating path 8:16.", 60), path("Reinstating path 8:32.", 90)]
        none = entry("multipathd", "mpatha: remaining active paths: 0", 2, 5)
        for lines, expected in ((lost, ("warn", None)), ([*lost, back[0]], ("warn", None)), ([*lost, *back], ("warn", START + 90)), ([*lost, none], ("bad", None)),
                                ([*lost, none, entry("multipathd", "mpatha: remaining active paths: 1", 60, 5), *back], ("warn", START + 90))):
            event, = events(*lines)
            self.assertEqual((event["kind"], event["count"], (event["level"], event["ended"])), ("path_lost", 2, expected))

    def test_the_server_for_the_accounts(self) -> None:
        silent = entry("sssd_be", "Backend is offline", 0)
        for lines, expected in (([silent], ("warn", False)), ([silent, entry("sssd_be", "Backend is online", 60)], ("info", True)), ([silent, entry("sssd_be", "Backend is online", 3000)], ("warn", True))):
            event, = events(*lines)
            self.assertEqual((event["kind"], event["level"], event["over"]), ("accounts_silent", *expected))
        for name in ("be[example.com]", "sssd[be[example.com]]"):
            self.assertEqual([event["kind"] for event in events(entry(name, "Backend is offline", _UID="990", _COMM="sssd_be", _EXE="/usr/libexec/sssd/sssd_be"))], ["accounts_silent"])
        self.assertEqual([event["kind"] for event in written("Dec 24 20:00:00 node01 sssd[be[example.com]][812]: Backend is offline").tell(NOW, 24)["events"]], ["accounts_silent"])

    def test_clients_that_the_storage_gave_up(self) -> None:
        dead = [entry("kernel", f"Lustre: scratch-OST0001: haven't heard from client 5f1c (at 10.0.0.{number}@o2ib) in 227 seconds. I think it's dead, and I am evicting it.", number, 4) for number in range(12)]
        event, = events(*dead)
        self.assertEqual((event["level"], event["count"], event["facts"]["client_count"], len(event["facts"]["clients"])), ("info", 12, 12, 10))
        stuck = entry("kernel", "LustreError: 4242:0:(ldlm_lockd.c:257:expired_lock_main()) ### lock callback timer expired after 102s: evicting client at 10.0.0.12@o2ib  ns: x", 60, 3)
        self.assertEqual([event["level"] for event in events(*dead, stuck)], ["warn"])

    def test_a_node_that_gets_work_again(self) -> None:
        out = entry("slurmctld", "error: Setting node node03 state to INVAL with reason:Low RealMemory (reported:120000 < 100.00% of configured:128000)", 0, 3)
        same = entry("slurmctld", "error: Node node03 has low real_memory size (120000 / 128000) < 100.00%", 0.01, 3)
        for text, over in (("Node node03 now responding", False), ("node_did_resp: node node03 returned to service", True), ("update_node: node node03 state set to IDLE", True), ("node_did_resp: node node04 returned to service", False)):
            with self.subTest(text):
                event, = events(out, same, entry("slurmctld", text, 60))
                self.assertEqual((event["kind"], event["count"], event["over"]), ("node_out", 1, over))

    def test_nodes_with_another_setting(self) -> None:
        event, = events(*(entry("slurmctld", f"error: Node node{number:02} appears to have a different slurm.conf than the slurmctld.", number, 3) for number in (3, 1, 2, 1)))
        self.assertEqual((event["kind"], event["count"], event["facts"]), ("conf_differs", 4, {"nodes": ["node01", "node02", "node03"], "node_count": 3}))

    def test_slurm_that_finds_its_accounts_again(self) -> None:
        away, back = entry("slurmctld", "error: Sending PersistInit msg: Connection refused", 0, 3), entry("slurmctld", "accounting_storage/slurmdbd: clusteracct_storage_p_register_ctld: Registering slurmctld at port 6817 with slurmdbd", 60)
        self.assertEqual([(event["kind"], event["over"]) for event in events(away, back)], [("slurm_apart", True)])

    def test_the_lines_after_a_signature_that_does_not_fit(self) -> None:
        texts = ["error: Munge decode failed: Expired credential", "auth/munge: _print_cred: ENCODED: Thu Dec 24 09:00:00 2026", "auth/munge: _print_cred: DECODED: Thu Dec 24 10:00:00 2026", "error: Check for out of sync clocks",
                 "error: slurm_unpack_received_msg: [[node03]:51234] auth_g_verify: REQUEST_PING has authentication error: Unspecified error", "error: slurm_unpack_received_msg: Protocol authentication error"]
        event, = events(*(entry("slurmctld", text, place * 0.001, 3) for place, text in enumerate(texts)))
        self.assertEqual((event["kind"], event["count"], event["facts"]), ("trust_lost", 1, {"what": "clock"}))

    def test_nodes_that_fell_silent_together(self) -> None:
        silent = [entry("slurmctld", "error: Nodes node[02-05] not responding", at, 3) for at in range(0, 1500, 300)]
        found = events(*silent)
        self.assertEqual([(event["level"], event["topic"], event["count"], event["facts"]) for event in found], [("bad", "jobs", 5, {"nodes": ["node02", "node03", "node04", "node05"], "node_count": 4})])
        back = [entry("slurmctld", f"Node node0{number} now responding", 1500 + number) for number in range(2, 6)]
        self.assertEqual([(event["facts"], event["over"]) for event in events(*silent, *back[:3])], [({"nodes": ["node05"], "node_count": 1}, False)])
        found = events(*silent, *back)
        self.assertEqual([(event["facts"]["node_count"], event["ended"], event["level"]) for event in found], [(4, START + 1505, "warn")])
        self.assertEqual({event["id"] for event in found}, {event["id"] for event in events(*silent)})

    def test_many_nodes(self) -> None:
        found = events(entry("slurmctld", "error: Nodes node[001-120,130] not responding", 0, 3))
        self.assertEqual((len(found[0]["facts"]["nodes"]), found[0]["facts"]["node_count"]), (10, 121))
        far = "error: Nodes " + ",".join(f"node{number:03d}" for number in range(1, 400, 2)) + " not responding"
        self.assertEqual(events(entry("slurmctld", far, 0, 3))[0]["facts"]["node_count"], 200)


class BootTests(unittest.TestCase):
    first = entry("kernel", "Linux version 5.14.0-427.el9.x86_64", 1888, 5, _BOOT_ID="b2")
    everyday = [entry("CROND", "(root) CMD (run-parts /etc/cron.hourly)", -60), entry("run-parts", "(/etc/cron.hourly) finished 0anacron", 0, 5)]

    def test_a_server_that_went_off_without_a_word(self) -> None:
        found = events(*self.everyday, self.first, whole=("b1",))
        self.assertEqual([(event["kind"], event["level"], event["facts"], event["first"]) for event in found], [("crashed", "bad", {"off": 1888}, START + 1888)])
        self.assertEqual([line["source"] for line in found[0]["lines"]], ["kernel", "run-parts", "CROND"])
        self.assertEqual(events(*self.everyday, self.first, whole=("b1",), now=NOW + 86400, hours=168)[0]["level"], "warn")

    def test_nobody_says_so_who_has_not_read_the_end(self) -> None:
        self.assertEqual([event["kind"] for event in events(*self.everyday, self.first)], ["started"])

    def test_a_server_that_was_switched_off(self) -> None:
        for program, text in (
            ("systemd-logind", "System is rebooting."), ("systemd-logind", "The system will power off now!"), ("systemd-logind", "Power key pressed short."), ("systemd", "Shutting down."), ("systemd", "Reached target Shutdown."),
            ("systemd", "Reached target Power-Off."), ("systemd", "Reached target System Power Off."), ("systemd", "Reached target System Reboot."), ("systemd", "Reached target reboot.target - System Reboot."), ("systemd", "Starting Reboot..."),
            ("systemd", "Finished systemd-poweroff.service - System Power Off."), ("systemd", "Reached target kexec.target - Reboot via kexec."), ("systemd-shutdown", "Sending SIGTERM to remaining processes..."),
            ("systemd-journald", "Received SIGTERM from PID 1 (systemd-shutdow)."), ("systemd-journald", "Journal stopped"), ("shutdown", "shutting down for system reboot"), ("kernel", "reboot: Restarting system"),
        ):
            with self.subTest(text):
                self.assertEqual([event["kind"] for event in events(*self.everyday, entry(program, text, 10), self.first, whole=("b1",))], ["started"])

    def test_words_that_are_no_goodbye(self) -> None:
        """Most of them come at every start or whenever somebody signs out. A server that goes off soon after that has still crashed."""
        for program, text, more in (
            ("mail", "please reboot", {}), ("systemd", "Starting Update UTMP about System Boot/Shutdown...", {}), ("systemd", "Finished systemd-update-utmp.service - Record System Boot/Shutdown in UTMP.", {}),
            ("systemd", "Started Restore /run/initramfs on shutdown.", {}), ("systemd", "Reached target Shutdown.", {"_PID": "4242", "_UID": "1000", "USER_UNIT": "shutdown.target"}), ("systemd-journald", "Journal stopped", {}),
            ("systemd-logind", "Watching system buttons on /dev/input/event1 (Power Button)", {}), ("kernel", "x86/reboot: Dell PowerEdge series board detected. Selecting PCI-method for reboots.", {}), ("kernel", "Rebooting in 10 seconds..", {}),
            ("systemd-logind", "System is rebooting.", {"_UID": "1000", "_COMM": "logger", "_EXE": "/usr/bin/logger"}),
        ):
            with self.subTest(text):
                last = entry("cron", "ordinary", 60)
                self.assertEqual([event["kind"] for event in events(*self.everyday, entry(program, text, 10, **more), last, self.first, whole=("b1",))], ["crashed"])

    def test_a_goodbye_of_which_nothing_came_hides_nothing(self) -> None:
        """Somebody touched the button. An hour later the power went."""
        pressed, failed = entry("systemd-logind", "Power key pressed short.", -3600), entry("systemd", "slurmd.service: Failed with result 'signal'.", -3500, 4, UNIT="slurmd.service")
        self.assertEqual([event["kind"] for event in events(pressed, failed, *self.everyday, self.first, whole=("b1",))], ["crashed", "service_failed"])

    def test_the_goodbye_can_stand_long_before_the_end(self) -> None:
        """A service that does not want to stop holds the server up, and every step on the way is written down."""
        steps = [entry("systemd-logind", "The system will reboot now!", 0, 5), entry("systemd", "Stopped target Login Prompts.", 5), entry("systemd", "Reached target Shutdown.", 890), entry("systemd", "Stopped target Swaps.", 1700)]
        failed = entry("systemd", "slurmd.service: Failed with result 'timeout'.", 880, 4, UNIT="slurmd.service")
        self.assertEqual([event["kind"] for event in events(*steps, failed, self.first, whole=("b1",))], ["started"])

    def test_the_end_may_be_told_without_its_last_lines(self) -> None:
        """A journal on a disk of its own is closed before the end. When the goodbye was read, that is enough, and without the last lines nobody says that there was none."""
        book = Book("master")
        lines = [from_journal(item, "master") for item in (*self.everyday, entry("systemd-logind", "The system will reboot now!", 10, 5), entry("systemd", "Stopped target Swaps.", 12), self.first)]
        book.ended([line for line in lines if line.source == "systemd-logind"], whole=False)
        book.ended([line for line in lines if line.boot == "b1" and line.source != "systemd-logind"])
        book.add(lines[-1:], NOW)
        self.assertEqual([event["kind"] for event in book.tell(NOW, 24)["events"]], ["started"])
        book.ended([happened.Line(NOW, "master", "x", "a line that nobody can put anywhere")])

    def test_the_last_lines_may_be_read_twice(self) -> None:
        """Once to see how it ended, and once because they are warnings."""
        found = events(*self.everyday, entry("app", "a warning", 5, 4), self.first, whole=("b1",))
        crashed = next(event for event in found if event["kind"] == "crashed")
        self.assertEqual([line["text"] for line in crashed["lines"]], ["Linux version 5.14.0-427.el9.x86_64", "a warning", "(/etc/cron.hourly) finished 0anacron", "(root) CMD (run-parts /etc/cron.hourly)"])

    def test_what_the_files_know_of_the_time_before_the_journal_began(self) -> None:
        """Rocky Linux keeps its journal in memory, so it begins with the last start. What was before stands in /var/log/messages."""
        def kinds(*before: str) -> list[str]:
            book = Book("master")
            journal = [from_journal(self.first, "master"), from_journal(entry("systemd", "Started Slurm node daemon.", 1900, UNIT="slurmd.service", _BOOT_ID="b2"), "master")]
            book.add(journal, NOW)
            lines = ["Dec 24 19:00:01 master systemd[1]: Started Session 12 of User alice.", *(f"Dec 24 19:00:0{place + 2} master {text}" for place, text in enumerate(before))]
            return [event["kind"] for event in written(*lines, book=book).tell(NOW, 24)["events"]]

        self.assertEqual(kinds(), ["crashed"])
        self.assertEqual(kinds("systemd-logind[900]: System is powering down.", "rsyslogd[901]: [origin software=\"rsyslogd\" swVersion=\"8.2310.0\"] exiting on signal 15."), ["started"])
        self.assertEqual(kinds("rsyslogd[901]: [origin software=\"rsyslogd\" swVersion=\"8.2310.0\"] exiting on signal 15."), ["started"])

    def test_the_first_lines_that_are_kept_are_no_start(self) -> None:
        self.assertEqual(events(*self.everyday), [])

    def test_another_server_that_went_off_without_a_word(self) -> None:
        def lines(minutes: int, *last: str) -> list[str]:
            return ["Dec 24 20:00:01 node01 systemd[1]: Started Session 12 of User alice.", *(f"Dec 24 20:00:09 node01 {text}" for text in last),
                    f"Dec 24 20:{minutes:02d}:00 node01 kernel: Linux version 4.18.0-553.el8_10.x86_64", f"Dec 24 20:{minutes:02d}:00 node01 kernel: Command line: ro quiet"]

        self.assertEqual([(event["kind"], event["host"], event["facts"]) for event in written(*lines(5)).tell(NOW, 24)["events"]], [("crashed", "node01", {"off": 299})])
        self.assertEqual([event["kind"] for event in written(*lines(5, "systemd-logind[900]: The system will reboot now!")).tell(NOW, 24)["events"]], ["started"])
        # So long without a line, its goodbye may have been lost with the network.
        late = [line.replace("Dec 24 20:0", "Dec 24 12:0") if "session" in line.lower() else line for line in lines(5)]
        self.assertEqual([event["kind"] for event in written(*late).tell(NOW, 24)["events"]], ["started"])

    def test_the_same_start_in_two_files_is_one(self) -> None:
        line = "Dec 24 20:00:00 node01 kernel: Linux version 6.8.0-45-generic (buildd@builder)"
        self.assertEqual([event["kind"] for event in written(line, line).tell(NOW, 24)["events"]], ["started"])


class FileTests(unittest.TestCase):
    def test_both_forms_of_time(self) -> None:
        seoul = ZoneInfo("Asia/Seoul")
        expected = datetime(2026, 12, 24, 15, 8, 23, tzinfo=seoul).timestamp()
        self.assertEqual(file_time("Dec 24 15:08:23 node01 sshd[123]: hello", seoul, NOW), (expected, "node01", "sshd[123]: hello"))
        self.assertEqual(file_time("2026-12-24T15:08:23.500000+09:00 node01 sshd[123]: hello", timezone.utc, NOW), (expected + 0.5, "node01", "sshd[123]: hello"))
        self.assertEqual(file_time("2026-12-24T06:08:23Z node01 sshd[123]: hello", seoul, NOW), (expected, "node01", "sshd[123]: hello"))
        for text in ("\tat Main.main(Main.java:3)", "", "Xyz 24 15:08:23 node01 x", "Feb 30 15:08:23 node01 x: y", "2026-13-24T15:08:23+09:00 node01 x: y"):
            self.assertIsNone(file_time(text, seoul, NOW))

    def test_a_time_without_a_year_is_the_newest_that_has_passed(self) -> None:
        def year(text: str, now: datetime) -> int:
            return datetime.fromtimestamp(file_time(f"{text} node01 x: y", timezone.utc, now.timestamp())[0], timezone.utc).year

        new_year = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        self.assertEqual([year("Jan  1 10:00:00", new_year), year("Dec 31 23:59:59", new_year), year("Jan  3 09:00:00", new_year), year("Jan 20 09:00:00", new_year)], [2027, 2026, 2027, 2026])
        self.assertEqual(year("Feb 29 10:00:00", new_year), 2024)

    def test_lines_of_other_servers(self) -> None:
        lines = [
            f"Dec 24 20:00:00 oss01.example.com kernel: [12345.678901] blk_update_request: I/O error, dev sdc, {SECTOR}", f"Dec 24 20:00:01 oss01 kernel: critical medium error, dev sdc, {SECTOR}",
            f"2026-12-24T20:00:05.123456+09:00 node01 sshd[900]: message repeated 5 times: [ Failed password for root from {A} port 51234 ssh2]", "Dec 24 20:00:06 node02 slurmd[77]: error: Unable to register: Unable to contact slurm controller (connect failure)",
            "Dec 24 20:00:07 node02 myapp[78]: nothing special, 0 errors",
        ]
        found = {event["host"]: event for event in written(*lines).tell(NOW, 24)["events"]}
        self.assertEqual({host: (event["kind"], event["count"]) for host, event in found.items()}, {"oss01": ("disk_error", 2), "node01": ("login_refused", 5), "node02": ("slurm_apart", 1)})
        self.assertEqual((found["oss01"]["facts"], found["node02"]["topic"]), ({"disk": "sdc", "what": "read"}, "jobs"))

    def test_signs_that_rsyslog_cannot_write(self) -> None:
        line = from_file(NOW, "node01", "firewalld[9]: ERROR: first#012second#011x #033[31mred#033[0m issue #7")
        self.assertEqual((line.text, line.priority, line.process), ("ERROR: first\nsecond\tx red issue #7", 3, "9"))
        self.assertEqual(from_file(NOW, "node01", "no program here").source, "?")

    def test_a_clock_in_the_future_does_not_push_anything_out(self) -> None:
        book = written("2099-01-01T00:00:00+00:00 node09 kernel: Out of memory: Killed process 1 (x) total-vm:1kB", f"Dec 24 20:00:00 oss01 kernel: I/O error, dev sdc, {SECTOR}")
        answer = book.tell(NOW, 24)
        self.assertEqual({event["host"]: event["last"] <= NOW for event in answer["events"]}, {"node09": True, "oss01": True})


class JournalTests(unittest.TestCase):
    def test_a_message_that_is_no_text(self) -> None:
        self.assertEqual(from_journal(entry("x", "") | {"MESSAGE": list("Größe\n".encode("latin-1"))}, "master").text, "Gr\ufffd\ufffde")
        self.assertEqual(from_journal(entry("x", "") | {"MESSAGE": list("Größe".encode())}, "master").text, "Größe")
        self.assertEqual(from_journal(entry("x", "") | {"MESSAGE": ["one", "two"]}, "master").text, "one\ntwo")
        self.assertEqual(from_journal(entry("x", "half of a sign: \ud83d."), "master").text, "half of a sign: .")
        for message in (None, "", [], "\x00\x01"):
            self.assertIsNone(from_journal(entry("x", "") | {"MESSAGE": message}, "master"))
        self.assertIsNone(from_journal({"MESSAGE": "without a time"}, "master"))

    def test_lines_without_a_name(self) -> None:
        self.assertEqual(from_journal({"__REALTIME_TIMESTAMP": "1", "MESSAGE": "x", "_COMM": "tool"}, "master").source, "tool")
        self.assertEqual(from_journal({"__REALTIME_TIMESTAMP": "1", "MESSAGE": "x", "PRIORITY": "x"}, "master").source, "?")
        self.assertEqual(from_journal({"__REALTIME_TIMESTAMP": "1", "MESSAGE": "x", "_TRANSPORT": "kernel"}, "master").source, "kernel")

    def test_the_systemd_of_a_container_does_not_speak_for_the_server(self) -> None:
        """It writes through the kernel, as the one of the server does, but only until the journal is there."""
        def early(text: str, at: float, **more: str) -> dict[str, object]:
            return entry("systemd", text, at, 4, _TRANSPORT="kernel", _PID="", SYSLOG_PID="1", **more)

        begins, failed = entry("systemd-journald", "Journal started", 10, _TRANSPORT="driver"), "dbus.service: Failed with result 'exit-code'."
        self.assertEqual([event["kind"] for event in events(early(failed, 9.98), begins)], ["service_failed"])
        self.assertEqual(events(begins, early(failed, 3600)), [])
        self.assertEqual([(event["kind"], event["facts"]["program"]) for event in events(begins, early("Error: the disk of the container is gone", 3600))], [("other_error", "systemd")])
        # The kernel of WSL hands out its old lines once more at every start.
        self.assertEqual(events(early(failed, 9.98, _SOURCE_MONOTONIC_TIMESTAMP="5000000", __MONOTONIC_TIMESTAMP="7205000000"), begins), [])

    def test_a_container_speaks_only_for_itself(self) -> None:
        """It can have an sshd of its own. And docker calls everything an error that a program writes on its second way out."""
        def kinds(text: str) -> list[tuple]:
            return [(event["kind"], event["facts"]["program"]) for event in events(entry("0a1b2c3d4e5f", text, 0, 3, CONTAINER_NAME="sshd", _COMM="dockerd", _EXE="/usr/bin/dockerd"))]

        self.assertEqual(kinds("10.0.0.5 - - [24/Dec/2026:19:00:00 +0900] \"GET / HTTP/1.1\" 200 612"), [])
        self.assertEqual(kinds(f"Failed password for root from {A} port 51234 ssh2"), [])
        self.assertEqual(kinds("ERROR: the database does not answer"), [("other_error", "sshd")])


def windows(provider: str, number: int, text: str, *values: str, level: int = 2, at: float = 0) -> dict[str, object]:
    return {"Time": (START + at) * 1000, "Id": number, "Level": level, "ProviderName": provider, "Message": text, "Values": list(values)}


class WindowsTests(unittest.TestCase):
    def tell(self, *rows: dict[str, object], now: float = NOW) -> list[tuple]:
        book = Book("winserver")
        book.add([line for row in rows if (line := from_windows(row, "winserver"))], now)
        return [(event["kind"], event["level"], event["facts"]) for event in book.tell(now, 24)["events"]]

    def test_the_numbers_say_what_it_is_in_every_language(self) -> None:
        security, manager = "Microsoft-Windows-Security-Auditing", "Service Control Manager"
        refused = ["S-1-0-0", "-", "-", "0x0", "S-1-0-0", "admin", "", "0xc000006d", "%%2313", "0xc0000064", "3", "NtLmSsp ", "NTLM", "-", "-", "-", "0", "0x0", "-", A, "51234"]
        for row, expected in (
            (windows(security, 4625, "계정을 로그온하지 못했습니다.", *refused, level=0), ("login_refused", "info", {"from": A, "users": ["admin"], "user_count": 1})),
            (windows(security, 4720, "A user account was created.", "dave", "WINSERVER", level=0), ("account_changed", "info", {"user": "dave", "what": "made"})),
            (windows(security, 4726, "A user account was deleted.", "dave", "WINSERVER", level=0), ("account_changed", "info", {"user": "dave", "what": "removed"})),
            (windows(manager, 7000, "The Print Spooler service failed to start", "Print Spooler", "%%1053"), ("service_failed", "bad", {"service": "Print Spooler", "name": "Print Spooler"})),
            (windows(manager, 7034, "The Print Spooler service terminated unexpectedly.", "Print Spooler", "1"), ("service_failed", "bad", {"service": "Print Spooler", "name": "Print Spooler", "why": "crash"})),
            (windows("disk", 7, "The device, \\Device\\Harddisk1\\DR1, has a bad block.", "\\Device\\Harddisk1\\DR1"), ("disk_error", "bad", {"disk": "Harddisk1", "what": "read"})),
            (windows("disk", 153, "The IO operation at logical block address 0x1 for Disk 1 (PDO name: \\Device\\Harddisk1\\DR1) was retried.", level=3), ("disk_error", "bad", {"disk": "Harddisk1", "what": "timeout"})),
            (windows("Application Error", 1000, "Faulting application name: python.exe, version: 3.11", "python.exe", "3.11.9"), ("program_crashed", "warn", {"program": "python.exe"})),
            (windows(".NET Runtime", 1026, "Application: My.App.exe", "Application: My.App.exe\nCoreCLR Version: 8.0"), ("program_crashed", "warn", {"program": "My.App.exe"})),
            (windows("Microsoft-Windows-WHEA-Logger", 17, "A corrected hardware error has occurred.", level=3), ("device_error", "warn", {"corrected": True})),
            (windows("Microsoft-Windows-WHEA-Logger", 47, "A corrected hardware error has occurred.", level=3), ("memory_error", "warn", {"corrected": True})),
            (windows("Schannel", 36874, "A TLS 1.2 connection request was received\nand refused."), ("other_error", "warn", {"program": "Schannel", "text": "36874: A TLS 1.2 connection request was received"})),
        ):
            with self.subTest(row["Id"]):
                self.assertEqual(self.tell(row), [expected])

    def test_a_service_that_windows_starts_again(self) -> None:
        """It says after how long it is going to do so."""
        rows = [windows("Service Control Manager", 7031, "The Print Spooler service terminated unexpectedly.", "Print Spooler", str(time), "60000", "1", "Restart the service", at=at) for time, at in ((1, 0), (2, 600))]
        facts = {"service": "Print Spooler", "name": "Print Spooler", "why": "crash"}
        self.assertEqual(self.tell(rows[0], now=START + 30), [("service_failed", "bad", facts)])
        self.assertEqual(self.tell(rows[0], now=START + 90), [("service_failed", "warn", facts)])
        self.assertEqual(self.tell(*rows, now=START + 700), [("service_restarts", "warn", {"service": "Print Spooler", "times": 2})])

    def test_an_ordinary_line_of_a_program_is_no_crash(self) -> None:
        """What a program for .NET writes into its log gets the number 1000 as well."""
        row = windows(".NET Runtime", 1000, "Category: Example.Worker.Settings\nEventId: 15\n\nThe setting 'colour' is missing; the default is used.\n", "Category: Example.Worker.Settings\nEventId: 15", level=3)
        self.assertEqual(self.tell(row), [("other_warning", "info", {"program": ".NET Runtime", "text": "1000: Category: Example.Worker.Settings"})])

    def test_a_computer_that_went_off_without_a_word(self) -> None:
        start = windows("Microsoft-Windows-Kernel-General", 12, "The operating system started", level=4)
        self.assertEqual(self.tell(start), [("started", "info", {})])
        rows = start, windows("Microsoft-Windows-Kernel-Power", 41, "The system has rebooted without cleanly shutting down first.", level=1, at=3), windows("EventLog", 6008, "The previous system shutdown was unexpected.", at=20)
        self.assertEqual(self.tell(*rows), [("crashed", "bad", {})])

    def test_a_long_message_is_cut_with_its_number(self) -> None:
        line = from_windows(windows("Application Error", 1000, "x" * 5000), "winserver")
        self.assertEqual((line.text[:8], len(line.text)), ("1000: xx", 2000))

    def test_what_microsoft_calls_harmless(self) -> None:
        self.assertEqual(self.tell(windows("Microsoft-Windows-DistributedCOM", 10016, "The application-specific permission settings do not grant Local Activation permission", level=3)), [])


class AnswerTests(unittest.TestCase):
    problem = {"key": "node.down:node02", "kind": "node.down", "place": "node02", "title": "node02 꺼짐", "detail": "Slurm 상태 DOWN*, 사유: Not responding", "since": START, "ended": None}

    def test_the_whole_answer(self) -> None:
        answer = tell(entry("sshd", f"Failed password for root from {A} port 51234 ssh2", _PID="900"), entry("kernel", f"I/O error, dev sdb, {SECTOR}", 60, 3), entry("cron", "ordinary", 90))
        self.assertEqual(set(answer), {"events", "left_out", "strip", "ordinary", "harmless"})
        self.assertEqual([event["kind"] for event in answer["events"]], ["disk_error", "login_refused"])
        self.assertEqual(answer["events"][1], {
            "id": f"login_refused:master:{A}", "kind": "login_refused", "level": "info", "topic": "security", "host": "master", "facts": {"from": A, "users": ["root"], "user_count": 1}, "count": 1, "first": START, "last": START,
            "over": False, "ended": None, "lines": [{"time": START, "source": "sshd", "text": f"Failed password for root from {A} port 51234 ssh2"}],
        })
        self.assertEqual(answer["ordinary"]["lines"][0], {"time": START + 90, "host": "master", "source": "cron", "text": "ordinary", "priority": 6})

    def test_the_strip(self) -> None:
        strip = tell(entry("sshd", f"Failed password for root from {A} port 51234 ssh2"), entry("sshd", f"Failed password for root from {A} port 51235 ssh2", 5), entry("kernel", f"I/O error, dev sdb, {SECTOR}", 7199, 3))["strip"]
        self.assertEqual((len(strip), strip[44], strip[47], sum(map(sum, strip))), (48, [0, 0, 1], [1, 0, 0], 2))

    def test_only_the_asked_time_counts(self) -> None:
        lines = [entry("kernel", f"I/O error, dev sdb, {SECTOR}", at, 3) for at in (0, 3000, 5000, 7000)]
        self.assertEqual([(event["count"], event["first"]) for event in events(*lines, hours=1)], [(2, START + 5000)])
        self.assertEqual(events(*lines, hours=1, now=NOW + 86400), [])

    def test_what_d_aquila_noticed_itself(self) -> None:
        found = events(problems=(self.problem,))
        self.assertEqual({name: found[0][name] for name in ("kind", "level", "topic", "host", "first", "last", "over", "ended", "lines")},
                         {"kind": "problem", "level": "bad", "topic": "jobs", "host": "node02", "first": START, "last": START, "over": False, "ended": None, "lines": []})
        self.assertEqual(found[0]["facts"], {"title": "node02 꺼짐", "detail": "Slurm 상태 DOWN*, 사유: Not responding"})
        for kind, place, title, host, topic in (("disk.full", "/scratch OST", "/scratch 일부 디스크(OST) 95% 사용", "master", "storage"), ("storage.down", "oss01", "oss01 저장소 서버 응답 없음", "oss01", "storage"), ("storage.down", "/scratch", "/scratch 연결 끊김", "master", "storage"),
                                                ("target.down", "10.0.0.5", "node05 수집 중단", "node05", "service"), ("target.down", "10.0.0.5", "10.0.0.5 수집 중단", "10.0.0.5", "service"), ("gpu.hot", "gpu01", "gpu01 GPU 91°C", "gpu01", "hardware"), ("slurm.down", "slurm", "Slurm 응답 없음", "master", "jobs"),
                                                ("part.failed", "gpu01:fan:Fan 3A weak", "첫째 GPU 서버 부품 이상 징후: Fan 3A", "gpu01", "hardware"), ("cluster.silent", "c1", "둘째 클러스터 소식 끊김", "master", "network"), ("cluster.problem", "c1:node.down:node05", "둘째 클러스터 · node05 꺼짐", "master", "service")):
            found = events(problems=({**self.problem, "key": f"{kind}:{place}", "kind": kind, "place": place, "title": title},))
            self.assertEqual((found[0]["host"], found[0]["topic"]), (host, topic))

    def test_a_broken_disk_is_told_with_its_server(self) -> None:
        for place, title, host in (("oss01/inside:3", "oss01 3번 디스크 고장", "oss01"), ("oss01/inside:3 weak", "저장 서버 1 (oss01) 3번 디스크 이상 징후", "oss01"), ("storage1/0:12", "storage1 12번 디스크 고장", "storage1"),
                                   ("5000c500a1b2c3d4:7", "oss01 ME484 (2) 7번 디스크 고장", "oss01"), ("5000c500a1b2c3d4:7", "위쪽 선반 (oss01 ME484) 7번 디스크 고장", "oss01"), ("5000c500a1b2c3d4:7", "위쪽 선반 (oss01) 7번 디스크 고장", "oss01")):
            event, = events(problems=({**self.problem, "kind": "disk.failed", "place": place, "title": title},))
            self.assertEqual((event["host"], event["topic"], event["facts"]["title"]), (host, "hardware", title))

    def test_a_problem_is_seen_in_the_strip_as_long_as_it_lasts(self) -> None:
        self.assertEqual([place for place, piece in enumerate(tell(problems=(self.problem,))["strip"]) if piece[0]], [44, 45, 46, 47])
        over = {**self.problem, "ended": START + 100}
        self.assertEqual([(event["level"], event["over"], event["ended"]) for event in events(problems=(over,))], [("warn", True, START + 100)])
        self.assertEqual([place for place, piece in enumerate(tell(problems=(over,))["strip"]) if piece[1]], [44])
        self.assertEqual(events(problems=(over,), hours=1), [])
        self.assertEqual(len(events(problems=(self.problem,), hours=1)), 1)
        calm = {**self.problem, "calm": True}  # Somebody paused it.
        self.assertEqual([(event["level"], event["over"]) for event in events(problems=(calm,))], [("warn", False)])

    def test_the_same_from_two_sides_is_told_once(self) -> None:
        silent = entry("slurmctld", "error: Nodes node02 not responding", 30, 3)
        self.assertEqual([event["kind"] for event in events(silent, problems=(self.problem,))], ["problem"])
        self.assertEqual(sorted(event["kind"] for event in events(entry("slurmctld", "error: Nodes node[02-03] not responding", 30, 3), problems=(self.problem,))), ["node_silent", "problem"])
        self.assertEqual(sorted(event["kind"] for event in events(silent, problems=({**self.problem, "since": START - 50000, "ended": START - 40000},))), ["node_silent", "problem"])
        lost = entry("kernel", f"Lustre: {OST}: Connection to scratch-OST0001 (at 10.0.0.21@tcp) was lost; in progress operations using this service will wait for recovery to complete", 30, 4)
        for disks in ("scratch-OST0001, scratch-OST0002", "scratch-OST0000, scratch-OST0001", f"{', '.join(f'scratch-OST{number:04x}' for number in range(2, 8))} 외 4개"):
            storage = {**self.problem, "kind": "storage.down", "place": "oss01", "title": "oss01 저장소 서버 응답 없음", "detail": f"{disks}에 연결되지 않습니다."}
            self.assertEqual([event["kind"] for event in events(lost, problems=(storage,))], ["problem"])
        for disks in ("scratch-OST0002, scratch-OST00010", "home-OST0001"):
            self.assertEqual(len(events(lost, problems=({**storage, "detail": f"{disks}에 연결되지 않습니다."},))), 2)

    def test_an_old_problem_does_not_hide_a_new_one(self) -> None:
        """node02 was silent on Monday, and D-aquila noticed it. Today it comes and goes."""
        monday = {**self.problem, "since": NOW - 3 * 86400, "ended": NOW - 3 * 86400 + 3600}
        on_monday = entry("slurmctld", "error: Nodes node02 not responding", 7200 - 3 * 86400 + 30, 3)
        today = [entry("slurmctld", text, at * 300 + part * 60, 3) for at in range(21) for part, text in enumerate(("error: Nodes node02 not responding", "Node node02 now responding"))][:-1]
        for hours in (24, 168):
            found = {event["kind"]: event for event in events(on_monday, *today, hours=hours, problems=(monday,))}
            self.assertEqual((found["node_silent"]["level"], found["node_silent"]["over"], found["node_silent"]["count"], found["node_silent"]["first"]), ("bad", False, 21, START))
            self.assertEqual("problem" in found, hours == 168)

    def test_an_outage_of_this_morning_does_not_hide_the_one_of_now(self) -> None:
        silent, answers = "nfs: server nas01 not responding, still trying", "nfs: server nas01 OK"
        lines = [entry("kernel", text, 7200 - ago, 5) for text, ago in ((silent, 27360), (answers, 26280), (silent, 200))]
        morning = {**self.problem, "kind": "storage.down", "place": "nas01", "title": "nas01 저장소 서버 응답 없음", "detail": "", "since": NOW - 27300, "ended": NOW - 26270}
        self.assertEqual([(event["kind"], event["level"], event["over"], event["count"]) for event in events(*lines, problems=(morning,))], [("storage_silent", "bad", False, 1), ("problem", "warn", True, 1)])

    def test_a_name_in_the_reason_of_another_problem_hides_nothing(self) -> None:
        """Whoever takes a node away can write a reason, and name other nodes in it."""
        other = {**self.problem, "key": "node.down:node03", "place": "node03", "title": "node03 꺼짐", "detail": "Slurm 상태 DOWN, 사유: same power supply as node02"}
        self.assertEqual([event["kind"] for event in events(entry("slurmctld", "error: Nodes node02 not responding", 30, 3), problems=(other,))], ["node_silent", "problem"])

    def test_the_important_ones_stay(self) -> None:
        many = [entry("sshd", f"Failed password for root from 192.0.2.{place} port 1 ssh2" if place < 256 else f"Accepted publickey for user{place} from 10.0.0.5 port 1 ssh2: RSA x", place, _PID=str(place)) for place in range(400)]
        answer = tell(entry("kernel", f"I/O error, dev sdb, {SECTOR}", -7200, 3), *many)
        self.assertEqual((len(answer["events"]), answer["left_out"], answer["events"][-1]["kind"]), (300, 101, "disk_error"))
        self.assertEqual([event["last"] for event in answer["events"]], sorted((event["last"] for event in answer["events"]), reverse=True))

    def test_a_flood_stays_small_and_keeps_its_number(self) -> None:
        book = Book("master")
        for part in range(30):
            book.add([from_journal(entry("sshd", f"Failed password for root from {A} port 1 ssh2", part * 100 + place / 20, _PID=str(part * 2000 + place)), "master") for place in range(2000)], NOW)
        thing = book.things["login_refused"]["master", A]
        self.assertLessEqual((len(thing.marks), len(thing.lines)), (happened.MOST_MARKS, 20))
        self.assertEqual(book.tell(NOW, 24)["events"][0]["count"], 60000)
        book.add([from_journal(entry("sshd", f"Failed password for root from 10.{place // 250}.0.{place % 250} port 1 ssh2", place / 10, _PID=str(place)), "master") for place in range(5000)], NOW)
        self.assertEqual((len(book.things["login_refused"]), len(book.tell(NOW, 24)["events"]), book.tell(NOW, 24)["left_out"]), (300, 300, 4701))

    def test_after_a_week_it_is_forgotten(self) -> None:
        book = Book("master")
        book.add([from_journal(entry("kernel", f"I/O error, dev sdb, {SECTOR}", 0, 3), "master")], NOW)
        book.add([], NOW + 8 * 86400)
        self.assertEqual((book.things["disk_error"], book.boots), ({}, {}))

    def test_lines_that_come_later_find_their_place(self) -> None:
        book = Book("master")
        for at in (100, 0, 50):
            book.add([from_journal(entry("kernel", f"I/O error, dev sdb, {SECTOR}", at, 3), "master")], NOW)
        event = book.tell(NOW, 24)["events"][0]
        self.assertEqual((event["count"], event["first"], event["last"], [line["time"] for line in event["lines"]]), (3, START, START + 100, [START + 100, START + 50, START]))

    def test_a_line_that_was_read_twice_is_shown_once(self) -> None:
        book = Book("master")
        for _ in range(2):
            book.add([from_journal(entry("app", "a warning", 5, 4), "master"), from_journal(entry("app", "ordinary", 6), "master")], NOW)
        answer = book.tell(NOW, 24)
        self.assertEqual(([line["text"] for line in answer["ordinary"]["lines"]], len(answer["events"][0]["lines"])), (["ordinary", "a warning"], 1))

    def test_every_pattern_for_the_journal_can_be_read(self) -> None:
        for pattern in (happened.WORTH, happened.WORTH_OF_SLURM, happened.LET_IN, happened.TURNED_DOWN, happened.ACCOUNTS, happened.wrong_passwords_from([A, "2001:db8::5"])):
            re.compile(pattern)
            self.assertNotEqual(pattern, pattern.lower())  # journalctl takes a pattern without capital letters as one that does not care.


if __name__ == "__main__":
    unittest.main()
