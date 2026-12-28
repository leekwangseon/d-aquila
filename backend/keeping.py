"""A copy of everything that D-aquila knows, in one file, and the way back.

What it knows lies in one folder ("generated"): settings, alarms, the numbers of the graphs and of the report, the change
log. Every night, and when somebody presses the button, all of it goes into one .tar.gz. The last file in there lists the
others with their checksums, so a copy that was cut off is noticed.

To bring one back, the installer calls "python -m backend.keeping take" while D-aquila runs. That only checks the copy and lays
it out in a folder of its own. The next start of D-aquila exchanges the files (finish). When the power fails in between, the
start after that goes on where it was. So there is always either everything of before or everything of the copy.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
import zlib
from collections.abc import Callable
from contextlib import closing, suppress
from datetime import datetime, tzinfo
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from backend import version


FORM = 1  # Another number when an older D-aquila could not read the file any more.
ABOUT = "about.json"
FOLDER = "backups"
NAME = re.compile(r"d-aquila-(\d{8})-(\d{6})-(night|hand|before)\.tar\.gz")
MOST = {"night": 7, "hand": 3, "before": 3}  # So many stay of each kind.
FREE = 1 << 30  # So much of the disk stays free. The watching goes before the copies.
# Not in a copy: the copies, what the installer makes anew, the sign that D-aquila was here a moment ago, and the keys of the
# encryption. Whoever had those could pretend to be this server.
NOT_FOLDERS = {FOLDER, "exporters", "tls"}
NOT_FILES = {"last-seen", "new-address", "copy-away.json"}
NOT_ENDS = (".tmp", ".new", ".part", ".broken", "-wal", "-shm", "-journal")
LEFT_OUT = "left-out.json"  # Beside the copies: what each of them lacks. The end of a copy says it as well, but nobody reads through all of them for a page.
RESTORE = ".restore"
PIECE = 1 << 20
log = logging.getLogger("uvicorn.error")


class Trouble(Exception):
    """Why not, in a sentence for people."""


NO_ROOM = "디스크에 남은 공간이 부족합니다. 이 서버의 저장 공간을 비운 뒤 다시 시도하세요."
NOT_OURS = "D-aquila가 만든 사본이 아닙니다."
BROKEN = "사본이 망가졌거나 중간에 잘렸습니다. 다시 복사해 오거나 다른 날의 사본을 쓰세요."


def data_folder(root: Path) -> Path:
    """Where everything is kept: beside the program, except where that is one file for Windows. That one unpacks itself into a folder which vanishes when it ends."""
    if not getattr(sys, "frozen", False):
        return root / "generated"
    places = [Path(os.environ["ProgramData"]) / "D-aquila"] if os.environ.get("ProgramData") else []
    places.append(Path(sys.executable).resolve().parent / "D-aquila-data")
    for place in places:
        with suppress(OSError):
            place.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=place):
                return place
    return places[-1]


# ---------------------------------------------------------------------------
# Making a copy
# ---------------------------------------------------------------------------


def belongs(path: Path | PurePosixPath) -> bool:
    """Whether a file of that name belongs into a copy. What a copy brings back is asked the same: nobody gets a file with one to where the installer,
    or a program for another server, takes it for its own."""
    name = path.as_posix().lower()  # Windows takes both for the same.
    return path.parts[0].lower() not in NOT_FOLDERS and name not in NOT_FILES and not name.endswith(NOT_ENDS) and not any(part.startswith(".") for part in path.parts)


def covered(folder: Path) -> list[Path]:
    """The files that belong into a copy, as paths in the folder. What a later version adds comes along by itself."""
    found = []
    for place, folders, names in os.walk(folder):
        here = Path(place).relative_to(folder)
        folders[:] = sorted(name for name in folders if (here / name).as_posix() not in NOT_FOLDERS and not name.startswith("."))
        found += [here / name for name in sorted(names) if belongs(here / name) and not (Path(place) / name).is_symlink() and (Path(place) / name).is_file()]
    return found


def size_of(path: Path) -> int:
    """With what a database has not yet moved into its file."""
    total = 0
    for end in ("", "-wal") if path.suffix == ".sqlite3" else ("",):
        with suppress(OSError):
            total += path.with_name(path.name + end).stat().st_size
    return total


def copy_database(source: Path, target: Path) -> None:
    """SQLite's own way, which also works while somebody writes. The file must never be opened in another way: closing it would take the locks from under the others."""
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as old, closing(sqlite3.connect(target)) as new:
        old.backup(new)
        new.execute("PRAGMA journal_mode=DELETE")
        if new.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("damaged")


class Reading:
    """A file that is read, with the checksum of what was read."""

    def __init__(self, stream: BinaryIO) -> None:
        self.stream = stream
        self.sum = hashlib.sha256()

    def read(self, most: int = -1) -> bytes:
        piece = self.stream.read(most)
        self.sum.update(piece)
        return piece


def put_in(archive: tarfile.TarFile, name: str, source: Path, mode: int = 0o600) -> dict[str, Any]:
    with source.open("rb") as stream:
        about = tarfile.TarInfo(name)
        about.size, about.mtime, about.mode = os.fstat(stream.fileno()).st_size, int(time.time()), mode  # The change log may go on growing meanwhile.
        reading = Reading(stream)
        archive.addfile(about, reading)
    return {"name": name, "size": about.size, "sha256": reading.sum.hexdigest()}


def on_disk(path: Path) -> None:
    """Not only on its way there. Windows has no such thing for folders."""
    with suppress(OSError):
        handle = os.open(path, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)


def own_folder(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with suppress(OSError):
        path.chmod(0o700)
    return path


def room_for(folder: Path, needed: int) -> None:
    if shutil.disk_usage(folder).free - needed < FREE:
        raise Trouble(NO_ROOM)


def make(folder: Path, kind: str, own: version.Version | None, zone: tzinfo | None = None, damaged: list[str] | None = None) -> Path:
    """One file with everything, or none at all. Raises Trouble. `damaged` takes the names of the databases that nobody can read any more. They are not in it."""
    kept = own_folder(folder / FOLDER)
    clean_up(folder)
    files = covered(folder)
    sizes = [size_of(folder / path) for path in files]
    room_for(kept, sum(sizes) + max((size for path, size in zip(files, sizes) if path.suffix == ".sqlite3"), default=0))
    made = datetime.now(zone)
    target = kept / f"d-aquila-{made:%Y%m%d-%H%M%S}-{kind}.tar.gz"
    work = Path(tempfile.mkdtemp(prefix=".work-", dir=kept))
    try:
        listed, left_out = [], []
        with open(os.open(work / "copy", os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as raw:
            with tarfile.open(fileobj=raw, mode="w:gz", compresslevel=5, format=tarfile.PAX_FORMAT) as archive:
                for path in files:
                    source = folder / path
                    try:
                        if path.suffix == ".sqlite3":
                            source = work / "database"
                            copy_database(folder / path, source)
                        listed.append(put_in(archive, path.as_posix(), source, (folder / path).stat().st_mode & 0o755))
                    except FileNotFoundError:
                        continue  # Gone since the list was made.
                    except sqlite3.OperationalError:
                        raise  # Busy, or the disk is full. The file itself is fine.
                    except sqlite3.DatabaseError as exc:
                        log.warning("Left out of the copy, because it cannot be read: %s (%s)", path, exc)
                        left_out.append(path.as_posix())
                    finally:
                        (work / "database").unlink(missing_ok=True)
                (work / "about").write_text(json.dumps({
                    "program": "D-aquila", "form": FORM, "version": own.line if own else "", "made": made.astimezone().isoformat(timespec="seconds"), "files": listed, "left_out": left_out,
                }, ensure_ascii=False, indent=1), encoding="utf-8")
                put_in(archive, ABOUT, work / "about")
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(work / "copy", target)
        on_disk(kept)
    except (OSError, sqlite3.Error) as exc:
        log.warning("Could not make a copy: %s", exc)
        raise Trouble(f"사본을 만들지 못했습니다. ({str(exc)[:200]})") from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    older = [copy for copy in copies(folder) if copy["kind"] == kind and copy["name"] != target.name]
    spare = older[MOST[kind] - 1:]
    known = lacking(kept)
    known[target.name] = left_out

    def is_whole(copy: dict[str, Any]) -> bool:
        if known.get(copy["name"]) is None:  # Also when the disk could not read it the last time.
            known[copy["name"]] = missing_in(kept / copy["name"])
        return known[copy["name"]] == []

    if left_out:  # Whoever mends that needs the last one that still has everything, however many nights ago it was made.
        last = next(filter(is_whole, older), None)
        spare = [copy for copy in spare if copy is not last]
    for old in spare:
        with suppress(OSError):
            (kept / old["name"]).unlink()
    there = copies(folder)
    if left_out:
        next(filter(is_whole, there), None)  # So that the page can say which one it is.
    with suppress(OSError):
        write_sign(kept / LEFT_OUT, {copy["name"]: known[copy["name"]] for copy in there if known.get(copy["name"]) is not None})
    if damaged is not None:
        damaged += left_out
    return target


def missing_in(copy: Path) -> list[str] | None:
    """What had to be left out of it. That stands at its end, so all of it is read. None: it cannot be read."""
    with suppress(OSError, EOFError, zlib.error, tarfile.TarError, ValueError, AttributeError), tarfile.open(copy) as archive:
        for member in archive:
            if member.name == ABOUT:
                return list(json.loads(archive.extractfile(member).read()).get("left_out") or [])
    return None


def lacking(kept: Path) -> dict[str, list[str] | None]:
    with suppress(OSError, ValueError):
        known = json.loads((kept / LEFT_OUT).read_text(encoding="utf-8"))
        if isinstance(known, dict):
            return {name: [str(one) for one in several] if isinstance(several, list) else None for name, several in known.items()}
    return {}


def clean_up(folder: Path) -> None:
    """What is left of a copy that was cut off, for example by a power failure."""
    left = [*(folder / FOLDER).glob(".work-*"), *([] if (folder / RESTORE / "go").exists() else [folder / RESTORE])]
    for path in left:
        with suppress(OSError):
            if time.time() - path.stat().st_mtime > 86400:
                shutil.rmtree(path, ignore_errors=True)


def copies(folder: Path) -> list[dict[str, Any]]:
    """Those that are there, the newest first. `without`: what each of them lacks. None: nobody wrote that down."""
    found, known = [], lacking(folder / FOLDER)
    for path in (folder / FOLDER).glob("d-aquila-*"):
        name = NAME.fullmatch(path.name)
        with suppress(OSError):
            if name and path.is_file():
                found.append({"name": path.name, "kind": name[3], "day": name[1], "time": path.stat().st_mtime, "size": path.stat().st_size, "without": known.get(path.name)})
    return sorted(found, key=lambda copy: copy["name"], reverse=True)


class Nightly:
    """Makes a copy each night. When it could not, for example because the disk was full, it tries again every hour and says why."""

    HOUR = 3

    def __init__(self, folder: Callable[[], Path], own: version.Version | None, zone: tzinfo | None) -> None:
        self.folder = folder
        self.own = own
        self.zone = zone
        self.trouble = ""
        self.damaged: list[str] | None = None  # What had to be left out of the last copy. None: there was none since the start.
        self._busy = threading.Lock()
        self._again = 0.0

    def make(self, kind: str) -> Path:
        if not self._busy.acquire(blocking=False):
            raise Trouble("지금 사본을 만들고 있습니다. 잠시 뒤 다시 시도하세요.")
        try:
            damaged: list[str] = []
            made = make(self.folder(), kind, self.own, self.zone, damaged)
            self.trouble, self.damaged = "", damaged
            return made
        finally:
            self._busy.release()

    def look(self, now: datetime | None = None) -> None:
        now = now or datetime.now(self.zone)
        done = any(copy["kind"] == "night" and copy["day"] == f"{now:%Y%m%d}" for copy in copies(self.folder()))
        if done or now.hour < self.HOUR or time.monotonic() < self._again:
            return
        self._again = time.monotonic() + 3600
        try:
            self.make("night")
        except Trouble as exc:
            if str(exc) != self.trouble:
                log.warning("No copy was made this night: %s", exc)
            self.trouble = str(exc)
        except Exception as exc:  # noqa: BLE001 - the watching goes on whatever happens here.
            log.exception("No copy was made this night")
            self.trouble = f"사본을 만들지 못했습니다. ({str(exc)[:200]})"

    def start(self) -> None:
        def work() -> None:
            while True:
                time.sleep(600)
                with suppress(Exception):
                    self.look()

        threading.Thread(target=work, name="copies", daemon=True).start()


# ---------------------------------------------------------------------------
# The way back
# ---------------------------------------------------------------------------


def safe_name(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(path.parts) and not path.is_absolute() and "\\" not in name and ":" not in name and all(part not in ("", ".", "..") and not part.startswith(".") for part in name.split("/"))


def write_out(source: BinaryIO, target: Path, mode: int) -> str:
    """Returns the checksum. Stops before the disk is full, however long the file is. The own Prometheus is another user, and reads the lists of servers."""
    target.parent.mkdir(parents=True, exist_ok=True)
    reading = Reading(source)
    with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as out:
        while piece := reading.read(PIECE):
            room_for(target.parent, len(piece))
            out.write(piece)
        out.flush()
        os.fsync(out.fileno())
    target.chmod(mode & 0o755 | 0o600)
    return reading.sum.hexdigest()


def read_over(source: BinaryIO) -> str:
    """Returns the checksum, and keeps nothing."""
    reading = Reading(source)
    while reading.read(PIECE):
        pass
    return reading.sum.hexdigest()


def unpack(stream: BinaryIO, target: Path, own: version.Version | None) -> dict[str, Any]:
    """Lay the files of a copy into an empty folder. Returns what the copy says about itself, or raises Trouble: not ours, not whole, too new, or no room.
    "refused" is ours: the names of the files that no copy holds. They are looked at like the others, and left out."""
    sums: dict[str, tuple[int, str]] = {}
    refused: list[str] = []
    about: Any = None
    begun = False
    try:
        with gzip.open(stream) as whole:
            with tarfile.open(fileobj=whole, mode="r|") as archive:
                for member in archive:
                    if about is not None or not member.isreg() or not safe_name(member.name) or member.name in sums:
                        raise Trouble(NOT_OURS)
                    begun = True
                    with archive.extractfile(member) as inside:
                        if member.name == ABOUT:
                            about = json.loads(inside.read(PIECE * 16))
                        elif belongs(PurePosixPath(member.name)):
                            sums[member.name] = (member.size, write_out(inside, target / member.name, member.mode))
                        else:
                            sums[member.name] = (member.size, read_over(inside))
                            refused.append(member.name)
            while whole.read(PIECE):  # The checksum stands at the very end.
                pass
    except (EOFError, zlib.error, gzip.BadGzipFile, tarfile.TarError, ValueError) as exc:
        raise Trouble(BROKEN if begun or isinstance(exc, (EOFError, zlib.error)) else NOT_OURS) from None
    if not isinstance(about, dict) or about.get("program") != "D-aquila" or not isinstance(about.get("form"), int):
        raise Trouble(NOT_OURS)
    theirs = version.read(about.get("version"))
    if about["form"] > FORM or version.compare(theirs, own) == "newer":
        raise Trouble(f"더 새로운 버전의 D-aquila가 만든 사본입니다({version.shown(theirs).replace(' · ', ', ') or '?'}). 이 서버의 D-aquila를 먼저 업데이트하세요.")
    try:
        listed = {row["name"]: (row["size"], row["sha256"]) for row in about["files"]}
    except (KeyError, TypeError):
        raise Trouble(BROKEN) from None
    if listed != sums:
        raise Trouble(BROKEN)
    return {**about, "refused": refused}


def take(stream: BinaryIO, folder: Path, own: version.Version | None, zone: tzinfo | None = None) -> tuple[dict[str, Any], Path]:
    """Check a copy and get everything ready for the next start. Until then nothing changes. Returns what the copy says, and the copy of how it is now."""
    staged = folder / RESTORE
    if (staged / "go").exists():
        raise Trouble("먼저 시작한 되살리기가 아직 끝나지 않았습니다. D-aquila를 다시 켜면 끝납니다: sudo docker restart d-aquila")
    shutil.rmtree(staged, ignore_errors=True)
    try:
        about = unpack(stream, own_folder(staged) / "new", own)
        before = make(folder, "before", own, zone)
        own_folder(staged / "new")  # A copy without any file.
        for place, _, _ in os.walk(staged / "new"):
            on_disk(Path(place))
        write_sign(staged / "go", {"made": about.get("made"), "version": about.get("version"), "before": before.name})
    except BaseException as exc:
        shutil.rmtree(staged, ignore_errors=True)
        if isinstance(exc, OSError):
            raise Trouble(f"사본으로 되살리지 못했습니다. ({str(exc)[:200]})") from None
        raise
    return about, before


def write_sign(path: Path, data: dict[str, Any]) -> None:
    fresh = path.with_name(f".{path.name}")
    with fresh.open("w", encoding="utf-8") as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(fresh, path)
    on_disk(path.parent)


def move(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)


def finish(folder: Path) -> dict[str, Any] | None:
    """At the start, before anything reads the files: put a copy in place that was taken before. Returns what it was.

    Renaming needs no room. Each step can be done again, so it does not matter where the last start was cut off.
    """
    staged = folder / RESTORE
    if not (staged / "go").exists():
        return None
    old, new = staged / "old", staged / "new"
    try:
        if not (staged / "moved").exists():
            files = covered(folder)
            for path in files:
                # First what belongs to a database: with the file of another one it would destroy it.
                for end in ("-wal", "-shm", "-journal", "") if path.suffix == ".sqlite3" else ("",):
                    source = folder / path.with_name(path.name + end)
                    if source.exists():
                        move(source, old / path.with_name(path.name + end))
            for path in folder.glob("*.sqlite3-*"):  # Of a database whose file is gone already.
                move(path, old / path.name)
            write_sign(staged / "moved", {})
        for path in sorted(item.relative_to(new) for item in new.rglob("*") if item.is_file()):
            move(new / path, folder / path)
    except OSError as exc:
        raise SystemExit(f"D-aquila could not finish bringing back a copy: {exc}. It goes on with that at its next start.") from None
    try:
        done = json.loads((staged / "go").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        done = {}
    on_disk(folder)
    (staged / "go").unlink()
    on_disk(staged)
    shutil.rmtree(staged, ignore_errors=True)
    log.warning("The copy of %s was brought back", done.get("made"))
    return done if isinstance(done, dict) else {}


# ---------------------------------------------------------------------------
# For the installer and for administrators at the terminal
# ---------------------------------------------------------------------------


def in_a_line(words: Any, most: int = 10) -> str:
    """What a copy says, for the installer. That one reads a line for each thing and shows it on a terminal, and somebody may have packed the copy by hand."""
    told = [re.sub(r"[^\w.,:/@+-]", "?", str(word))[:120] for word in words] if isinstance(words, list) else []
    return " ".join(told[:most]) + (f" (+{len(told) - most})" if len(told) > most else "")


def main(words: list[str]) -> int:
    from backend import accounts, alerts, language

    root = Path(__file__).resolve().parents[1]
    folder, own = data_folder(root), version.of_folder(root)
    zone = alerts.server_zone(accounts.host_root()) if os.name == "posix" else None
    try:
        if words == ["take"]:
            about, before = take(sys.stdin.buffer, folder, own, zone)
            print(f"made={in_a_line([about.get('made')])}\nversion={version.shown(version.read(about.get('version')))}\nbefore={before.name}")
            print(f"left_out={in_a_line(about.get('left_out'))}\nrefused={in_a_line(about['refused'])}")
        elif words == ["make"]:
            print(make(folder, "hand", own, zone))
        else:
            print("python -m backend.keeping make | take", file=sys.stderr)
            return 2
    except Trouble as exc:
        print(language.say(str(exc), "en"), exc, sep="\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
