"""Read files and folders with one Linux user's own permissions.

D-aquila starts this script as a separate process. It switches to the user first
(and into the mounted host file system, when there is one), so the kernel decides
what the user may open. The request arrives as JSON on stdin and the answer leaves
as JSON on stdout. It only reads; it never writes.
"""

import json
import os
import stat
import sys


def become_user(request):
    root = request.get("root")
    if root:
        os.chroot(root)
    os.chdir("/")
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


def read_file(request):
    limit = request["limit"]
    offset = request["offset"]
    # O_NONBLOCK keeps a named pipe from hanging the request.
    handle = os.open(request["path"], os.O_RDONLY | os.O_NONBLOCK)
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode):
            return {"error": "not_file"}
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


def list_folder(request):
    rows = []
    with os.scandir(request["path"]) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                info = entry.stat()
            except OSError:
                continue
            is_folder = stat.S_ISDIR(info.st_mode)
            if not is_folder and not stat.S_ISREG(info.st_mode):
                continue
            rows.append({"name": entry.name, "folder": is_folder, "size": info.st_size, "modified": info.st_mtime})
    rows.sort(key=lambda row: (not row["folder"], row["name"].lower()))
    return {"entries": rows[: request["limit"]], "total": len(rows)}


def check_folder(request):
    path = request["path"]
    info = os.stat(path)
    if not stat.S_ISDIR(info.st_mode):
        return {"error": "not_folder"}
    if not os.access(path, os.X_OK):
        return {"error": "denied"}
    return {"ok": True}


OPERATIONS = {"read": read_file, "list": list_folder, "check": check_folder}


def main():
    request = json.load(sys.stdin)
    try:
        become_user(request)
        result = OPERATIONS[request["op"]](request)
    except FileNotFoundError:
        result = {"error": "missing"}
    except NotADirectoryError:
        result = {"error": "not_folder"}
    except PermissionError:
        result = {"error": "denied"}
    except OSError as exc:
        result = {"error": "failed", "detail": exc.strerror or str(exc)}
    # ASCII output keeps odd file names from breaking the answer.
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
