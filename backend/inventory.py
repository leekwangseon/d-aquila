"""What the equipment adds up to: how many of each model, and which disks are in all of it. For the report "장비 현황"."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from backend.hardware import BOX, natural


Row = dict[str, Any]


def of_models(servers: Iterable[Row]) -> list[Row]:
    """`servers`: the rows of report.equipment(). Machines that differ in their GPUs are two kinds, whatever is written on the box."""
    found: dict[tuple[Any, ...], Row] = {}
    for row in servers:
        box = row["kind"] == BOX
        key = (box, row["vendor"], row["model"], row["cores"], row["memory_gb"], row["gpus"], row["gpu_model"])
        one = found.setdefault(key, {"box": box, **{name: row[name] for name in ("vendor", "model", "virtual", "cores", "memory_gb", "gpus", "gpu_model")}, "labels": []})
        one["labels"].append(row["label"])
    return sorted(({**one, "number": len(one["labels"])} for one in found.values()), key=lambda one: (one["box"], -one["number"], natural(f"{one['vendor']} {one['model']}")))


def of_disks(boxes: Iterable[Row] | None) -> list[Row]:
    """All disks that anybody can see, added up by model and size. `size` is None where the disk does not tell it."""
    found: dict[tuple[str, Any], Row] = {}
    for box in boxes or ():
        for bay in box["slots"]:
            if bay["state"] == "empty":
                continue
            size = bay.get("size") if isinstance(bay.get("size"), (int, float)) and bay.get("size") else None
            one = found.setdefault((str(bay.get("model") or ""), size), {"model": str(bay.get("model") or ""), "size": size, "number": 0, "failed": 0, "warn": 0, "places": set()})
            one["number"] += 1
            one["places"].add(box["name"])
            if bay["state"] in {"failed", "warn"}:
                one[bay["state"]] += 1
    return sorted(({**one, "places": sorted(one["places"], key=natural)} for one in found.values()), key=lambda one: (-one["number"], natural(one["model"]), one["size"] or 0))


def with_sums(equipment: Row, boxes: Iterable[Row] | None) -> Row:
    return {**equipment, "models": of_models(equipment["servers"]), "disks": of_disks(boxes)}
