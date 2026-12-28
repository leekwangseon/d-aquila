#!/usr/bin/env python3
"""Puts the copy that D-aquila makes of itself every night into another place as well, such as the share of another server.

A timer on the server starts this every hour (d-aquila-copy.timer), so the container needs no way to write there. The other
place may be away, and whoever touches it then waits without an end. So a second program does that, and this one gives up after
a while, writes down why, and leaves. D-aquila reads the note and tells people.

Nothing is changed there but what this program has put there itself. It runs with Python 3.6, as on Rocky Linux 8.

It runs as root, and D-aquila does not get further than its own folder (generated). So nothing that lies in there says where
root puts a file: the timer names the other place, and what this program remembers lies in a folder that only root can open.
A copy comes out of generated/ as an open file, and no link is followed on the way to it. In the other place the folder is
opened once, and everything happens in what was opened, whatever somebody exchanges on the way there meanwhile.
"""

import errno
import fcntl
import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time

NOTE = "copy-away.json"  # In generated/, for the page. In the folder of root the same, and only that one counts.
LOCK = "copy-away.lock"
FOLDER = os.O_RDONLY | os.O_DIRECTORY
MARK = ".d-aquila-copies"  # Lies in the other place. Without it the share is not there, and the files would fill the disk of this server.
MARK_SAYS = "D-aquila puts copies of itself here. Do not delete this file: without it no more copies come.\n"
NIGHT = re.compile(r"d-aquila-\d{8}-\d{6}-night\.tar\.gz")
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


def fresh(name, there):
    """A new file for root alone in a folder that is open. Where many may write, somebody could have put a link in its place."""
    try:
        os.unlink(name, dir_fd=there)
    except FileNotFoundError:
        pass
    return os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=there)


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


def is_there(name, there):
    try:
        os.stat(name, dir_fd=there, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def is_marked(there):
    try:
        return stat.S_ISREG(os.stat(MARK, dir_fd=there, follow_symlinks=False).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def own_names(names, identity):
    """Those that this D-aquila gave its copies. Nobody else's file is ever deleted."""
    own = re.compile(r"[A-Za-z0-9._-]{1,99}-" + re.escape(identity) + r"-d-aquila-\d{8}-\d{6}-night\.tar\.gz")
    return [one for one in names if isinstance(one, str) and own.fullmatch(one)]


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
    there = os.open(folder, FOLDER)
    try:
        part = job["id"] + ".part"
        handle = fresh(part, there)
        try:
            write_all(handle, b"D-aquila")
            os.fsync(handle)
        finally:
            os.close(handle)
            os.unlink(part, dir_fd=there)
        if job.get("mark") and not is_there(MARK, there):
            handle = fresh(MARK, there)
            try:
                write_all(handle, MARK_SAYS.encode())
            finally:
                os.close(handle)
    finally:
        os.close(there)
    return {"trouble": "", "same_disk": same_disk}


def put(job):
    there = os.open(job["folder"], FOLDER)
    try:
        return put_into(there, job)
    finally:
        os.close(there)


def put_into(there, job):
    """job["source"] is the open file of the copy."""
    name, kept, part = job["name"], own_names(job["kept"], job["id"]), job["id"] + ".part"
    if not is_marked(there):
        return {"trouble": "away"}
    if job["new"] and is_there(name, there):
        return {"trouble": "taken"}
    read, left = hashlib.sha256(), os.fstat(job["source"]).st_size  # What somebody writes behind it now does not belong to it.
    handle = fresh(part, there)
    try:
        while left > 0:
            piece = os.read(job["source"], min(PIECE, left))
            if not piece:
                break
            left -= len(piece)
            read.update(piece)
            write_all(handle, piece)
        whole = sum_of(handle) == read.hexdigest()
        os.close(handle)
        handle = None
        if not whole:
            os.unlink(part, dir_fd=there)
            return {"trouble": "wrong"}
        os.rename(part, name, src_dir_fd=there, dst_dir_fd=there)
    except OSError:
        if handle is not None:
            os.close(handle)
        if is_there(part, there):
            os.unlink(part, dir_fd=there)
        raise
    # Only what this D-aquila has written there itself, and noted down. The names of those that never arrived are noted as well.
    kept = sorted({one for one in kept if is_there(one, there)} | {name}, key=lambda one: one.rsplit("d-aquila-", 1)[-1])
    for one in kept[:-KEEP]:
        if one == name:  # The clock of this server went back.
            continue
        try:
            os.unlink(one, dir_fd=there)
        except FileNotFoundError:
            pass
        except OSError:
            continue  # Next time.
        kept.remove(one)
    return {"trouble": "", "kept": kept, "size": os.stat(name, dir_fd=there, follow_symlinks=False).st_size}


def ours(job):
    """Whether this program has put its mark into a folder. It does that only where an administrator named one."""
    folder = os.path.realpath(job["folder"])
    if os.path.join(folder, "").startswith(os.path.join(os.path.realpath(job["own"]), "")):
        return {"trouble": "inside"}
    there = os.open(folder, FOLDER)
    try:
        return {"trouble": "" if is_marked(there) else "away"}
    finally:
        os.close(there)


def there():
    job = json.load(sys.stdin)
    try:
        said = {"look": look, "put": put, "ours": ours}[job["do"]](job)
    except OSError as exc:
        said = reason(exc)
    print(json.dumps(said))


# --- the program that never touches it -----------------------------------------------------------------------------------------


def ask(job, limit, lock=None):
    """Let the other program do it. One that hangs is left behind: no signal ends it while its disk does not answer."""
    child = subprocess.Popen(
        [sys.executable, "-I", os.path.abspath(__file__), "there"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/",
        pass_fds=[one for one in (lock, job.get("source")) if one is not None],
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


def of_root(generated):
    """The folder beside the installation that only root can open."""
    return os.environ.get("D_AQUILA_ROOT_DIR") or os.path.dirname(os.path.abspath(generated)) + "-root"


def read_note(folder):
    try:
        with open(os.open(os.path.join(folder, NOTE), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8") as stream:
            note = json.loads(stream.read(PIECE))
        return note if isinstance(note, dict) and isinstance(note.get("folder"), str) and re.fullmatch("[0-9a-f]{6}", str(note.get("id"))) else {}
    except (OSError, ValueError):
        return {}


def write_down(folder, note):
    """In a file of its own that then takes the place of the old one. What lies there is never written to, whatever it is."""
    place = os.open(folder, FOLDER)
    fresh_name = ".copy-away-" + os.urandom(6).hex()
    try:
        with open(fresh(fresh_name, place), "w", encoding="utf-8") as stream:
            json.dump(note, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(fresh_name, NOTE, src_dir_fd=place, dst_dir_fd=place)
    except BaseException:
        if is_there(fresh_name, place):
            os.unlink(fresh_name, dir_fd=place)
        raise
    finally:
        os.close(place)


def write_note(generated, note):
    """The whole of it for the page as well: a version before this one, which somebody may go back to, goes on with that."""
    os.makedirs(of_root(generated), mode=0o700, exist_ok=True)
    write_down(of_root(generated), note)
    try:
        write_down(generated, note)
    except OSError as exc:
        print("The page of D-aquila does not get to know about the copies: %s" % exc, file=sys.stderr)


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def known_about(generated, folder):
    """What this program remembers about the copies in a folder. A version before this one had its only note in generated/, where D-aquila can change
    it. No more of that is believed than can do harm to nobody: names that only this program gives, and numbers."""
    note, theirs = read_note(of_root(generated)), read_note(generated)
    note = note if note.get("folder") == folder else {}
    if theirs.get("folder") != folder or note.get("id", theirs["id"]) != theirs["id"]:
        return note
    kept = own_names(theirs["kept"], theirs["id"]) if isinstance(theirs.get("kept"), list) else []
    if note:  # The version of before may have run again for some nights.
        return dict(note, kept=note["kept"] + [one for one in kept if one not in note["kept"]])
    note = {"folder": folder, "id": theirs["id"], "kept": kept, "trouble": "", "why": "", "failed": [], "failing": 0}
    note.update((key, theirs[key]) for key in ("since", "looked") if is_number(theirs.get(key)))
    note["same_disk"] = theirs["same_disk"] if isinstance(theirs.get("same_disk"), bool) else None
    last = theirs["last"] if isinstance(theirs.get("last"), dict) else {}
    if NIGHT.fullmatch(str(last.get("copy"))) and own_names([last.get("name")], note["id"]) and is_number(last.get("time")) and is_number(last.get("size")):
        note["last"] = {key: last[key] for key in ("copy", "name", "time", "size")}
    return note


def where(generated):
    """The folder that was named to the installer. Of a version before this one only the note for the page may know it. That is believed where this
    program has left its mark, because it does so only where an administrator wanted the copies."""
    note = read_note(of_root(generated))
    if not note:
        note = read_note(generated)
        if not note or not note["folder"].isprintable() or ask({"do": "ours", "folder": note["folder"], "own": os.path.dirname(os.path.abspath(generated))}, LOOK_LIMIT)["trouble"]:
            return ""
    return note["folder"]


def change_note(generated, note, **more):
    """Somebody may have named another place, or none, while this program waited for the old one. Then what it knows is worth nothing any more."""
    now = read_note(of_root(generated))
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


def newest(names, now):
    """The last nightly copy. One from a night when the clock was wrong may bear a day that is still to come, and would be the last one until then."""
    nights = sorted(one for one in names if NIGHT.fullmatch(one))
    end = time.strftime("d-aquila-%Y%m%d-%H%M%S", time.localtime(now + 86400))  # The container may count in another time zone.
    return ([one for one in nights if one <= end] or nights or [""])[-1]


class NoCopy(Exception):
    """What lies in the place of a copy is none."""


def opened(generated, now):
    """The name of the last nightly copy, and the copy as an open file. An empty name: there is none yet. generated/ itself is a name of root, but
    everything in there could be a link to somewhere else."""
    name, handles = "", []
    try:
        handles.append(os.open(generated, FOLDER))
        handles.append(os.open("backups", FOLDER | os.O_NOFOLLOW, dir_fd=handles[-1]))
        name = newest(os.listdir(handles[-1]), now)
        if not name:
            return "", None
        source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=handles[-1])
    except FileNotFoundError:
        return "", None
    except OSError as exc:
        raise NoCopy("%s: %s" % (name or "backups", exc.strerror)) from None
    finally:
        for handle in handles:
            os.close(handle)
    if not stat.S_ISREG(os.fstat(source).st_mode):
        os.close(source)
        raise NoCopy("%s is no file" % name)
    return name, source


def one_at_a_time(generated):
    """The program that waits has the lock as well, so one that still hangs since yesterday keeps the next one from starting."""
    os.makedirs(of_root(generated), mode=0o700, exist_ok=True)
    lock = os.open(os.path.join(of_root(generated), LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock)
        return None
    return lock


def copy(generated):
    """What the timer does. It says where the copies go, and that is where the installer has set it up."""
    note = read_note(of_root(generated))
    if not note or plain(os.environ.get("D_AQUILA_COPY_DIR") or note["folder"]) != note["folder"]:
        return "nothing is set up"
    now, lock, source = time.time(), one_at_a_time(generated), None
    try:
        copy_name, source = opened(generated, now)
        return copy_newest(generated, note, lock, now, copy_name, source)
    except NoCopy as exc:
        change_note(generated, note, looked=now, trouble="other", why=str(exc), **failed(note, "", now))
        return "other"
    finally:
        for handle in (source, lock):
            if handle is not None:
                os.close(handle)


def copy_newest(generated, note, lock, now, copy_name, source):
    if lock is None:
        if note.get("trouble") == "silent":
            change_note(generated, note, looked=now, **failed(note, copy_name, now))
        return "the last one still runs"
    change = {"trouble": "", "why": "", "failed": [], "failing": 0}
    if copy_name and copy_name != (note.get("last") or {}).get("copy"):
        name = "%s-%s-%s" % (re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname().split(".")[0]) or "server", note["id"], copy_name)
        kept = [str(one) for one in note.get("kept") or []]
        new = name not in kept
        # Before it goes there. The power may fail between the last byte and the note, and a file that is not noted would lie there for ever.
        if new and not change_note(generated, note, kept=kept + [name]):
            return "the place was changed"
        job = {"do": "put", "folder": note["folder"], "source": source, "name": name, "id": note["id"], "kept": kept, "new": new}
        # A slow way brings a megabyte in a second. Whoever needs longer than that does not answer any more.
        said = ask(job, COPY_LIMIT + os.fstat(source).st_size // 1000000, lock)
        if said["trouble"]:
            change = dict(failed(note, copy_name, now), trouble=said["trouble"], why=said.get("why", ""))
            if said["trouble"] == "taken":
                change["kept"] = kept
        else:
            change.update(kept=said["kept"], last={"copy": copy_name, "name": name, "time": time.time(), "size": said["size"]})
    if not change_note(generated, note, looked=now, **change):
        return "the place was changed"
    return change["trouble"] or "fine"


def plain(folder):
    return folder.rstrip("/") or "/"


def set_up(generated, folder, mark):
    """mark: false only looks whether it would work. What is set up already is left as it is: the place may be away right now."""
    folder = plain(folder)
    known = known_about(generated, folder)
    if mark == "keep" and known:
        write_note(generated, known)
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
            known = known_about(generated, folder) or known  # A copy may have arrived meanwhile.
        else:  # One that hangs at the old place has the lock for as long as it hangs. It does no harm to the new one.
            try:
                os.unlink(os.path.join(of_root(generated), LOCK))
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
        print(where(words[1]))
    else:
        sys.exit("usage: copy-away.py copy GENERATED | look|set|keep GENERATED FOLDER | where GENERATED")


if __name__ == "__main__":
    main(sys.argv[1:])
