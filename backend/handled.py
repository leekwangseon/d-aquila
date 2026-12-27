"""How troubles were handled: when somebody was told, who took it, and what people wrote into its report.

All of it was written down for the report about one trouble already, see incident.py. Here it comes beside the troubles of the report of a month.
"""

from __future__ import annotations

import json
import statistics
from typing import Any

from backend import alerts, care, ledger


Row = dict[str, Any]

TEXTS = ("cause", "done", "prevent")
MOST_LETTERS = 300  # The whole text stands in the report about the trouble.
ENOUGH = 3  # The middle of fewer values says nothing. The list below has every one of them.
SEEN_LATE = 600  # Slurm knows that it began earlier: D-aquila was off, or did not watch yet.


def _cut(text: str) -> str:
    return text if len(text) <= MOST_LETTERS else f"{text[:MOST_LETTERS - 1]}…"


def with_story(book: ledger.Ledger, rows: list[Row]) -> list[Row]:
    """rows: as the ledger has them. Before anything is merged, because each was written down by its own kind, place and begin."""
    if not rows:
        return rows
    key_of = lambda row: (row["kind"], row["place"], row["since"])  # noqa: E731
    asked = {key_of(row) for row in rows}  # The page about one server asks for a few of three years.
    between = min(row["since"] for row in rows), max(row["since"] for row in rows)
    stories = {tuple(key): json.loads(data) for *key, data in book.read("SELECT kind, place, since, data FROM stories WHERE since >= ? AND since <= ?", between) if tuple(key) in asked}
    written: dict[tuple[str, str, float], dict[str, str]] = {}
    # A trouble can stand in the report about another one. The report that somebody changed last counts.
    for data in sorted((json.loads(data) for (data,) in book.read("SELECT data FROM incidents")), key=lambda data: data["last"]["time"]):
        texts = {name: _cut(data["texts"][name]["text"]) for name in TEXTS if data["texts"].get(name, {}).get("text")}
        written.update({key_of(row): texts for row in data["rows"] if texts})
    found = []
    for row in rows:
        steps, texts = care.checked_story(stories.get(key_of(row))), written.get(key_of(row), {})
        taken, by = None, ""
        for step in steps:
            if step["what"] == "released":  # Somebody pressed the wrong button, or could not do it after all.
                taken, by = None, ""
            elif step["what"] == "taken":
                taken, by = step["time"] if taken is None else taken, step["who"]
        found.append({
            **row, "id": care.trouble_id(*key_of(row)), "seen": row["since"], "told": min((step["time"] for step in steps if step["what"] == "told"), default=None), "taken": taken, "by": by,
            "paused": any(step["what"] == "paused" and step["time"] <= row["since"] + 60 for step in steps), **{name: texts.get(name, "") for name in TEXTS},
        })
    return found


def joined(one: Row, other: Row) -> Row:
    """What is known of two rows that are the same trouble, see report.without_twins(). one began first."""
    if "seen" not in one or "seen" not in other:
        return {}
    earliest = lambda name: min((row[name] for row in (one, other) if row[name] is not None), default=None)  # noqa: E731
    return {"told": earliest("told"), "taken": earliest("taken"), "by": other["by"] or one["by"], **{name: other[name] or one[name] for name in TEXTS}}


def numbers(rows: list[Row], begin: float) -> dict[str, Any]:
    """How long it took until somebody was told, took it, and solved it: {"middle", "longest"} in seconds. The mean would tell of one bad weekend only.

    rows: those of report.troubles(). Only urgent ones that began in this time and that D-aquila saw begin. What began in planned work is left out,
    because nobody was to be told, and so is what is over as soon as it happened.
    """
    urgent = [row for row in rows if row["since"] >= begin and row["kind"] != "aquila.off" and alerts.is_urgent(f"{row['kind']}:{row['place']}") and not alerts.happens_once(f"{row['kind']}:{row['place']}")]
    counted = [row for row in urgent if row["from"] == "watch" and not row["planned"] and not row["paused"] and not row.get("latest") and row["seen"] - row["since"] <= SEEN_LATE]

    def of(values: list[float]) -> dict[str, int] | None:
        return {"middle": round(statistics.median(values)), "longest": round(max(values))} if len(values) >= ENOUGH else None

    return {
        "number": len(counted), "left_out": len(urgent) - len(counted),
        "told": of([row["told"] - row["since"] for row in counted if row["told"] is not None]),
        # Who saw it on the screen first needed no time at all.
        "taken": of([max(0.0, row["taken"] - row["told"]) for row in counted if row["taken"] is not None and row["told"] is not None]),
        "solved": of([row["ended"] - row["since"] for row in counted if row["ended"] is not None]),
        "untold": sum(row["told"] is None for row in counted), "unnamed": sum(not row["by"] for row in counted),
    }
