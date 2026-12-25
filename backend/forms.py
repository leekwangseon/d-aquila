"""What becomes of a form when somebody else saved in it while it was open.

A form brings along what it was filled with ("before"). With that and what is saved now, everybody's changes can be told apart:
what the other person changed stays, what this one changed is taken, and only where both changed the same thing in another way somebody
has to choose (Clash). The page then shows both values, and nobody has to type anything again. A page from before an update sends no
"before", and its form is saved as it is.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any


ABSENT = object()
SAID = "그 사이에 다른 사람이 같은 곳을 바꿨습니다. 아직 저장하지 않았습니다. 어느 것을 쓸지 고르세요."


class Clash(Exception):
    """clashes: what both changed. mine: the form as it would be saved, with the values of this person where both changed. now: asks for what the form is filled with now."""

    def __init__(self, clashes: list[dict[str, Any]], mine: dict[str, Any], now: Callable[[], Any]) -> None:
        super().__init__(SAID)
        self.clashes = clashes
        self.mine = mine
        self.now = now

    def answer(self) -> dict[str, Any]:
        return {"detail": SAID, "clash": self.clashes, "mine": self.mine, "now": self.now()}


def mark(item: Any) -> str:
    """Tells the entries of a list apart. A chat keeps its number when somebody renames it."""
    return json.dumps(item["id"] if isinstance(item, dict) and "id" in item else item, sort_keys=True, ensure_ascii=False, default=str)


def same(one: Any, other: Any) -> bool:
    if isinstance(one, str) and isinstance(other, str):
        return one.strip() == other.strip()
    if isinstance(one, list) and isinstance(other, list):
        return {mark(item) for item in one} == {mark(item) for item in other}
    if isinstance(one, dict) and isinstance(other, dict):
        return one.keys() == other.keys() and all(same(value, other[key]) for key, value in one.items())
    return one == other


def only(rows: Any, fields: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Rows with a name, by that name and without what the form does not have. What comes from a page can be anything."""
    fields = tuple(fields)
    return {str(row["name"]): {key: row[key] for key in fields if key in row} for row in rows if isinstance(row, dict) and row.get("name")} if isinstance(rows, list) else {}


def part(form: Any, name: str) -> Any:
    return form.get(name) if isinstance(form, Mapping) else None


class Join:
    """Puts together what two people changed. What cannot be put together is in "clashes": where it is, and what stands there now and in this form."""

    def __init__(self) -> None:
        self.clashes: list[dict[str, Any]] = []

    def clash(self, at: tuple[str, ...], now: dict[str, Any] | None, mine: dict[str, Any] | None) -> None:
        self.clashes.append({"at": list(at), "now": now, "mine": mine})

    @staticmethod
    def names(mine: list[Any], before: Any, now: list[Any]) -> list[Any]:
        """A list in which the order says nothing. Two people can hardly do anything there that the other one would lose."""
        before = {mark(item) for item in before} if isinstance(before, list) else set()
        kept, there = {mark(item) for item in mine}, {mark(item) for item in now}
        return [item for item in now if mark(item) in kept or mark(item) not in before] + [item for item in mine if mark(item) not in before | there]

    def fields(self, mine: Mapping[str, Any], before: Any, now: Any, at: tuple[str, ...] = (), together: Iterable[tuple[str, ...]] = ()) -> dict[str, Any]:
        """together: fields that only make sense with each other, such as a mail server and its password."""
        before, now = before if isinstance(before, Mapping) else {}, now if isinstance(now, Mapping) else {}
        done, groups = dict(mine), [tuple(name for name in group if name in mine) for group in together]
        for group in [*groups, *((name,) for name in mine if not any(name in group for group in groups))]:
            known = [name for name in group if name in before and name in now]  # What nobody knows cannot be compared.
            if len(group) == 1 and known and isinstance(mine[group[0]], dict) and isinstance(now[group[0]], dict):
                done[group[0]] = self.fields(mine[group[0]], before[group[0]], now[group[0]], (*at, group[0]))
                continue
            theirs = any(not same(before[name], now[name]) for name in known)
            own = any(not same(before[name], mine[name]) for name in known)
            if not theirs or all(same(mine[name], now[name]) for name in known):
                continue
            if not own:
                done.update({name: now[name] for name in known})
            elif len(group) == 1 and isinstance(mine[group[0]], list) and isinstance(now[group[0]], list):
                done[group[0]] = self.names(mine[group[0]], before[group[0]], now[group[0]])
            else:
                self.clash(at, {name: now[name] for name in known}, {name: mine[name] for name in known})
        return done

    def rows(self, mine: Mapping[str, dict[str, Any]], before: Mapping[str, dict[str, Any]], now: Mapping[str, dict[str, Any]], at: tuple[str, ...] = (), whole: bool = False) -> dict[str, dict[str, Any]]:
        """Rows that come and go. whole: the fields of a row are one thing, such as a place in a rack."""
        done = {}
        for name in [*now, *(name for name in mine if name not in now)]:
            own, was, there = (rows.get(name, ABSENT) for rows in (mine, before, now))
            if own is not ABSENT and was is not ABSENT and there is not ABSENT:
                done[name] = self.fields(own, was, there, (*at, name), [tuple(own)] if whole else ())
            elif was is ABSENT:  # New, from one of them or from both.
                done[name] = there if own is ABSENT else own
                if own is not ABSENT and there is not ABSENT and not same(own, there):
                    self.clash((*at, name), there, own)
            elif own is not ABSENT:  # The other one took it away.
                if not same(own, was):
                    done[name] = own
                    self.clash((*at, name), None, own)
            elif there is not ABSENT and not same(there, was):  # This one took it away, and the other one changed it.
                self.clash((*at, name), there, None)
        return done


# ---------------------------------------------------------------------------
# People and their roles
# ---------------------------------------------------------------------------


ROLES, KINDS = ("viewer", "operator", "admin"), ("user", "group")


def roles_of(model: Any) -> dict[str, dict[str, str]]:
    """kind -> name -> {"role"}. Of somebody who stands in two lists the higher role counts, as it does when somebody signs in."""
    found: dict[str, dict[str, dict[str, str]]] = {kind: {} for kind in KINDS}
    for role in ROLES:
        for kind in KINDS:
            names = part(model, f"{role}_{kind}s")
            found[kind].update({name: {"role": role} for name in names if isinstance(name, str)} if isinstance(names, list) else {})
    return found


def join_people(mine: dict[str, Any], before: Any, now: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    join, done = Join(), dict(mine)
    typed, shown, there = roles_of(mine), roles_of(before), roles_of(now)
    for kind in KINDS:
        people = join.rows(typed[kind], shown[kind], there[kind], (kind,))
        done.update({f"{role}_{kind}s": sorted(name for name, person in people.items() if person["role"] == role) for role in ROLES})
    done["permissions"] = join.fields(mine.get("permissions") or {}, part(before, "permissions"), now.get("permissions"))
    return done, join.clashes


# ---------------------------------------------------------------------------
# Warranties
# ---------------------------------------------------------------------------


def join_warranties(mine: Mapping[str, list[dict[str, Any]]], before: Any, now: Mapping[str, list[dict[str, Any]]]) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """A server that is not found any more moves from the servers to the other equipment, so both lists are one here."""
    join, fields, nothing = Join(), ("tag", "until"), {"tag": "", "until": ""}
    typed, shown, there = ({**only(part(form, "servers"), fields), **only(part(form, "others"), fields)} for form in (mine, before, now))
    servers = {**dict.fromkeys(only(part(now, "servers"), ())), **dict.fromkeys(only(part(mine, "servers"), ()))}
    # Nobody adds a server or takes one away here. One without a date is only not there right now.
    for name in servers:
        for rows in (shown, there):
            rows.setdefault(name, dict(nothing))
        typed.setdefault(name, dict(shown[name]))
    rows = join.rows(typed, shown, there)
    return {"servers": [{"name": name, **row} for name, row in rows.items() if name in servers], "others": [{"name": name, **row} for name, row in rows.items() if name not in servers]}, join.clashes


# ---------------------------------------------------------------------------
# The racks
# ---------------------------------------------------------------------------


SPOT = ("rack", "start_u", "units", "pinned")
RACK = ("name", "units", "pdu_watts")


def rack_form(view: Mapping[str, Any]) -> dict[str, Any]:
    """The racks as the edit mode sends them."""
    return {
        "racks": [{"id": rack["id"], "name": rack["name"], "units": rack["units"], "pdu_watts": rack.get("watts_max") or 0} for rack in view["racks"]],
        "servers": [{"name": server["name"], **{key: server[key] for key in SPOT}} for server in view["servers"]],
        "labels": {server["name"]: server["label"] for server in view["servers"] if server["label"] != (server.get("called") or server["name"])},
    }


def by_id(racks: Any) -> dict[str, dict[str, Any]]:
    return only([{**rack, "name": rack.get("id"), "called": rack.get("name")} for rack in racks if isinstance(rack, dict)] if isinstance(racks, list) else [], ("called", "units", "pdu_watts"))


def join_racks(mine: Mapping[str, Any], before: Any, now: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Two people moved servers. Where a server of this one does not fit any more, it stands where the other one left it, and that is a clash as well."""
    join = Join()
    there, shown = by_id(now["racks"]), by_id(part(before, "racks"))
    racks = join.rows(by_id(mine["racks"]), shown, there, ("racks",)) if mine.get("racks") is not None else dict(there)
    stands, was = only(now["servers"], SPOT), only(part(before, "servers"), SPOT)
    typed = {name: row for name, row in only(mine.get("servers"), SPOT).items() if name in stands}
    places = {**stands, **join.rows(typed, {name: was[name] for name in typed if name in was}, {name: stands[name] for name in typed}, ("servers",), whole=True)}
    # A rack that this one took away or made lower, and into which the other one put something.
    for name, row in stands.items():
        rack, own = row["rack"], racks.get(row["rack"])
        if places[name] == row and rack in there and (own is None or row["start_u"] + row["units"] - 1 > own["units"]):
            join.clash(("racks", rack), there[rack], own)
            racks[rack] = there[rack]
    moved = {name for name, row in places.items() if row != stands[name]}
    while bad := unfit(places, moved, racks):
        for name in bad:
            if not any(clash["at"] == ["servers", name] for clash in join.clashes):
                join.clash(("servers", name), stands[name], places[name])
            places[name] = stands[name]
        moved -= bad
    labels = {name: {"label": str(text)} for name, text in (part(mine, "labels") or {}).items()}
    label_was = part(before, "labels") if isinstance(part(before, "labels"), dict) else {}
    named = join.rows(labels, {name: {"label": str(text)} for name, text in label_was.items()}, {name: {"label": text} for name, text in now["labels"].items()}, ("labels",))
    return {
        "racks": [{"id": key, "name": rack["called"], **{field: rack.get(field) or 0 for field in RACK[1:]}} for key, rack in racks.items()] if mine.get("racks") is not None or racks != there else None,
        "servers": [{"name": name, **row} for name, row in places.items()], "labels": {name: row["label"] for name, row in named.items()},
    }, join.clashes


def unfit(places: Mapping[str, dict[str, Any]], moved: set[str], racks: Mapping[str, dict[str, Any]]) -> set[str]:
    """The moved servers that stand outside of a rack or in the place of another one."""
    taken: dict[tuple[str, int], str] = {}
    bad = set()
    for name in sorted(places, key=lambda name: name in moved):
        row = places[name]
        units = range(row["start_u"], row["start_u"] + row["units"])
        if name in moved and (row["rack"] not in racks or units.stop - 1 > racks[row["rack"]]["units"] or any((row["rack"], unit) in taken for unit in units)):
            # It may be one that was moved into the place to which this one goes back now.
            bad.add(name)
            continue
        taken.update({(row["rack"], unit): name for unit in units})
    return bad
