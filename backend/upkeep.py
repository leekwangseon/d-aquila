"""What an administrator looks after: whether everything is as it should be, the versions on the servers, their warranties.

These functions only sort and compare. d_aquila.py asks Slurm, Prometheus and the settings file, and the page
finds the words for what comes out here.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from backend.hardware import natural


# In the order of the screen.
CHECKS = ("nodes-up", "prometheus-targets-up", "ipmi-visible", "versions-match", "warranty-valid", "alerts-ready", "audit-enabled")
# A Windows server is watched on its own, without Slurm and Prometheus.
WINDOWS_CHECKS = ("warranty-valid", "alerts-ready", "audit-enabled")

VERSIONS = ("kernel", "os", "nvidia_driver", "slurm", "bios", "bmc")
# These belong to the hardware, so only servers of the same model can have the same one.
OF_A_MODEL = frozenset({"bios", "bmc"})

# A warranty that ends within this many days needs attention.
SOON = 90


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


# The check that speaks of the program itself.
OF_A_PROGRAM = {"slurm": "nodes-up", "prometheus": "prometheus-targets-up"}


def check(name: str, on: bool, looked_at: int, wrong: list[str], away: str = "", **more: Any) -> dict[str, Any]:
    """One line of the screen. Where there is nothing to look at yet, nothing is wrong either: that is still to do.

    `away` is a program that used to answer and is silent now. That is wrong in itself, and for the other
    checks that ask it nobody can say anything until it is back.
    """
    if away:
        state = "warn" if OF_A_PROGRAM[away] == name else "unknown"
    else:
        state = "todo" if not looked_at else "warn" if wrong else "ok"
    return {"id": name, "on": on, "state": state if on else "off", "count": looked_at, "wrong": wrong, "away": away, **more}


def is_on(rules: list[Any], name: str) -> bool:
    return next((bool(rule.get("enabled", True)) for rule in rules if isinstance(rule, dict) and rule.get("id") == name), True)


def switch(rules: list[Any], name: str, on: bool) -> list[Any]:
    """The rules with this one switched. Others that somebody wrote into the settings file stay."""
    others = [rule for rule in rules if not (isinstance(rule, dict) and rule.get("id") == name)]
    return [*others, {"id": name, "enabled": on}]


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------


def chosen_version(wanted: dict[str, Any], kind: str, model: str) -> str:
    """The version that an administrator chose as the right one. Empty: the most common one is right."""
    table = (wanted.get("models") or {}).get(model) or {} if kind in OF_A_MODEL else wanted
    return str(table.get(kind) or "")


def choose_version(wanted: dict[str, Any], kind: str, model: str, version: str) -> dict[str, Any]:
    if kind not in OF_A_MODEL:
        return {**wanted, kind: version}
    models = wanted.get("models") or {}
    return {**wanted, "models": {**models, model: {**(models.get(model) or {}), kind: version}}}


def compare(servers: list[dict[str, Any]], wanted: dict[str, Any]) -> list[dict[str, Any]]:
    """For every kind the versions that were found, the most common one first, and the one that is right."""
    rows = []
    for kind in VERSIONS:
        groups: dict[str, dict[str, list[str]]] = {}
        for server in servers:
            version, model = server["versions"].get(kind), server["model"] if kind in OF_A_MODEL else ""
            if version and (model or kind not in OF_A_MODEL):
                groups.setdefault(model, {}).setdefault(version, []).append(server["label"])
        for model in sorted(groups, key=natural):
            found = groups[model]
            order = sorted(found, key=lambda version: (len(found[version]), natural(version)), reverse=True)
            chosen = chosen_version(wanted, kind, model)
            rows.append(
                {
                    "kind": kind,
                    "model": model,
                    "chosen": chosen,
                    "right": chosen or order[0],
                    "versions": [{"version": version, "servers": sorted(found[version], key=natural)} for version in order],
                }
            )
    return rows


def different(rows: list[dict[str, Any]]) -> list[str]:
    """The servers that have another version than they should, of anything."""
    names = {name for row in rows for found in row["versions"] if found["version"] != row["right"] for name in found["servers"]}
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


def warranties(servers: list[dict[str, Any]], saved: list[Any], today: date) -> dict[str, list[dict[str, Any]]]:
    """Every server that D-aquila found, and whatever else somebody wrote down, such as a switch or a storage."""
    left = {name_of(item): item for item in saved if isinstance(item, dict) and name_of(item)}

    def dates(item: dict[str, Any]) -> dict[str, Any]:
        days = days_left(item.get("expires"), today)
        return {"tag": str(item.get("service_tag") or ""), "until": str(item["expires"]) if days is not None else "", "days": days}

    rows = [
        {"name": server["name"], "label": server["label"], "model": " ".join(part for part in (server["vendor"], server["model"]) if part),
         "serial": server["serial"], **dates(left.pop(server["name"], {}))}
        for server in servers if not server["virtual"]
    ]
    return {"servers": rows, "others": [{"name": name, "label": name, **dates(item)} for name, item in left.items()]}


def keep_warranties(saved: list[Any], servers: list[dict[str, str]], others: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The list as the screen has it now. Other fields that somebody wrote into the settings file stay."""
    before = {name_of(item): item for item in saved if isinstance(item, dict)}
    rows = []
    for key, items in (("node", servers), ("asset", others)):
        for item in items:
            more = {field: value for field, value in before.get(item["name"], {}).items() if field not in {"node", "asset", "service_tag", "expires"}}
            if key == "asset" or item["tag"] or item["until"] or more:
                rows.append({**more, key: item["name"], "service_tag": item["tag"], "expires": item["until"]})
    return rows


def ending(view: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Everything with a date, the first one to end first."""
    return sorted((row for rows in view.values() for row in rows if row["days"] is not None), key=lambda row: (row["days"], natural(row["label"])))
