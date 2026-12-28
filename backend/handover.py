"""The paper about what was handed over ("인수인계서"), and what is different since that day.

A draft is made from what D-aquila sees at this moment: the equipment with its serial numbers, the inspection (inspection.py) and what is left to do. Once it
is kept (papers.py) nothing of it changes any more. Nothing here asks anybody. As people sign it, it names only what D-aquila really saw: a part or a disk that
nobody could read stands there as not looked at, and is not compared later. No test is named either, because D-aquila made none.
"""

from __future__ import annotations

import base64
import binascii
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import date, tzinfo
from typing import Any

from pydantic import BaseModel, Field

from backend import disks, inspection, language
from backend.hardware import BOX, natural
from backend.report import Sheet, workbook


Row = dict[str, Any]

DISK = "disk"
STILL_READING = {"first"}  # What parts_view() says of a server whose board is asked for the first time.
SEEN = {"ok", "virtual", "none"}  # "none": no board is asked, and what the server itself tells of its parts is as good.
MANY = 4  # When so many numbers of one machine are all different at once, it is rather read in another way than that somebody changed them all.
LONGEST_LOGO = 400_000
ABOUT_A_SERVER = ("server", "label", "kind", "vendor", "model", "virtual", "tag", "serial", "until", "place", "cores", "memory_gb", "gpus", "gpu_model", "os", "kernel", "bios", "bmc")
KIND_WORDS = {
    "fan": "팬", "power": "전원 장치", "temperature": "온도", "processor": "프로세서", "memory": "메모리", "card": "카드", "network": "네트워크", "battery": "배터리", "voltage": "전압", "intrusion": "덮개", "other": "그 밖의 부품",
}


class Typed(BaseModel):
    """What people wrote on it: the day, the names of both sides, a remark and a picture for the head."""

    day: date
    giver: str = Field(default="", max_length=60)
    taker: str = Field(default="", max_length=60)
    remark: str = Field(default="", max_length=4000)
    logo: str = Field(default="", max_length=LONGEST_LOGO)


class HandoverRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    typed: Typed


def is_a_picture(value: str) -> bool:
    """The page makes a small PNG of whatever picture somebody chose. Nothing else gets into a paper that others open."""
    head = "data:image/png;base64,"
    try:
        return value.startswith(head) and base64.b64decode(value[len(head):], validate=True).startswith(b"\x89PNG\r\n\x1a\n")
    except (binascii.Error, ValueError):
        return False


# ---------------------------------------------------------------------------
# The draft
# ---------------------------------------------------------------------------


def number_of(serial: Any) -> str:
    """"" when it says nothing, such as "To be filled by O.E.M."."""
    return disks.serial_of({"serial": str(serial or "")})


def parts_of(servers: Iterable[Mapping[str, Any]], one_name: Callable[[str], str]) -> dict[str, Row]:
    """Server -> its parts with a number, and the names of those without one ("mute"). seen: whether anybody could read them just now."""
    found = {}
    for server in servers:
        its = [(kind, one) for kind, several in server["parts"].items() for one in several if one["level"] != "empty"]
        if server["reach"] == "virtual" and not its:
            continue
        seen = bool(its) and server["reach"] in SEEN and not server["old"]
        numbered = [{"kind": kind, **{key: str(one.get(key) or "") for key in ("name", "model", "maker")}, "serial": number_of(one.get("serial"))} for kind, one in its if seen]
        found[one_name(server["name"])] = {
            "label": server["label"], "server": one_name(server["name"]), "seen": seen,
            "numbered": [one for one in numbered if one["serial"]], "mute": [f"{one['kind']}:{one['name']}" for one in numbered if not one["serial"]],
        }
    return found


def disks_of(boxes: Iterable[Mapping[str, Any]], one_name: Callable[[str], str]) -> dict[str, Row]:
    """The same for the disks of each box. A disk goes by its bay."""
    found = {}
    for box in boxes:
        numbered, mute, dark = [], [], 0
        for bay in box["slots"]:
            serial = number_of(bay.get("serial"))
            if bay["state"] == "empty":
                continue
            if serial and not bay.get("silent") and bay["state"] != "unknown":
                numbered.append({"kind": DISK, "name": str(bay["slot"]), "called": disks.name_of(bay), "model": bay["model"], "maker": "", "size": bay.get("size"), "serial": serial})
            else:
                mute.append(f"{DISK}:{bay['slot']}")
                dark += bool(serial or bay["model"] or bay.get("silent"))  # Of a bay that nobody mentions, nobody knows whether there is a disk in it.
        found[box["id"]] = {"label": box["name"], "server": one_name(box["host"]) if box["host"] else "", "seen": bool(numbered), "numbered": numbered, "mute": mute, "dark": dark}
    return found


def waits_for(looked: bool, parts: list[Row] | None, boxes: list[Row] | None, asking: bool, arrays: Mapping[str, str], boards: Mapping[str, str]) -> list[str]:
    """Why it cannot be kept yet. A paper without the parts would look as if there were none. Who does not answer or refuses the account is no reason to wait: the paper tells of it by name."""
    found = [] if looked else ["D-aquila가 켜진 뒤 아직 한 번도 다 살펴보지 못했습니다."]
    if parts is None:
        found.append("서버의 부품을 아직 읽지 못했습니다.")
    elif names := [server["label"] for server in parts if server["reach"] in STILL_READING]:
        found.append(f"서버 {len(names)}대의 부품을 처음 읽는 중입니다: {inspection.in_order(names)}")
    if boxes is None:
        found.append("디스크를 아직 읽지 못했습니다.")
        return found
    first = [[name for name, state in several.items() if not state] for several in (arrays, boards)]
    if first[0]:
        found.append(inspection.ARRAY_SAYS[""][0].format(len(first[0]), inspection.in_order(first[0])))
    if first[1]:
        found.append(f"서버 {len(first[1])}대의 관리 보드에서 디스크를 처음 읽는 중입니다: {inspection.in_order(first[1])}")
    if asking and not any(first):
        found.append(inspection.ASKING)
    return found


def unseen_numbers(servers: list[Row], gear: list[Row], parts: Mapping[str, Row], boxes: Mapping[str, Row]) -> list[Row]:
    """Whose serial numbers nobody could read. What else could not be looked at, the inspection says."""
    found = []

    def tell(says: str, names: list[str], needs: str = "") -> None:
        if names:
            found.append({"says": says.format(len(names), inspection.in_order(names)), "needs": needs})

    real = [row for row in servers if not row["virtual"]]
    tell("서버와 장비 {}대는 일련번호를 알 수 없습니다: {}", [row["label"] for row in [*real, *gear] if not row["serial"]])
    tell("서버 {}대는 부품의 일련번호를 알 수 없습니다: {}", [row["label"] for row in real if row["kind"] != BOX and not (parts.get(row["key"]) or {}).get("numbered")], inspection.NEEDS_BOARD)
    dark = [box for box in boxes.values() if box["dark"]]
    if dark:
        found.append({"says": f"디스크 {sum(box['dark'] for box in dark)}개는 일련번호나 상태를 지금 알 수 없습니다: {inspection.in_order(box['label'] for box in dark)}", "needs": ""})
    return found


def left_to_do(book: Row, groups: list[Row], different: list[str], open_login: bool) -> list[Row]:
    """Every thing that is wrong, by its name, and with the words of the inspection where it has some. And what was so from the beginning, as no alarm will ever speak of it."""
    said = {one["title"]: one["detail"] for group in groups for row in group["rows"] for one in row["wrong"]}
    found = [{"title": thing["title"], "detail": said.get(thing["title"], ""), "state": thing["state"], "area": inspection.AREAS[thing["area"]][1]} for thing in book["things"] if not thing.get("once")]
    found.sort(key=lambda row: row["state"] != "bad")
    found += [{"title": one["todo"], "detail": one["says"], "state": "warn", "area": inspection.AREAS[one["area"]][1]} for one in book["noted"] if one["todo"]]
    if different:
        found.append({"title": "서버들의 버전을 맞추세요.", "detail": f"{inspection.in_order(different)}: 운영체제, 드라이버, 펌웨어 가운데 하나라도 버전이 나머지 서버와 다른 서버가 {len(different)}대 있습니다.", "state": "warn", "area": "버전 비교"})
    if open_login:
        found.append({"title": "D-aquila의 로그인이 암호화되지 않습니다.", "detail": "관리/설정의 '접속 암호화'에서 켜는 방법을 확인하세요.", "state": "warn", "area": "D-aquila"})
    return found


def draft(
    made: Row, book: Row, equipment: Row, on: Mapping[str, bool | None], gear: list[Row], parts: list[Row] | None, boxes: list[Row] | None,
    *, looked: bool = True, asking: bool = False, arrays: Mapping[str, str] = {}, boards: Mapping[str, str] = {}, different: list[str] = [], open_login: bool = False, one_name: Callable[[str], str] = disks.short,  # noqa: B006 - nobody changes them.
) -> Row:
    """asking, arrays, boards: whom nobody has heard yet, see inspection.Facts. made, book: the inspection of this moment. equipment: report.equipment(). on: whether each server is on. parts, boxes: None where nobody looked yet."""
    held, bays = parts_of(parts or [], one_name), disks_of(boxes or [], one_name)
    listed, of_box = {row["server"] for row in equipment["servers"] if row["kind"] == BOX}, Counter()
    for key, box in bays.items():
        of_box[key if key in listed else box["server"] or key] += len(box["numbered"])  # A shelf has a line of its own, and its disks stand there and not at the server as well.
    servers = []
    for row in equipment["servers"]:
        key = one_name(row["server"])
        servers.append({
            **{name: row.get(name) for name in ABOUT_A_SERVER}, "serial": number_of(row.get("serial")), "key": key, "on": on.get(row["server"]),
            "parts": len((held.get(key) or {}).get("numbered") or []) or None, "disks": of_box[row["server"]] or of_box[key] or None,
        })
    devices = [{"key": row["id"], **{name: str(row.get(name) or "") for name in ("label", "kind", "maker", "model", "firmware")}, "serial": number_of(row.get("serial")), "seen": row["reach"] == "ok"} for row in gear]
    dark = [{"says": inspection.one_after_the_other(row["says"]), "sentences": row["says"], "needs": row["needs"], "area": row["name"]} for group in made["groups"] for row in group["rows"] if row["state"] == "unknown"]
    rows = lambda held: sum(len(one["numbered"]) for one in held.values())
    return {
        "time": made["time"], "servers": servers, "others": equipment["others"], "gear": devices, "parts": held, "disks": bays,
        "sums": {"servers": sum(row["kind"] != BOX for row in servers), "boxes": sum(row["kind"] == BOX for row in servers), "gear": len(devices), "parts": None if parts is None else rows(held), "disks": None if boxes is None else rows(bays)},
        "result": made["result"], "groups": made["groups"], "todo": left_to_do(book, made["groups"], different, open_login),
        "unseen": [*({**row, "sentences": [row["says"]], "area": "일련번호"} for row in unseen_numbers(servers, devices, held, bays)), *dark],
        "waits": waits_for(looked, parts, boxes, asking, arrays, boards),
    }


def shown(paper: Row) -> Row:
    """For the page. The parts and the disks are only in the Excel file: a large cluster has twenty thousand of them."""
    return {key: value for key, value in paper.items() if key not in {"parts", "disks"}}


# ---------------------------------------------------------------------------
# What is different since then
# ---------------------------------------------------------------------------


NOT_READ_THEN = "인수한 날에 일련번호를 확인하지 못한 부품이나 디스크가 있습니다."


class Difference:
    """kept: the paper. now: a draft of this moment. Only what somebody saw on both days is compared.

    rows: what, about ("server", "gear", "disk" or a kind of part), name, and where it was and is (was: at which place in there). unseen: why something could not be compared -> what it is.
    """

    def __init__(self, kept: Row, now: Row, away: Iterable[str] = (), blind: bool = False) -> None:
        """away: servers that were there until just now, and that nobody names at this moment. blind: Prometheus or Slurm does not answer, so any of them may be there."""
        self.kept, self.now, self.away, self.blind = kept, now, set(away), blind
        self.rows: list[Row] = []
        self.unseen: dict[str, list[str]] = {}
        self.compared = {"servers": 0, "gear": 0, "parts": 0, "disks": 0}
        self.called: dict[str, str] = {}  # The key of a server on that day -> its key now.
        self.gone: list[Row] = []
        self.added: list[Row] = []
        self.dark: list[Row] = []  # Parts of that day that cannot be looked for where they were. They may turn up somewhere else.

    def make(self) -> Row:
        self.machines("servers", "server")
        self.machines("gear", "gear")
        self.holders("parts")
        self.holders("disks")
        self.pair()
        order = {what: place for place, what in enumerate(("serial", "changed", "moved", "gone", "added", "renamed", "left", "new"))}
        self.rows.sort(key=lambda row: (row["about"] not in {"server", "gear"}, order[row["what"]], natural(row["where"]), row["about"], natural(row["name"])))
        unseen = [{"why": why, "count": len(set(names)), "names": inspection.in_order(names)} for why, names in self.unseen.items()]
        return {"says": self.says(), "rows": self.rows, "unseen": unseen, "compared": self.compared}

    def says(self) -> list[str]:
        count, machines = self.compared, self.compared["servers"] + self.compared["gear"]
        if not any(count.values()):
            return ["지금 비교할 수 있는 것이 없습니다."]
        says = [f"서버와 장비 {machines}대, 부품 {count['parts']}개, 디스크 {count['disks']}개를 비교했습니다."]
        says.append(f"달라진 것이 {len(self.rows)}건 있습니다." if self.rows else "비교한 것 가운데 달라진 것은 없습니다.")
        return says + (["확인하지 못한 것이 있어서, 나머지가 모두 그대로라고 할 수는 없습니다."] if self.unseen else [])

    def cannot(self, why: str, name: str) -> None:
        self.unseen.setdefault(why, []).append(name)

    def tell(self, what: str, about: str, name: str, where: str = "", **more: Any) -> None:
        self.rows.append({"what": what, "about": about, "name": name, "where": where, "before": "", "after": "", "model": "", **more})

    # --- machines ---

    def machines(self, field: str, about: str) -> None:
        old, new = {row["key"]: row for row in self.kept[field]}, {row["key"]: row for row in self.now[field]}
        fresh = [row for key, row in new.items() if key not in old]
        for key, row in old.items():
            found = new.get(key)
            if not found:  # Somebody may have given it another name.
                found = next((one for one in fresh if row["serial"] and one["serial"] and disks.one_serial(row["serial"], one["serial"])), None)
                if found:
                    fresh.remove(found)
                    self.tell("renamed", about, row["label"], before=row["label"], after=found["label"])
            if not found:
                if about == "server" and (self.blind or key in self.away):
                    self.cannot("지금은 보이지 않는 서버입니다.", row["label"])
                else:
                    self.tell("left", about, row["label"], model=row["model"], before=row["serial"])
                continue
            if about == "server":
                self.called[key] = found["key"]
            if not row["serial"]:
                self.cannot("인수한 날에 일련번호를 확인하지 못했습니다.", row["label"])
            elif about == "gear" and not found["seen"] or about == "server" and found["on"] is not True and found["kind"] != BOX:
                self.cannot("지금 꺼져 있거나 답하지 않습니다.", row["label"])
            elif not found["serial"]:
                self.cannot("지금은 일련번호를 알려 주지 않습니다.", row["label"])
            else:
                self.compared[field] += 1
                if not disks.one_serial(row["serial"], found["serial"]):
                    self.tell("serial", about, found["label"], model=found["model"], before=row["serial"], after=found["serial"])
        for row in fresh:
            self.tell("new", about, row["label"], model=row["model"], after=row["serial"])

    # --- parts and disks ---

    def holders(self, field: str) -> None:
        """What a server or a box holds, by its serial numbers. Which part follows which, pair() finds out at the end."""
        old, new, met = self.kept[field], self.now[field], set()
        servers = {row["key"] for row in self.kept["servers"]}
        for key, box in old.items():
            whose = self.called.get(box["server"])
            there = new.get(key) or (new.get(key.replace(box["server"], whose, 1)) if whose else None)  # The server may have another name now.
            met.add(id(there))
            if box["mute"] or not box["seen"]:
                self.cannot(NOT_READ_THEN, box["label"])
            if not box["numbered"]:
                continue
            if there is None or field == "parts" and not there["seen"]:
                self.dark += [{**one, "box": box} for one in box["numbered"]]
                if whose or box["server"] not in servers:  # Of a server that is not there at all people know already.
                    self.cannot("지금은 부품이나 디스크를 읽을 수 없습니다.", box["label"])
                continue
            self.compare(field, box, there)
        came = {row["key"] for row in self.now["servers"]} - set(self.called.values())
        for box in new.values():
            if id(box) not in met and box["numbered"] and box["server"] not in came:
                self.cannot(NOT_READ_THEN, box["label"])

    def lost(self, box: Row, why: str, rows: list[Row]) -> None:
        self.cannot(why, box["label"])
        self.dark += [{**one, "box": box} for one in rows]

    def compare(self, field: str, box: Row, there: Row) -> None:
        """One server or one box. A number that is still there is the same part, whatever bay it is in now."""
        here = disks.BySerial()
        for place, one in enumerate(there["numbered"]):
            here.add(one["serial"], place)
        taken: set[int] = set()
        missing = []
        for one in box["numbered"]:
            same = next((place for place in here.find(one["serial"]) if place not in taken), None)
            if same is None:
                missing.append(one)
            else:
                taken.add(same)
        fresh = [one for place, one in enumerate(there["numbered"]) if place not in taken]
        if not taken and len(box["numbered"]) >= MANY and len(fresh) >= MANY:
            self.lost(box, "일련번호가 한꺼번에 모두 다르게 나옵니다. 통째로 바꾼 것인지, 번호를 읽는 방법이 달라진 것인지 직접 확인하세요.", box["numbered"])
            return
        self.compared[field] += len(taken)
        kinds_then, kinds_now = {one["kind"] for one in box["numbered"]}, {one["kind"] for one in there["numbered"]}
        dark = [one for one in missing if f"{one['kind']}:{one['name']}" in there["mute"] or field == "parts" and one["kind"] not in kinds_now or field == "disks" and not there["seen"] and there["mute"]]
        if dark:
            self.lost(box, "지금은 일련번호를 알려 주지 않는 부품이나 디스크가 있습니다.", dark)
        self.compared[field] += len(missing) - len(dark)
        self.gone += [{**one, "box": there, "field": field} for one in missing if one not in dark]
        for one in fresh:
            if f"{one['kind']}:{one['name']}" in box["mute"] or field == "parts" and one["kind"] not in kinds_then:
                self.cannot(NOT_READ_THEN, box["label"])
            else:
                self.added.append({**one, "box": there, "field": field})

    def pair(self) -> None:
        """A part that is missing in one place may be in another one now. And where one came for another, both are one line."""
        left = {id(one): one for one in self.added}
        by_number = disks.BySerial()
        for one in self.added:
            by_number.add(one["serial"], one)
        gone = []
        for one in [*self.gone, *self.dark]:
            to = next((other for other in by_number.find(one["serial"]) if len(one["serial"]) >= 6 and id(other) in left and other["kind"] == one["kind"] and other["box"] is not one["box"]), None)
            if to:
                del left[id(to)]
                self.tell("moved", one["kind"], place_of(to), to["box"]["label"], model=to["model"], before=one["box"]["label"], was=place_of(one), after=to["serial"])
            elif "field" in one:
                gone.append(one)
        follows = {(id(one["box"]), one["kind"], one["name"]): one for one in left.values()}
        for one in gone:
            to = follows.pop((id(one["box"]), one["kind"], one["name"]), None)
            if to:
                del left[id(to)]
            self.tell("changed" if to else "gone", one["kind"], place_of(one), one["box"]["label"], model=(to or one)["model"], before=one["serial"], after=to["serial"] if to else "")
        for one in left.values():
            self.tell("added", one["kind"], place_of(one), one["box"]["label"], model=one["model"], after=one["serial"])


def place_of(one: Row) -> str:
    return one.get("called") or one["name"]


def compare(kept: Row, now: Row, events: Iterable[Mapping[str, Any]] = (), away: Iterable[str] = (), blind: bool = False) -> Row:
    """events: what the ledger wrote down about the disks since then, for the day on which one was exchanged."""
    found = Difference(kept, now, away, blind).make()
    days = disks.BySerial()
    for event in events:  # That a disk failed or was well again says nothing about the day on which it came.
        if event["what"] == "replaced" and (serial := number_of(event.get("serial"))):
            days.add(serial, event["time"])
    for row in found["rows"]:
        row["time"] = max(days.find(row["after"]), default=None) if row["about"] == DISK and row["what"] in {"changed", "added"} else None
    return found


# ---------------------------------------------------------------------------
# The Excel file
# ---------------------------------------------------------------------------


def excel(paper: Row, reader: str, zone: tzinfo | None) -> bytes:
    say = lambda text: language.say(text, reader)
    sheets = []

    def sheet(title: str, columns: list[tuple[str, str]], rows: list[list[Any]]) -> None:
        if rows:
            sheets.append(Sheet(say(title), [(say(name), kind) for name, kind in columns], rows))

    typed, cover = paper["typed"], paper["cover"]
    sheet("인수인계서", [("항목", "text"), ("내용", "text")], [[say(name), value] for name, value in (
        ("문서 번호", str(paper["number"])), ("클러스터", paper["place"]), ("고객", cover["customer"]), ("회사", cover["company"]), ("인수한 날", typed["day"]), ("인계하는 사람", typed["giver"]),
        ("인수하는 사람", typed["taker"]), ("확인한 시각", inspection.moment(paper["time"], zone)), ("비고", typed["remark"]),
    ) if value])
    sheet("장비", [
        ("이름", "text"), ("랙과 자리", "text"), ("제조사", "text"), ("모델", "text"), ("서비스 태그", "text"), ("일련번호", "text"), ("보증 끝", "date"), ("CPU 코어", "whole"), ("메모리 (GB)", "whole"), ("GPU 수", "whole"),
        ("GPU 모델", "text"), ("운영체제", "text"), ("커널", "text"), ("BIOS", "text"), ("BMC", "text"),
    ], [[row["label"], *(row[key] or None for key in ("place", "vendor", "model", "tag", "serial", "until", "cores", "memory_gb", "gpus", "gpu_model", "os", "kernel", "bios", "bmc"))] for row in paper["servers"]])
    sheet("스위치와 전원 장치", [("이름", "text"), ("제조사", "text"), ("모델", "text"), ("일련번호", "text"), ("펌웨어", "text")], [[row[key] for key in ("label", "maker", "model", "serial", "firmware")] for row in paper["gear"]])
    sheet("그 밖의 장비", [("이름", "text"), ("서비스 태그", "text"), ("보증 끝", "date")], [[row["label"], row["tag"], row["until"] or None] for row in paper["others"]])
    order = lambda held: sorted(held.values(), key=lambda one: natural(one["label"]))
    sheet("부품", [("서버", "text"), ("종류", "text"), ("이름", "text"), ("제조사", "text"), ("모델", "text"), ("일련번호", "text")], [
        [server["label"], say(KIND_WORDS.get(one["kind"], KIND_WORDS["other"])), one["name"], one["maker"], one["model"], one["serial"]] for server in order(paper["parts"]) for one in server["numbered"]])
    sheet("디스크", [("장비", "text"), ("슬롯", "text"), ("모델", "text"), ("크기 (TB)", "number"), ("일련번호", "text")], [
        [box["label"], one["called"], one["model"], round(one["size"] / 1e12, 2) if one["size"] else None, one["serial"]] for box in order(paper["disks"]) for one in box["numbered"]])
    sheet("점검 결과", [("항목", "text"), ("결과", "text"), ("내용", "text")], [
        [language.capital(say(row["name"])), say(inspection.STATES[row["state"]]), " ".join(map(say, row["says"]))] for group in paper["groups"] for row in group["rows"]])
    sheet("남은 일", [("항목", "text"), ("할 일", "text"), ("내용", "text"), ("담당", "text"), ("언제까지", "text")], [[language.capital(say(row["area"])), say(row["title"]), say(row["detail"]), "", ""] for row in paper["todo"]])
    sheet("확인하지 못한 것", [("항목", "text"), ("내용", "text"), ("필요한 것", "text")], [[language.capital(say(row["area"])), " ".join(map(say, row["sentences"])), say(row["needs"]) if row["needs"] else ""] for row in paper["unseen"]])
    return workbook(sheets, zone)
