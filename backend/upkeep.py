"""What an administrator looks after: whether everything is as it should be, the versions on the servers, their warranties.

These functions only sort and compare. d_aquila.py asks Slurm, Prometheus and the settings file, and the page
finds the words for what comes out here.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from typing import Any

from backend.hardware import BOX, GEAR, natural


# In the order of the screen.
# "storage-up" is only there where the server uses Lustre, "services-fine" where somebody chose services or tasks to watch, "disks-fine" and "parts-fine"
# where somebody tells how the disks and the other parts are. "login-private" is not there without a login.
CHECKS = ("nodes-up", "storage-up", "services-fine", "disks-fine", "parts-fine", "prometheus-targets-up", "ipmi-visible", "versions-match", "warranty-valid", "alerts-ready", "login-private", "audit-enabled")
# A Windows server is watched on its own, without Slurm and Prometheus.
WINDOWS_CHECKS = ("services-fine", "warranty-valid", "alerts-ready", "audit-enabled")

VERSIONS = ("kernel", "os", "nvidia_driver", "slurm", "bios", "bmc")
# These belong to the hardware, so only servers of the same model can have the same one.
OF_A_MODEL = frozenset({"bios", "bmc"})
# The servers of a storage need the kernel that their Lustre was made for. They are only compared with each other.
OF_THE_STORAGE = frozenset({"kernel", "os"})
STORAGE = "storage"

# A warranty that ends within this many days needs attention.
SOON = 90


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


# The check that speaks of the program itself.
OF_A_PROGRAM = {"slurm": "nodes-up", "prometheus": "prometheus-targets-up"}


def check(name: str, on: bool, looked_at: int, wrong: list[str], away: str = "", missing: list[str] | None = None, **more: Any) -> dict[str, Any]:
    """One line of the screen. Where there is nothing to look at yet, nothing is wrong either: that is still to do.
    So is what is `missing`: a program that never ran on these servers.

    `away` is a program that used to answer and is silent now. That is wrong in itself, and for the other
    checks that ask it nobody can say anything until it is back.
    """
    if away:
        state = "warn" if OF_A_PROGRAM[away] == name else "unknown"
    else:
        state = "todo" if not looked_at else "warn" if wrong else "todo" if missing else "ok"
    return {"id": name, "on": on, "state": state if on else "off", "count": looked_at, "wrong": wrong, "away": away, "missing": missing or [], **more}


def is_on(rules: list[Any], name: str) -> bool:
    return next((bool(rule.get("enabled", True)) for rule in rules if isinstance(rule, dict) and rule.get("id") == name), True)


def switch(rules: list[Any], name: str, on: bool) -> list[Any]:
    """The rules with this one switched. Others that somebody wrote into the settings file stay."""
    others = [rule for rule in rules if not (isinstance(rule, dict) and rule.get("id") == name)]
    return [*others, {"id": name, "enabled": on}]


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------


def group_of(server: dict[str, Any], kind: str) -> str | None:
    """The servers that should have the same version have the same group. None: nobody can tell what is right for this one."""
    if kind in OF_A_MODEL:
        return server["model"] or None
    return STORAGE if kind in OF_THE_STORAGE and server.get("kind") == STORAGE else ""


def peers_of(server: dict[str, Any], kind: str) -> tuple[str, ...]:
    """The servers that do the same work, so that a difference between them means something. A file server or the one where people log in
    may well have another system than the nodes. The nodes of Slurm take the same jobs. Of others the model tells it, or the name without its number."""
    if kind in OF_A_MODEL or kind == "slurm":
        return ()
    if server.get("kind") in {"slurm", STORAGE}:
        same = (str(server["kind"]),)
    elif server["model"] and not server.get("virtual"):
        same = ("model", server["model"])
    else:
        same = ("name", re.sub(r"\d+", "", server["name"].split(".")[0]))
    # Every system has kernels of its own.
    return (*same, str(server["versions"].get("os") or "")) if kind == "kernel" else same


def chosen_version(wanted: dict[str, Any], kind: str, group: str) -> str:
    """The version that an administrator chose as the right one. Empty: the most common one among servers of the same work is right."""
    table = (wanted.get("models") or {}).get(group) or {} if kind in OF_A_MODEL else wanted.get(STORAGE) or {} if group == STORAGE else wanted
    return str(table.get(kind) or "")


def choose_version(wanted: dict[str, Any], kind: str, group: str, version: str) -> dict[str, Any]:
    if kind in OF_A_MODEL:
        models = wanted.get("models") or {}
        return {**wanted, "models": {**models, group: {**(models.get(group) or {}), kind: version}}}
    if kind in OF_THE_STORAGE and group == STORAGE:
        return {**wanted, STORAGE: {**(wanted.get(STORAGE) or {}), kind: version}}
    return {**wanted, kind: version}


def compare(servers: list[dict[str, Any]], wanted: dict[str, Any]) -> list[dict[str, Any]]:
    """For every kind the versions that were found, the most common one first, and who should have another one."""
    def common_first(count: dict[str, int]) -> list[str]:
        return sorted(count, key=lambda version: (count[version], natural(version)), reverse=True)

    rows = []
    for kind in VERSIONS:
        groups: dict[str, list[dict[str, Any]]] = {}
        for server in servers:
            group = group_of(server, kind)
            if server["versions"].get(kind) and group is not None:
                groups.setdefault(group, []).append(server)
        for group in sorted(groups, key=natural):
            found: dict[str, list[str]] = {}
            among: dict[tuple[str, ...], Counter[str]] = {}
            for server in groups[group]:
                found.setdefault(server["versions"][kind], []).append(server["label"])
                among.setdefault(peers_of(server, kind), Counter())[server["versions"][kind]] += 1
            order = common_first({version: len(names) for version, names in found.items()})
            chosen = chosen_version(wanted, kind, group)
            right = {peers: chosen or common_first(count)[0] for peers, count in among.items()}
            wrong = {server["label"] for server in groups[group] if server["versions"][kind] != right[peers_of(server, kind)]}
            rows.append(
                {
                    "kind": kind,
                    "model": group,
                    "chosen": chosen,
                    "right": chosen or order[0],
                    "versions": [{"version": version, "servers": sorted(found[version], key=natural), "wrong": sorted(wrong.intersection(found[version]), key=natural)} for version in order],
                }
            )
    return rows


def different(rows: list[dict[str, Any]]) -> list[str]:
    """The servers that have another version than they should, of anything."""
    names = {name for row in rows for found in row["versions"] for name in found["wrong"]}
    return sorted(names, key=natural)


# ---------------------------------------------------------------------------
# Warranties
# ---------------------------------------------------------------------------


def days_left(until: Any, today: date) -> int | None:
    try:
        return (date.fromisoformat(str(until or "")) - today).days
    except ValueError:
        return None


def name_of(item: dict[str, Any]) -> str:
    return str(item.get("node") or item.get("asset") or item.get("service_tag") or "").strip()


# What is kept about a box with disks, so that it still has a name while it does not answer.
OF_A_BOX = ("box", "model")


def warranties(servers: list[dict[str, Any]], saved: list[Any], today: date) -> dict[str, list[dict[str, Any]]]:
    """Every server, box with disks and other device that D-aquila watches, and whatever else somebody wrote down."""
    left = {name_of(item): item for item in saved if isinstance(item, dict) and name_of(item)}

    def dates(item: dict[str, Any]) -> dict[str, Any]:
        days = days_left(item.get("expires"), today)
        return {"tag": str(item.get("service_tag") or ""), "until": str(item["expires"]) if days is not None else "", "days": days}

    rows = [
        {"name": server["name"], "label": server["label"], "model": " ".join(part for part in (server["vendor"], server["model"]) if part),
         "serial": server["serial"], **{part: True for part in (STORAGE, BOX, GEAR) if server.get("kind") == part or part == STORAGE and server.get("kind") == BOX}, **dates(left.pop(server["name"], {}))}
        for server in servers if not server["virtual"]
    ]
    rows += [
        {"name": name, "label": str(left[name][BOX]), "model": str(left[name].get("model") or ""), "serial": "", STORAGE: True, BOX: True, **dates(left.pop(name))}
        for name in [name for name, item in left.items() if item.get(BOX)]
    ]
    return {"servers": rows, "others": [{"name": name, "label": name, **dates(item)} for name, item in left.items()]}


def keep_warranties(saved: list[Any], servers: list[dict[str, str]], others: list[dict[str, str]], boxes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """The list as the screen has it now. Other fields that somebody wrote into the settings file stay."""
    known = {box["name"]: {BOX: box["label"], "model": " ".join(filter(None, (box["vendor"], box["model"])))} for box in boxes or ()}
    before = {name_of(item): item for item in saved if isinstance(item, dict)}
    rows = []
    for key, items in (("node", servers), ("asset", others)):
        for item in items:
            more = {field: value for field, value in before.get(item["name"], {}).items() if field not in {"node", "asset", "service_tag", "expires"}}
            about = known.get(item["name"]) or ({field: more[field] for field in OF_A_BOX if field in more} if more.get(BOX) else {})
            more = {field: value for field, value in more.items() if field not in about}
            if key == "asset" or item["tag"] or item["until"] or more:
                rows.append({**more, **about, key: item["name"], "service_tag": item["tag"], "expires": item["until"]})
    return rows


def ending(view: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Everything with a date, the first one to end first."""
    return sorted((row for rows in view.values() for row in rows if row["days"] is not None), key=lambda row: (row["days"], natural(row["label"])))
