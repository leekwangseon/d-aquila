"""The graphics cards and accelerators of all makers.

Every maker has an exporter of its own, with names of its own for the same things. They all stand in one table here, so the next one is one
more entry in it. A question to Prometheus is written once, with a gap for what is measured, and goes to those exporters that are there.
Nothing here asks anybody; d_aquila.py does that.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from backend.hardware import natural


Measure = tuple[tuple[str, float], ...]  # What it is called, and what makes our unit out of it. Of several names the first counts that a card has.


class Exporter(NamedTuple):
    usage: Measure  # Percent.
    heat: Measure  # Degrees Celsius.
    watts: Measure
    used: Measure  # Memory in MiB.
    whole: Measure
    server: str  # The label that names the server, for one that runs in a container.
    card: str  # The label that tells the cards of a server apart.
    model: str
    driver: str = ""  # The label with the version of the driver.
    faults: tuple[tuple[str, str], ...] = ()  # What it says of broken cards, and how devices.py calls that.


MIB = 1 / 1048576
EXPORTERS = {
    # NVIDIA: dcgm-exporter. A card that is cut into slices has no usage.
    "dcgm": Exporter(
        usage=(("DCGM_FI_DEV_GPU_UTIL", 1),), heat=(("DCGM_FI_DEV_GPU_TEMP", 1),), watts=(("DCGM_FI_DEV_POWER_USAGE", 1),),
        used=(("DCGM_FI_DEV_FB_USED", 1),), whole=(("(DCGM_FI_DEV_FB_USED + DCGM_FI_DEV_FB_FREE)", 1),),
        server="Hostname", card="gpu", model="modelName", driver="DCGM_FI_DRIVER_VERSION",
        faults=(("DCGM_FI_DEV_XID_ERRORS", "xid"), ("DCGM_FI_DEV_ROW_REMAP_FAILURE", "unrepaired")),
    ),
    # NVIDIA: nvidia_gpu_exporter, which asks nvidia-smi. It names its cards in nvidia_smi_gpu_info alone.
    "nvidia_smi": Exporter(
        usage=(("nvidia_smi_utilization_gpu_ratio", 100),), heat=(("nvidia_smi_temperature_gpu", 1),), watts=(("nvidia_smi_power_draw_watts", 1),),
        used=(("nvidia_smi_memory_used_bytes", MIB),), whole=(("nvidia_smi_memory_total_bytes", MIB),), server="", card="uuid", model="",
    ),
    # AMD: device-metrics-exporter. Newer cards only have the junction and the power of the package.
    "amd": Exporter(
        usage=(("gpu_gfx_activity", 1),), heat=(("gpu_edge_temperature", 1), ("gpu_junction_temperature", 1)),
        watts=(("gpu_package_power", 1), ("gpu_average_package_power", 1), ("gpu_power_usage", 1)),
        used=(("gpu_used_vram", 1),), whole=(("gpu_total_vram", 1),), server="hostname", card="gpu_id", model="card_model",
        faults=(("gpu_health", "health"),),
    ),
    # Intel: XPU Manager
    "intel": Exporter(
        usage=(("xpum_engine_ratio", 100),), heat=(('xpum_temperature_celsius{location="gpu"}', 1),), watts=(("xpum_power_watts", 1),),
        used=(), whole=(), server="node", card="uuid, dev_file", model="dev_name",
    ),
    # AMD: the collector "drm" of the node_exporter, which knows neither heat nor power.
    "drm": Exporter(
        usage=(("node_drm_gpu_busy_percent", 1),), heat=(), watts=(), used=(("node_drm_memory_vram_used_bytes", MIB),), whole=(("node_drm_memory_vram_size_bytes", MIB),),
        server="", card="card", model="",
    ),
}
# Tells which of them are there.
FIND = f'count by (__name__) ({{__name__=~"{"|".join(exporter.usage[0][0] for exporter in EXPORTERS.values())}"}})'
NAMES = "nvidia_smi_gpu_info"
FAULTS = {name: what for exporter in EXPORTERS.values() for name, what in exporter.faults}
UNIQUE_LABELS = ("UUID", "uuid", "serial_number")
SERVER_LABELS, MODEL_LABELS = (tuple(filter(None, (getattr(exporter, label) for exporter in EXPORTERS.values()))) for label in ("server", "model"))
NUMBER_LABELS = {"gpu": "NVIDIA", "gpu_id": "AMD", "card": "AMD", "dev_file": "Intel", "uuid": "NVIDIA"}  # What has the number of a card, and who made the cards that have it.
NOTHING = "(vector(0) > 1)"  # A question that never has an answer, for what nobody measures.
GAP = re.compile(r"\{(usage|heat|watts|used|whole)\}")
ALL = re.compile(r"\{every (usage|heat|watts|used|whole)\}")
HOW = re.compile(r"\b(avg|max|sum) by \(\{server\}\)")  # What a question makes out of the cards of a server.
ASKED = "asked_"  # The label that says of a row which exporter it is from, and what was made out of its cards.


def labelled(question: str, text: str) -> str:
    return f'label_replace({question}, "{ASKED}", "{text}", "instance", ".*")'


def labels_of_server(exporter: Exporter) -> str:
    return ", ".join(filter(None, ("instance", exporter.server)))


def labels_of_card(exporter: Exporter) -> str:
    return ", ".join(filter(None, ("instance", exporter.server, exporter.card, exporter.model)))


def times(number: float, question: str) -> str:
    return question if number == 1 else f"{number:.12g} * {question}"


def maker_of(exporter: Exporter) -> str:
    return NUMBER_LABELS[exporter.card.rpartition(", ")[2]]


class Cards:
    """The questions about cards, for the exporters that Prometheus knows. As long as none is known they are those for the most common one."""

    def __init__(self) -> None:
        self.there: list[str] = []

    def look(self, rows: Iterable[Mapping[str, Any]]) -> None:
        """rows: the answer to FIND. An exporter that was there once stays: the graphs still show what it said."""
        found = {str((row.get("metric") or {}).get("__name__")) for row in rows}
        self.there = [key for key, exporter in EXPORTERS.items() if key in self.there or exporter.usage[0][0] in found]

    def exporters(self) -> list[Exporter]:
        return [EXPORTERS[key] for key in self.there or ["dcgm"]]

    def every(self, what: str) -> str:
        """One row for each card of the cluster. Where two exporters for the same maker speak of the same server, the first one counts."""
        # A card can have several rows, one for each of its tiles or slices. Each has a part of the memory, but all have the watts of the whole card.
        whole_card = "sum" if what in {"used", "whole"} else "max"
        several = [(maker_of(exporter), [times(number, f"{whole_card} by ({labels_of_card(exporter)}) ({name})") for name, number in getattr(exporter, what)]) for exporter in self.exporters()]
        several = [(maker, names) for maker, names in several if names]
        if len(several) == 1:
            return several[0][1][0] if len(several[0][1]) == 1 else f"({' or '.join(several[0][1])})"
        by_maker: dict[str, list[str]] = {}
        for maker, names in several:
            by_maker.setdefault(maker, []).extend(f'label_replace({name}, "server_", "$1", "instance", "(.+?)(:[0-9]+)?")' for name in names)
        together = [f"({' or on (server_) '.join(names)})" for names in by_maker.values()]
        return f"({' or '.join(together)})" if together else NOTHING

    def ask(self, question: str) -> str:
        """Fill the gaps: {usage}, {heat}, {watts}, {used}, {whole} ask one exporter after the other, by the labels in {server} and {card}, and "{every usage}" all together."""
        question = ALL.sub(lambda match: self.every(match[1]), question)
        if not GAP.search(question):
            return question
        return " or ".join(query for exporter in self.exporters() for query in self.of_one(exporter, question)) or NOTHING

    @staticmethod
    def of_one(exporter: Exporter, question: str, unit: bool = True) -> list[str]:
        what = GAP.search(question)
        question = question.replace("{server}", labels_of_server(exporter)).replace("{card}", labels_of_card(exporter))
        return [times(number if unit else 1, question.replace(what[0], name)) for name, number in getattr(exporter, what[1])]

    def ask_apart(self, question: str) -> str:
        """Like ask(), for one number of each server over all its cards. A server can have cards of two makers, and then every row says whose it is, for of_each_server()."""
        what, how = GAP.search(question), HOW.search(question)
        if not what or sum(bool(getattr(exporter, what[1])) for exporter in self.exporters()) < 2:
            return self.ask(question)
        asked = []
        for exporter in self.exporters():
            key = next(key for key, one in EXPORTERS.items() if one is exporter)
            asked += [labelled(query, f"{key} {how[1]}") for query in self.of_one(exporter, question)]
            if how[1] == "avg":  # The mean of two makers needs to know of how many cards each of them is.
                asked += [labelled(query, f"{key} count") for query in self.of_one(exporter, question.replace("avg by", "count by"), unit=False)]
        return " or ".join(asked)

    def states(self) -> str:
        """Which cards are there, and what their exporters say of broken ones."""
        names, labels = [], ["__name__", "instance", *UNIQUE_LABELS]
        for exporter in self.exporters():
            names += [name.partition("{")[0] for name, _ in exporter.heat or exporter.usage] + [name for name, _ in exporter.faults]
            labels += [label.strip() for label in labels_of_card(exporter).split(",")]
        return f'max by ({", ".join(dict.fromkeys(labels))}) ({{__name__=~"{"|".join(names)}"}})'

    def drivers(self) -> list[tuple[str, str]]:
        """Questions for the version of the driver, each with the label that has it."""
        found = [(f"group by (instance, {exporter.server}, {exporter.driver}) ({exporter.heat[0][0]})", exporter.driver) for exporter in self.exporters() if exporter.driver]
        return found + ([(f"group by (instance, driver_version) ({NAMES})", "driver_version")] if "nvidia_smi" in self.there else [])


def of_each_server(rows: Iterable[Mapping[str, Any]], called: Callable[[Mapping[str, Any]], str]) -> Iterator[tuple[str, list[tuple[float, float]]]]:
    """Name of the server and its line, from the answer to Cards.ask_apart(). Where two exporters for the same maker speak of the same server, the first one counts. The cards of two makers are put together."""
    apart: dict[tuple[str, str], dict[str, dict[str, dict[float, float]]]] = {}  # (server, how) -> maker -> exporter -> line
    for row in rows:
        labels, line = row.get("metric", {}), [(float(when), float(text)) for when, text in row.get("values", [])]
        key, _, how = str(labels.get(ASKED) or "").partition(" ")
        if key in EXPORTERS:
            apart.setdefault((called(labels), how), {}).setdefault(maker_of(EXPORTERS[key]), {}).setdefault(key, {}).update(line)
        else:
            yield called(labels), line
    for (name, how), makers in apart.items():
        if how == "count":
            continue
        found: dict[float, list[tuple[float, float]]] = {}
        for maker, exporters in makers.items():
            line: dict[float, tuple[float, float]] = {}
            for key in sorted(exporters, key=list(EXPORTERS).index):
                cards = apart.get((name, "count"), {}).get(maker, {}).get(key, {})
                for when, value in exporters[key].items():
                    if math.isfinite(value):
                        line.setdefault(when, (value, cards.get(when, 1)))
            for when, value in line.items():
                found.setdefault(when, []).append(value)
        whole = {
            "avg": lambda values: sum(value * cards for value, cards in values) / sum(cards for _, cards in values),
            "sum": lambda values: sum(value for value, _ in values), "max": lambda values: max(value for value, _ in values),
        }[how]
        yield name, [(when, whole(values)) for when, values in sorted(found.items())]


def server_in(labels: Mapping[str, Any]) -> str:
    """The name that an exporter gives its server, "" where it gives none."""
    return next((str(labels[label]) for label in SERVER_LABELS if labels.get(label)), "")


Known = Mapping[str, Mapping[str, Any]]  # uuid -> what nvidia_smi_gpu_info says about the card


def short_uuid(labels: Mapping[str, Any]) -> str:
    return str(labels.get("uuid") or "").lower().removeprefix("gpu-")


def names_of_cards(rows: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """rows: the answer to NAMES."""
    return {short_uuid(labels): labels for labels in (row.get("metric") or {} for row in rows)}


def model_of(labels: Mapping[str, Any], known: Known = {}) -> str:
    return next((str(labels[label]) for label in MODEL_LABELS if labels.get(label)), "") or str(known.get(short_uuid(labels), {}).get("name") or "")


def whole_name(short: str, names: Iterable[str]) -> str:
    """Slurm often has only a short word for a card, like "a100", and a server that is off tells nothing else. Cards of the same kind elsewhere have the whole name. When two kinds fit, nobody knows."""
    plain = lambda text: re.sub(r"[\s_]+", " ", text).lower()
    fit = {name for name in names if re.search(rf"(?<![0-9a-z]){re.escape(plain(short))}(?![0-9a-z])", plain(name))} if short else set()
    return fit.pop() if len(fit) == 1 else short


def card_in(labels: Mapping[str, Any], known: Known = {}) -> str:
    """The number of a card, or whatever tells it from the others."""
    named = known.get(short_uuid(labels), {}).get("index")
    return str(named) if named else next((str(labels[label]).removeprefix("card") for label in NUMBER_LABELS if labels.get(label)), "0")


def maker_in(labels: Mapping[str, Any]) -> str:
    return next((maker for label, maker in NUMBER_LABELS.items() if labels.get(label)), "")


def numbered_on(cards: Mapping[tuple[str, str], Any]) -> dict[str, Any]:
    """(maker, number) -> card, as number -> card. Every maker counts from 0, so the cards of a second one in the same server go on behind those of the first."""
    found: dict[str, Any] = {}
    behind = 0
    for maker in ("", *dict.fromkeys(NUMBER_LABELS.values())):
        numbers = {number: card for (whose, number), card in cards.items() if whose == maker}
        found.update({str(behind + int(number)) if number.isdecimal() else number: card for number, card in numbers.items()})
        behind += max((int(number) + 1 for number in numbers if number.isdecimal()), default=0)
    return found


def unique_of(labels: Mapping[str, Any], known: Known = {}) -> str:
    """What stays with a card when the numbers move up, because one of them is gone."""
    unique = next((str(labels[label]) for label in UNIQUE_LABELS if labels.get(label)), "")
    return unique if re.fullmatch(r"[\w-]{4,64}", unique) and re.search(r"[1-9a-fA-F]", unique) else "gpu" + re.sub(r"[^\w.-]", "", card_in(labels, known))[:20]


# ---------------------------------------------------------------------------
# The cards of this server, from the Linux kernel. The driver of AMD writes down there how busy they are.
# ---------------------------------------------------------------------------

DRM = Path("/sys/class/drm")
LEAST_MEMORY = 2 << 30  # A chip with less only makes the picture of a screen.


def number_in(*places: Path) -> float | None:
    for place in places:
        try:
            return float(place.read_text(encoding="ascii", errors="replace"))
        except (OSError, ValueError):
            pass
    return None


def in_the_kernel(root: Path = DRM) -> list[dict[str, Any]]:
    """The cards of this server, with the same names as read_nvidia_smi() has."""
    try:
        places = sorted((place for place in root.iterdir() if re.fullmatch(r"card\d+", place.name)), key=lambda place: natural(place.name))
    except OSError:
        return []
    found = []
    for place in places:
        device = place / "device"
        busy, whole = number_in(device / "gpu_busy_percent"), number_in(device / "mem_info_vram_total")
        if busy is None or not whole or whole < LEAST_MEMORY:
            continue
        sensors = sorted((device / "hwmon").glob("hwmon*"))
        heat = number_in(*(sensor / name for sensor in sensors for name in ("temp1_input", "temp2_input")))
        watts = number_in(*(sensor / name for sensor in sensors for name in ("power1_average", "power1_input")))
        try:
            name = (device / "product_name").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            name = ""
        found.append({
            "index": len(found), "name": name or "AMD GPU", "utilization_percent": busy, "temperature_celsius": None if heat is None else round(heat / 1000, 1), "power_watts": None if watts is None else round(watts / 1e6, 1),
            "memory_total_mib": round(whole / 1048576), "memory_used_mib": round((number_in(device / "mem_info_vram_used") or 0) / 1048576),
        })
    return found


def summary(cards: list[dict[str, Any]]) -> dict[str, Any]:
    """None: there are cards, and none of them tells this."""
    def told(name: str) -> list[float]:
        return [card[name] for card in cards if card[name] is not None]

    use, heat, watts = told("utilization_percent"), told("temperature_celsius"), told("power_watts")
    nothing = None if cards else 0
    return {
        "count": len(cards),
        "avg_utilization_percent": round(sum(use) / len(use), 1) if use else nothing,
        "max_temperature_celsius": max(heat) if heat else nothing,
        "total_power_watts": round(sum(watts), 1) if watts else nothing,
        "memory_total_mib": sum(told("memory_total_mib")),
        "memory_used_mib": sum(told("memory_used_mib")),
    }
