"""Notice when autofs was restarted on the server while D-aquila runs in a container.

Folders that autofs connects, such as home folders, reach the container through its view of
the server's mounts. A folder that autofs itself manages is different: after autofs restarts,
the container keeps the old, dead one on top of the new one, and every home folder seems to be
gone. Taking the old one away needs rights this container should not have. Starting the
container again is enough, so D-aquila stops and Docker's restart policy does the rest.
"""

from __future__ import annotations

import logging
import os
import signal
import tempfile
import threading
import time
from pathlib import Path


CHECK_SECONDS = 5
# Outlives the restart, because it is in the container but not in the process.
RECORD = Path(tempfile.gettempdir(), "d-aquila-autofs-restart")

log = logging.getLogger("uvicorn.error")


def outdated_autofs(mountinfo: str, root: str) -> set[tuple[str, str]]:
    """Return (folder, device) of each autofs mount that another autofs mount in the same place hides."""
    places: dict[str, list[tuple[str, str, str]]] = {}
    for line in mountinfo.splitlines():
        fields = line.split(" ")
        if "-" not in fields[6:]:
            continue
        kind = fields[fields.index("-", 6) + 1]
        if kind == "autofs" and fields[4].startswith(root + "/"):
            places.setdefault(fields[4], []).append((fields[0], fields[1], fields[2]))
    hidden = set()
    for folder, mounts in places.items():
        covered = {parent for _, parent, _ in mounts}
        on_top = {device for number, _, device in mounts if number not in covered}
        hidden |= {(folder, device) for _, _, device in mounts if device not in on_top}
    return hidden


def _read() -> str:
    try:
        return Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _watch(root: str) -> None:
    # Whatever the last restart was for and is still there cannot be helped by another one.
    try:
        tried = set(RECORD.read_text(encoding="utf-8").splitlines())
    except OSError:
        tried = set()
    tried &= {f"{device} {folder}" for folder, device in outdated_autofs(_read(), root)}
    while True:
        new = {f"{device} {folder}" for folder, device in outdated_autofs(_read(), root)} - tried
        if new:
            try:
                RECORD.write_text("\n".join(new | tried), encoding="utf-8")
            except OSError:  # The disk is full. Without this note D-aquila could start again and again for the same folder, so it waits until there is room.
                time.sleep(CHECK_SECONDS)
                continue
            folders = ", ".join(sorted(line.split(" ", 1)[1].removeprefix(root) for line in new))
            log.warning("autofs was restarted on the server (%s). Restarting D-aquila to connect to it again.", folders)
            os.kill(os.getpid(), signal.SIGTERM)  # Uvicorn finishes open requests first.
            return
        time.sleep(CHECK_SECONDS)


def start_watching(root: str) -> None:
    if root:
        threading.Thread(target=_watch, args=(root,), name="autofs-watch", daemon=True).start()
