"""One number for one thing.

The overview, the graphs, the list of servers, the racks, the live picture, the report and the screen of all clusters speak of the same
servers. So all of them ask with the questions that stand here, count every server once, and add up in the same way:

- How busy the processors are is a share of the time that was measured. "100 minus the idle time" is wrong right after a start, after a gap and
  after a restart of Prometheus: the time from which nothing is known would count as work.
- Waiting for a disk (iowait) is rest, as in top and in every other place where Linux shows this.
- The mean of the cluster is one of its nodes, every core counting the same. A storage or login server would make a busy cluster look idle.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Mapping

from backend import network


TARGET = "instance, job"  # Two jobs can ask the same exporter. They stay apart until somebody looks which server it is.
NOW, WIDER = "2m", "5m"  # What "now" means. The wider one is for a Prometheus that asks only every other minute.


def busy(window: str) -> str:
    """How busy the processors of each server are, in percent.

    The rate of a counter is too small where a part of the window is unknown, for all processors and kinds of work alike. How much too small shows
    one processor: all that it did, idle time included, is exactly the time. To add that up for all of them would cost eight times as much.
    """
    rest = f'sum by ({TARGET}) (rate(node_cpu_seconds_total{{mode=~"idle|iowait"}}[{window}]))'
    time = f'(count by ({TARGET}) (node_cpu_seconds_total{{mode="idle"}}) * sum by ({TARGET}) (rate(node_cpu_seconds_total{{cpu="0"}}[{window}])))'
    return f"100 * (1 - {rest} / {time})"


def traffic(way: str, window: str) -> str:
    return f"sum by ({TARGET}) ({network.rate_query(way, window)})"


def questions(window: str = NOW) -> dict[str, str]:
    return {
        "cpu": busy(window), "cores": f'count by ({TARGET}) (node_cpu_seconds_total{{mode="idle"}})',
        "memory_total": f"max by ({TARGET}) (node_memory_MemTotal_bytes)", "memory_free": f"max by ({TARGET}) (node_memory_MemAvailable_bytes)",
        "uptime": f"max by ({TARGET}) (node_time_seconds - node_boot_time_seconds)",  # By the clock of the server itself, which may be wrong.
        "rx": traffic("receive", window), "tx": traffic("transmit", window), "link": network.LINK_QUERY,
    }


Target = tuple[str, str]
Numbers = dict[str, float]


def of_servers(answers: Mapping[str, Mapping[Target, float]], names: Mapping[Target, str]) -> dict[str, Numbers]:
    """Name of the server -> its numbers. answers: for each question what every exporter says. One that is asked by two jobs counts once, with the numbers of only one of them."""
    exporters: dict[Target, Numbers] = {}
    for key, rows in answers.items():
        for target, value in rows.items():
            exporters.setdefault(target, {})[key] = value
    servers: dict[str, Numbers] = {}
    for target in sorted(exporters, key=lambda target: (-len(exporters[target]), target)):
        if names.get(target):
            servers.setdefault(names[target], exporters[target])
    return servers


def mean(rows: Iterable[tuple[float | None, float | None]]) -> float | None:
    """rows: value and weight. None when nobody knows a value."""
    known = [(value, weight) for value, weight in rows if value is not None and weight]
    return sum(value * weight for value, weight in known) / sum(weight for _, weight in known) if known else None


def together(servers: Mapping[str, Numbers], counts: Container[str] | None = None) -> dict[str, float | None]:
    """The mean of the servers that count, and what all of them send and receive. None: nobody measured it."""
    chosen = [numbers for name, numbers in servers.items() if counts is None or name in counts]
    sized = [numbers for numbers in chosen if numbers.get("memory_total") and "memory_free" in numbers]
    whole = sum(numbers["memory_total"] for numbers in sized)
    used = sum(max(numbers["memory_total"] - numbers["memory_free"], 0.0) for numbers in sized)

    def of_all(key: str) -> float | None:
        known = [numbers[key] for numbers in servers.values() if key in numbers]
        return sum(known) if known else None

    return {
        "cpu": mean((numbers.get("cpu"), numbers.get("cores")) for numbers in chosen), "memory": 100 * used / whole if whole else None,
        "memory_measured": whole or None, "memory_used": used if whole else None, **{key: of_all(key) for key in ("rx", "tx", "link")},
    }


def of_cards(servers: Mapping[str, Mapping[str, Mapping[str, float]]], counts: Container[str] | None = None) -> dict[str, float | None]:
    """servers: the graphics cards of each, as the racks show them. How busy they are is about those of the nodes, watts and heat about every card."""
    everything = [card for cards in servers.values() for card in cards.values()]
    usage = [card["usage"] for name, cards in servers.items() if counts is None or name in counts for card in cards.values() if card.get("usage") is not None]
    heat, watts = ([card[key] for card in everything if card.get(key) is not None] for key in ("temp", "watts"))
    return {
        "count": len(everything), "used": sum(value > 0 for value in usage), "usage": sum(usage) / len(usage) if usage else None,
        "heat": max(heat, default=None), "watts": sum(watts) if watts else None,
    }
