#!/usr/bin/env python3
"""Puts the copy that D-aquila makes of itself every night into another place as well, such as the share of another server.

A timer on the server starts this every hour (d-aquila-copy.timer), so the container needs no way to write there. The other
place may be away, and whoever touches it then waits without an end. So a second program does that, and this one gives up after
a while, writes down why, and leaves. D-aquila reads the note and tells people.

Nothing is changed there but what this program has put there itself. It runs with Python 3.6, as on Rocky Linux 8.
"""

import errno
import fcntl
import glob
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time

NOTE = "copy-away.json"
LOCK = ".copy-away.lock"
MARK = ".d-aquila-copies"  # Lies in the other place. Without it the share is not there, and the files would fill the disk of this server.
MARK_SAYS = "D-aquila puts copies of itself here. Do not delete this file: without it no more copies come.\n"
KEEP = 14
PIECE = 1 << 20
LOOK_LIMIT = 30  # In seconds.
COPY_LIMIT = 120
BLOCK = "/sys/dev/block"
MOUNTS = "/proc/self/mountinfo"
# Storage of other servers that is not named by an address such as "server:/folder".
SHARED = {"nfs", "nfs4", "cifs", "smb3", "ceph", "ceph-fuse", "lustre", "beegfs", "beegfs_nodev", "gpfs", "glusterfs", "s3fs"}


# --- the program that may have to wait for ever: everything in here touches the other place -----------------------------------


def reason(exc):
    code = getattr(exc, "errno", None)
    if code in (errno.EACCES, errno.EPERM, errno.EROFS):
        return {"trouble": "refused"}
    if code in (errno.ENOSPC, errno.EDQUOT, errno.EFBIG):
        return {"trouble": "full"}
    if code in (errno.ENOENT, errno.ENOTDIR, errno.ESTALE, errno.ENOTCONN, errno.ENODEV):
        return {"trouble": "away"}
    return {"trouble": "other", "why": (getattr(exc, "strerror", None) or type(exc).__name__)[:200]}


def fresh(path):
    """A new file for root alone. Where many may write, somebody could have put a link in its place."""
    if os.path.lexists(path):
        os.unlink(path)
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)


def sum_of(handle):
    """What really arrived there, not what this server still has in its memory."""
    os.fsync(handle)
    try:
        os.posix_fadvise(handle, 0, 0, os.POSIX_FADV_DONTNEED)
    except OSError:
        pass
    os.lseek(handle, 0, os.SEEK_SET)
    found = hashlib.sha256()
    while True:
        piece = os.read(handle, PIECE)
        if not piece:
            return found.hexdigest()
        found.update(piece)


def write_all(handle, piece):
    while piece:
        piece = piece[os.write(handle, piece):]


def is_there(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def disks_in(where):
    """The disks below one entry of /sys: a partition lies on one, a volume or a RAID on several."""
    below = os.path.join(where, "slaves")
    parts = os.listdir(below) if os.path.isdir(below) else []
    if parts:
        return set().union(*(disks_in(os.path.realpath(os.path.join(below, part))) for part in parts))
    if os.path.exists(os.path.join(where, "partition")):
        return {os.path.basename(os.path.dirname(where))}
    return {os.path.basename(where)} if os.path.isdir(where) and not os.path.isdir(os.path.join(where, "loop")) else set()


def disks_of(device):
    return disks_in(os.path.realpath(os.path.join(BLOCK, "%d:%d" % (os.major(device), os.minor(device)))))


def lies_on(folder):
    """The disks of this server below a folder, none of them for storage of another server, and None where nobody can tell."""
    found = disks_of(os.stat(folder).st_dev)
    if found:
        return found
    place, kind, source = "", "", ""
    try:
        with open(MOUNTS, encoding="utf-8", errors="surrogateescape") as lines:
            for words in map(str.split, lines):
                point = re.sub(r"\\([0-7]{3})", lambda code: chr(int(code.group(1), 8)), words[4])
                if len(point) >= len(place) and os.path.join(os.path.realpath(folder), "").startswith(os.path.join(point, "")):
                    rest = words.index("-", 6) + 1
                    place, kind, source = point, words[rest].split(".")[-1], words[rest + 1]
        if kind in SHARED or re.match(r"//|[^/]*:", source):
            return set()
        return disks_of(os.stat(source).st_rdev) or None if source.startswith("/dev/") else None  # btrfs does not say its disk by itself.
    except (OSError, ValueError, IndexError):
        return None


def on_one_disk(folder, own):
    """Whether one broken disk takes both. Two volumes on one disk are two file systems all the same. None: nobody can tell."""
    if os.stat(folder).st_dev == os.stat(own).st_dev:
        return True
    first, second = lies_on(folder), lies_on(own)
    if set() in (first, second):
        return False
    return None if first is None or second is None else bool(first & second)


def look(job):
    """Whether copies can go there."""
    folder, own = os.path.realpath(job["folder"]), os.path.realpath(job["own"])
    if not os.path.isdir(folder):
        return {"trouble": "missing"}
    if os.path.join(folder, "").startswith(os.path.join(own, "")):
        return {"trouble": "inside"}  # An update would delete them.
    while not os.path.exists(own):
        own = os.path.dirname(own)
    same_disk = on_one_disk(folder, own)
    if job.get("was_elsewhere") and same_disk:
        return {"trouble": "away"}
    part = os.path.join(folder, job["id"] + ".part")
    handle = fresh(part)
    try:
        write_all(handle, b"D-aquila")
        os.fsync(handle)
    finally:
        os.close(handle)
        os.unlink(part)
    if job.get("mark") and not os.path.lexists(os.path.join(folder, MARK)):
        handle = fresh(os.path.join(folder, MARK))
        try:
            write_all(handle, MARK_SAYS.encode())
        finally:
            os.close(handle)
    return {"trouble": "", "same_disk": same_disk}


def put(job):
    folder, name, kept = job["folder"], job["name"], list(job["kept"])
    if not os.path.isfile(os.path.join(folder, MARK)):
        return {"trouble": "away"}
    target, part = os.path.join(folder, name), os.path.join(folder, job["id"] + ".part")
    if job["new"] and is_there(target):
        return {"trouble": "taken"}
    read = hashlib.sha256()
    handle = fresh(part)
    try:
        with open(job["source"], "rb") as source:
            while True:
                piece = source.read(PIECE)
                if not piece:
                    break
                read.update(piece)
                write_all(handle, piece)
        whole = sum_of(handle) == read.hexdigest()
        os.close(handle)
        handle = None
        if not whole:
            os.unlink(part)
            return {"trouble": "wrong"}
        os.rename(part, target)
    except OSError:
        if handle is not None:
            os.close(handle)
        if os.path.lexists(part):
            os.unlink(part)
        raise
    # Only what this D-aquila has written there itself, and noted down. The names of those that never arrived are noted as well.
    own = re.compile(r"[A-Za-z0-9._-]+-" + re.escape(job["id"]) + r"-d-aquila-\d{8}-\d{6}-night\.tar\.gz")
    kept = sorted({one for one in kept if own.fullmatch(one) and is_there(os.path.join(folder, one))} | {name}, key=lambda one: one.rsplit("d-aquila-", 1)[-1])
    for one in kept[:-KEEP]:
        if one == name:  # The clock of this server went back.
            continue
        try:
            os.unlink(os.path.join(folder, one))
        except FileNotFoundError:
            pass
        except OSError:
            continue  # Next time.
        kept.remove(one)
    return {"trouble": "", "kept": kept, "size": os.path.getsize(target)}


def there():
    job = json.load(sys.stdin)
    try:
        said = {"look": look, "put": put}[job["do"]](job)
    except OSError as exc:
        said = reason(exc)
    print(json.dumps(said))


# --- the program that never touches it -----------------------------------------------------------------------------------------


def ask(job, limit, lock=None):
    """Let the other program do it. One that hangs is left behind: no signal ends it while its disk does not answer."""
    child = subprocess.Popen(
        [sys.executable, "-I", os.path.abspath(__file__), "there"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/",
        pass_fds=() if lock is None else (lock,),
    )
    try:
        said = child.communicate(json.dumps(job).encode(), timeout=limit)[0]
    except subprocess.TimeoutExpired:
        child.kill()
        try:
            child.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return {"trouble": "silent"}
    try:
        return json.loads(said.decode())
    except ValueError:
        return {"trouble": "ended"}


def read_note(generated):
    try:
        with open(os.path.join(generated, NOTE), encoding="utf-8") as stream:
            note = json.load(stream)
        return note if isinstance(note, dict) and isinstance(note.get("folder"), str) and re.fullmatch("[0-9a-f]{6}", str(note.get("id"))) else {}
    except (OSError, ValueError):
        return {}


def write_note(generated, note):
    handle, path = tempfile.mkstemp(prefix=".copy-away-", dir=generated)  # mkstemp makes it for root alone.
    try:
        with open(handle, "w", encoding="utf-8") as stream:
            json.dump(note, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(path, os.path.join(generated, NOTE))
    except BaseException:
        os.unlink(path)
        raise


def change_note(generated, note, **more):
    """Somebody may have named another place, or none, while this program waited for the old one. Then what it knows is worth nothing any more."""
    now = read_note(generated)
    if (now.get("folder"), now.get("id")) != (note["folder"], note["id"]):
        return False
    write_note(generated, dict(now, **more))
    return True


def failed(note, copy, now):
    """Which copies could not be brought there, and since when. D-aquila tells people when it is two of them, or after two days."""
    since = note.get("failing")
    return {
        "failed": [one for one in note.get("failed") or [] if one != copy][-KEEP:] + [copy],
        "failing": since if isinstance(since, (int, float)) and 0 < since <= now else now,
    }


def newest(generated, now):
    """The last nightly copy. One from a night when the clock was wrong may bear a day that is still to come, and would be the last one until then."""
    nights = sorted(glob.glob(os.path.join(glob.escape(generated), "backups", "d-aquila-*-night.tar.gz")))
    end = time.strftime("d-aquila-%Y%m%d-%H%M%S", time.localtime(now + 86400))  # The container may count in another time zone.
    return ([one for one in nights if os.path.basename(one) <= end] or nights or [""])[-1]


def one_at_a_time(generated):
    """The program that waits has the lock as well, so one that still hangs since yesterday keeps the next one from starting."""
    lock = os.open(os.path.join(generated, LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock)
        return None
    return lock


def copy(generated):
    lock = one_at_a_time(generated)
    try:
        return copy_newest(generated, lock)
    finally:
        if lock is not None:
            os.close(lock)


def copy_newest(generated, lock):
    note, now = read_note(generated), time.time()
    if not note:
        return "nothing is set up"
    source = newest(generated, now)
    copy_name = os.path.basename(source)
    if lock is None:
        if note.get("trouble") == "silent":
            change_note(generated, note, looked=now, **failed(note, copy_name, now))
        return "the last one still runs"
    change = {"trouble": "", "why": "", "failed": [], "failing": 0}
    if copy_name != ((note.get("last") or {}).get("copy") or ""):
        name = "%s-%s-%s" % (re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname().split(".")[0]) or "server", note["id"], copy_name)
        kept = [str(one) for one in note.get("kept") or []]
        new = name not in kept
        # Before it goes there. The power may fail between the last byte and the note, and a file that is not noted would lie there for ever.
        if new and not change_note(generated, note, kept=kept + [name]):
            return "the place was changed"
        job = {"do": "put", "folder": note["folder"], "source": source, "name": name, "id": note["id"], "kept": kept, "new": new}
        # A slow way brings a megabyte in a second. Whoever needs longer than that does not answer any more.
        said = ask(job, COPY_LIMIT + os.path.getsize(source) // 1000000, lock)
        if said["trouble"]:
            change = dict(failed(note, copy_name, now), trouble=said["trouble"], why=said.get("why", ""))
            if said["trouble"] == "taken":
                change["kept"] = kept
        else:
            change.update(kept=said["kept"], last={"copy": copy_name, "name": name, "time": time.time(), "size": said["size"]})
    if not change_note(generated, note, looked=now, **change):
        return "the place was changed"
    return change["trouble"] or "fine"


def set_up(generated, folder, mark):
    """mark: false only looks whether it would work. What is set up already is left as it is: the place may be away right now."""
    folder = folder.rstrip("/") or "/"
    note = read_note(generated)
    known = note if note.get("folder") == folder else {}
    if mark == "keep" and known:
        return "kept"
    own = {"id": known.get("id") or os.urandom(3).hex()}
    said = ask({
        "do": "look", "folder": folder, "own": os.path.dirname(os.path.abspath(generated)), "id": own["id"], "mark": bool(mark), "was_elsewhere": bool(known) and known.get("same_disk") is not True,
    }, LOOK_LIMIT)
    if said["trouble"]:
        return "no %s %s" % (said["trouble"], said.get("why", ""))
    if mark:
        now = time.time()
        if known:
            known = read_note(generated) or known  # A copy may have arrived meanwhile.
        else:  # One that hangs at the old place has the lock for as long as it hangs. It does no harm to the new one.
            try:
                os.unlink(os.path.join(generated, LOCK))
            except FileNotFoundError:
                pass
        fresh_note = {"since": now, "kept": [], "trouble": "", "why": ""}
        fresh_note.update(known)
        fresh_note.update(own, folder=folder, same_disk=said["same_disk"], looked=now)
        write_note(generated, fresh_note)
    return {True: "same-disk", False: "fine"}.get(said["same_disk"], "unknown-disk")


def main(words):
    if words == ["there"]:
        return there()
    if len(words) == 2 and words[0] == "copy":
        print(copy(words[1]))
    elif len(words) == 3 and words[0] in ("look", "set", "keep"):
        said = set_up(words[1], words[2], {"look": "", "set": "set", "keep": "keep"}[words[0]])
        print(said)
        sys.exit(1 if said.startswith("no ") else 0)
    elif len(words) == 2 and words[0] == "where":
        print(read_note(words[1]).get("folder", ""))
    else:
        sys.exit("usage: copy-away.py copy GENERATED | look|set|keep GENERATED FOLDER | where GENERATED")


if __name__ == "__main__":
    main(sys.argv[1:])
