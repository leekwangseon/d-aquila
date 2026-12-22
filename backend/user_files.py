"""Work with files and folders using one Linux user's own permissions.

D-aquila starts this script as a separate process. It switches to the user first
(and into the mounted host file system, when there is one), so the kernel decides
what the user may read or change.

The request arrives as one line of JSON on stdin and the answer leaves as one line
of JSON on stdout. File contents follow that line as plain bytes: on stdin for
"write", on stdout for "send".
"""

import errno
import json
import os
import shutil
import stat
import sys


CHUNK = 1024 * 1024


class Refused(Exception):
    """The request is understood but must not be carried out."""

    def __init__(self, kind, **extra):
        super().__init__(kind)
        self.answer = {"error": kind, **extra}


def become_user(request):
    root = request.get("root")
    if root:
        os.chroot(root)
    os.chdir("/")
    os.umask(0o022)
    if request.get("uid") is not None:
        os.setgroups(request["groups"])
        os.setgid(request["gid"])
        os.setuid(request["uid"])


def incomplete_utf8_tail(data):
    """Return how many bytes at the end belong to a character that is cut in half."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte & 0xC0 == 0x80:
            continue
        length = 4 if byte >= 0xF0 else 3 if byte >= 0xE0 else 2 if byte >= 0xC0 else 1
        return back if length > back else 0
    return 0


def version_of(info):
    """Name one state of a file, to notice when someone else changed it."""
    return f"{info.st_ino}-{info.st_mtime_ns}-{info.st_size}"


def open_regular(path):
    # O_NONBLOCK keeps a named pipe from hanging the request.
    handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    info = os.fstat(handle)
    if not stat.S_ISREG(info.st_mode):
        os.close(handle)
        raise Refused("not_file")
    return handle, info


# --- Reading --------------------------------------------------------------


def read_file(request):
    """Read part of a file that may still be growing, such as job output."""
    limit = request["limit"]
    offset = request["offset"]
    handle, info = open_regular(request["path"])
    try:
        size = info.st_size
        reset = offset > size
        from_end = offset < 0 or reset
        start = max(0, size - limit) if from_end else offset
        data = os.pread(handle, limit, start)
    finally:
        os.close(handle)

    if from_end and start > 0:
        newline = data.find(b"\n")
        if newline >= 0:
            start += newline + 1
            data = data[newline + 1:]
    cut = incomplete_utf8_tail(data)
    if cut:
        data = data[:-cut]
    return {
        "content": data.decode("utf-8", errors="replace"),
        "size": size,
        "start": start,
        "next_offset": start + len(data),
        "reset": reset,
        "binary": b"\0" in data[:4096],
    }


def read_text(request):
    """Read a whole text file for editing. Saving must give back every byte, so odd encodings are refused."""
    path = os.path.realpath(request["path"])
    handle, info = open_regular(path)
    with os.fdopen(handle, "rb") as source:
        if info.st_size > request["limit"]:
            raise Refused("too_big")
        data = source.read(request["limit"] + 1)
    if len(data) > request["limit"]:
        raise Refused("too_big")
    if b"\0" in data:
        raise Refused("not_text")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("not_text") from None
    writable = os.access(path, os.W_OK) and os.access(os.path.dirname(path), os.W_OK | os.X_OK)
    return {"content": content, "size": len(data), "version": version_of(info), "writable": writable}


def send_file(request):
    """Answer with the size, then the bytes."""
    handle, info = open_regular(request["path"])
    with os.fdopen(handle, "rb") as source:
        answer({"size": info.st_size})
        remaining = info.st_size
        while remaining:
            data = source.read(min(CHUNK, remaining))
            if not data:
                break
            sys.stdout.buffer.write(data)
            remaining -= len(data)
    sys.stdout.buffer.flush()


def list_folder(request):
    folder = request["path"]
    rows = []
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.startswith(".") and not request.get("hidden"):
                continue
            try:
                info = entry.stat()
            except OSError:
                continue
            is_folder = stat.S_ISDIR(info.st_mode)
            if not is_folder and not stat.S_ISREG(info.st_mode):
                continue
            row = {"name": entry.name, "folder": is_folder, "size": info.st_size, "modified": info.st_mtime, "link": entry.is_symlink()}
            try:
                entry.name.encode("utf-8")
            except UnicodeEncodeError:
                # A name in an old encoding. It can be shown, but not named in a request.
                row.update(name=os.fsencode(entry.name).decode("utf-8", errors="replace"), odd_name=True)
            rows.append(row)
    rows.sort(key=lambda row: (not row["folder"], row["name"].lower()))
    shown = rows[: request["limit"]]
    return {
        "entries": shown,
        "total": len(rows),
        "writable": os.access(folder, os.W_OK | os.X_OK),
        "read_only": bool(os.statvfs(folder).f_flag & os.ST_RDONLY),
    }


def check_folder(request):
    path = request["path"]
    info = os.stat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise Refused("not_folder")
    if not os.access(path, os.X_OK):
        raise Refused("denied")
    return {"ok": True}


# --- Changing -------------------------------------------------------------


def check_target(request):
    """Return what is at the path now, or None. Refuse when it must not be replaced."""
    path = request["path"]
    try:
        info = os.stat(path)
    except FileNotFoundError:
        if os.path.islink(path):
            raise Refused("not_file") from None
        if request.get("version"):
            raise Refused("changed") from None
        return None
    if not stat.S_ISREG(info.st_mode):
        raise Refused("is_folder" if stat.S_ISDIR(info.st_mode) else "not_file")
    if not request.get("overwrite"):
        raise Refused("exists")
    if request.get("version") and request["version"] != version_of(info):
        raise Refused("changed")
    if not os.access(path, os.W_OK):
        raise Refused("denied")
    return info


def write_file(request):
    """Store the bytes from stdin. The old file stays until all of the new one is on disk."""
    if request.get("parents"):
        folder = os.path.dirname(request["path"])
        try:
            os.makedirs(folder, exist_ok=True)
        except FileExistsError:
            raise Refused("not_folder", path=folder) from None
    current = check_target(request)
    # Through a link, change the file it points to rather than the link.
    path = os.path.realpath(request["path"])
    temporary = os.path.join(os.path.dirname(path), f".d-aquila-{os.urandom(8).hex()}.part")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, "wb") as target:
            remaining = request["size"]
            while remaining:
                data = sys.stdin.buffer.read(min(CHUNK, remaining))
                if not data:
                    raise Refused("incomplete")
                target.write(data)
                remaining -= len(data)
            target.flush()
            if current:
                try:
                    os.fchown(target.fileno(), -1, current.st_gid)
                except OSError:
                    pass
            os.fchmod(target.fileno(), stat.S_IMODE(current.st_mode) & 0o777 if current else 0o644)
            # Some file systems report a full quota only here.
            os.fsync(target.fileno())
            info = os.fstat(target.fileno())
        check_target(request)
        os.rename(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    return {"size": info.st_size, "version": version_of(info), "created": current is None}


def make_folder(request):
    os.mkdir(request["path"])
    return {"ok": True}


def refuse_home(request):
    """Never move or delete the home folder, or a folder that holds it."""
    path = request["path"]
    real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
    home = os.path.realpath(request["home"])
    if path == "/" or home == real or home.startswith(real.rstrip("/") + "/"):
        raise Refused("protected")


def move(request):
    refuse_home(request)
    os.lstat(request["path"])
    if os.path.lexists(request["target"]):
        raise Refused("exists", path=request["target"])
    os.rename(request["path"], request["target"])
    return {"ok": True}


def delete(request):
    refuse_home(request)
    path = request["path"]
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(path)
        return {"ok": True}
    if not request.get("recursive"):
        os.rmdir(path)
        return {"ok": True}
    if not os.access(os.path.dirname(path), os.W_OK | os.X_OK):
        # Without this check the contents would go before the folder itself is refused.
        raise Refused("denied")

    def stop(_function, failed_path, _error):
        raise Refused("partial", path=failed_path)

    shutil.rmtree(path, **{"onexc" if sys.version_info >= (3, 12) else "onerror": stop})
    return {"ok": True}


OPERATIONS = {
    "read": read_file,
    "text": read_text,
    "send": send_file,
    "list": list_folder,
    "check": check_folder,
    "write": write_file,
    "mkdir": make_folder,
    "move": move,
    "delete": delete,
}

ERROR_KINDS = {
    errno.ENOENT: "missing",
    errno.ENOTDIR: "not_folder",
    errno.EISDIR: "is_folder",
    errno.EEXIST: "exists",
    errno.ENOTEMPTY: "not_empty",
    errno.EACCES: "denied",
    errno.EPERM: "denied",
    errno.EROFS: "read_only",
    errno.ENOSPC: "full",
    errno.EDQUOT: "full",
    errno.EXDEV: "other_storage",
    errno.EINVAL: "bad_path",
    errno.ENAMETOOLONG: "bad_path",
}


def answer(result):
    # ASCII output keeps odd file names from breaking the answer.
    sys.stdout.buffer.write(json.dumps(result).encode("ascii") + b"\n")
    sys.stdout.buffer.flush()


def main():
    request = json.loads(sys.stdin.buffer.readline())
    try:
        become_user(request)
        result = OPERATIONS[request["op"]](request)
    except Refused as exc:
        result = exc.answer
    except OSError as exc:
        result = {"error": ERROR_KINDS.get(exc.errno, "failed"), "detail": exc.strerror or str(exc)}
    if result is not None:
        answer(result)


if __name__ == "__main__":
    main()
