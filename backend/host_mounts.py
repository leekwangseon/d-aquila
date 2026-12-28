"""Keep the view of the server's folders right while D-aquila runs in a container.

Two things get old in there, and taking them away needs rights this container should not have.
Starting the container again is enough, so D-aquila stops and Docker's restart policy does the rest.

- Folders that autofs connects, such as home folders, reach the container through its view of
  the server's mounts. A folder that autofs itself manages is different: after autofs restarts,
  the container keeps the old, dead one on top of the new one, and every home folder seems to be
  gone.
- /run of the server is covered, and the container sees only a few folders in it (see
  docker-compose.server.yml). A service that starts again may make its folder anew. The container
  keeps the old one, which is empty, and Slurm cannot ask munge any more.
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
# When D-aquila started again for the folder of a service. A service that comes and goes all the time must not take D-aquila with it.
RESTARTS = Path(tempfile.gettempdir(), "d-aquila-service-restarts")
LOOKS = 3  # So often a folder has to be gone. A service that starts again needs a moment.
NAME_SERVERS = Path("/etc/resolv.conf")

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


def _covers(mountinfo: str, root: str) -> dict[str, str]:
    """{number of the mount: folder of the server} for /run and /dev where an empty folder covers them. It lies in the same place as what it covers."""
    rows = [fields for fields in (line.split(" ") for line in mountinfo.splitlines()) if len(fields) > 4]
    place = {fields[0]: fields[4] for fields in rows}
    return {fields[0]: fields[4][len(root):] for fields in rows if fields[4] in (f"{root}/run", f"{root}/dev") and place.get(fields[1]) == fields[4]}


def made_anew(mountinfo: str, root: str) -> set[str]:
    """What the container still sees of a service although the server threw it away."""
    covers = _covers(mountinfo, root)
    rows = (line.split(" ") for line in mountinfo.splitlines())
    return {fields[4][len(root):] for fields in rows if len(fields) > 4 and fields[1] in covers and fields[3].endswith("//deleted")}


def leads_to(root: str, path: str) -> str:
    """Where a path of the server ends when its links are followed the way the server follows them."""
    left, place, links = path.split("/"), "", 0
    while left:
        part = left.pop(0)
        if part == "..":
            place = place.rpartition("/")[0]
        elif part not in ("", "."):
            try:
                link = os.readlink(f"{root}{place}/{part}")
            except OSError:  # No link, or not there.
                place += f"/{part}"
                continue
            links += 1
            if links > 40:
                return ""
            place = "" if link.startswith("/") else place
            left = link.split("/") + left
    return place


def bring_name_servers(root: str) -> None:
    """/etc/resolv.conf of the server is often a link into /run, and there it ends under the cover. Its programs would find no server by its name.

    Docker gave the container a file that says the same, so a copy of it goes where the link leads."""
    place = leads_to(root, "/etc/resolv.conf")
    if not place.startswith("/run/") or os.path.lexists(root + place) or "/run" not in _covers(_read(), root).values():
        return
    try:
        os.makedirs(os.path.dirname(root + place), exist_ok=True)
        Path(root + place).write_bytes(NAME_SERVERS.read_bytes())
    except OSError as exc:
        log.warning("The programs of this server cannot look up names from here (%s: %s).", place, exc)


def _read() -> str:
    try:
        return Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _may_start_again() -> bool:
    """Whether another restart is fine, and note it down. The first two in an hour are, then each has to wait longer than the one before: 2, 6, 12, 20 minutes."""
    now = time.time()
    try:
        times = [float(line) for line in RESTARTS.read_text(encoding="utf-8").splitlines()]
    except (OSError, ValueError):
        times = []
    times = [moment for moment in times if 0 <= now - moment < 3600]
    if times and now - times[-1] < 60 * len(times) * (len(times) - 1):
        return False
    try:
        RESTARTS.write_text("\n".join(str(moment) for moment in [*times, now]), encoding="utf-8")
    except OSError:  # Without this note it could start again and again.
        return False
    return True


def _watch(root: str) -> None:
    # Whatever the last restart was for and is still there cannot be helped by another one.
    try:
        tried = set(RECORD.read_text(encoding="utf-8").splitlines())
    except OSError:
        tried = set()
    tried &= {f"{device} {folder}" for folder, device in outdated_autofs(_read(), root)}
    looks = 0
    while True:
        mountinfo = _read()
        new = {f"{device} {folder}" for folder, device in outdated_autofs(mountinfo, root)} - tried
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
        old = made_anew(mountinfo, root)
        looks = looks + 1 if old else 0
        if looks >= LOOKS and _may_start_again():
            log.warning("A service was restarted on the server (%s). Restarting D-aquila to connect to it again.", ", ".join(sorted(old)))
            os.kill(os.getpid(), signal.SIGTERM)
            return
        time.sleep(CHECK_SECONDS)


def start_watching(root: str) -> None:
    if root:
        bring_name_servers(root)
        threading.Thread(target=_watch, args=(root,), name="autofs-watch", daemon=True).start()
