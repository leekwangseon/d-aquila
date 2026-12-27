"""Whether it is time to add more: how often the cluster was full, and whether anybody had to wait for it.

The word is about money, so every doubt goes against it: "모자람" needs two reasons, and what nobody measured is "모름".
How many servers to buy and what they cost is never said. Only numbers come in here, see room_for() in report.py.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple


Row = dict[str, Any]

# Percent. That much given to jobs, or that much of the memory in use, is full.
FULL = 95
# Percent of the time, of the jobs or of the servers that is often, and what is no more than now and then.
OFTEN, AT_TIMES = 20, 5
# Without Slurm nobody knows what was given to whom. Then use itself has to tell: so much is busy, and busy for so much of the time is too little for the work.
BUSY, MOSTLY = 90, 50
# Percent of the jobs that ended because their memory was not enough.
OUT_OF_MEMORY = 5
# Percent. What jobs were given above what they used.
IDLE = 30
# Fewer days or fewer jobs than these say nothing.
LEAST_DAYS, LEAST_JOBS = 14, 20
# Seconds. A server that stands drained for longer was forgotten, and a job that waits longer than this waited long.
FORGOTTEN, LONG_WAIT = 7 * 86400, 3600

THINGS = {"gpu": "GPU", "cpu": "CPU", "memory": "메모리", "storage": "저장 공간", "power": "UPS와 랙 전원"}
WORDS = {"enough": "넉넉함", "tight": "빠듯함", "short": "모자람", "unknown": "모름"}


def share(part: float, whole: float) -> int:
    """A whole percent. The word goes by the number that people read, so there is no "20 %" that is less than 20."""
    return round(100 * part / whole)


def table(days: int, rows: Iterable[Row], first: list[str], jobs: bool) -> Row:
    """rows: those of the functions below, in the order of THINGS. days: how many of the time are known. jobs: whether Slurm says what was given to whom."""
    if days < LEAST_DAYS:
        return {"rows": [], "first": [], "notes": [f"아직 판단하기 이릅니다. 기록이 있는 날이 {LEAST_DAYS}일은 되어야 하는데 이 기간에는 {days}일뿐입니다."]}
    rows = [{"thing": THINGS[row["code"]], **row} for row in rows]
    judged = {row["code"] for row in rows}
    notes = []
    if jobs and judged & {"gpu", "cpu"}:
        notes = [
            f"꽉 찬 시간은 {FULL}% 이상 작업에 준 시간입니다. 꽉 찬 시간이 {OFTEN}% 이상이고 한 시간 넘게 기다린 작업도 {OFTEN}% 이상일 때만 '모자람'입니다.",
            "빈자리를 급하지 않은 작업으로 채우는 파티션이 있으면 실제보다 꽉 찬 것처럼 보입니다. 그때는 이 표만으로 사지 마세요.",
        ]
    elif judged & {"gpu", "cpu"}:
        notes = [f"바쁜 시간은 사용률이 {BUSY}% 이상인 시간입니다. {OFTEN}% 이상이면 '빠듯함', {MOSTLY}% 이상이면 '모자람'입니다."]
    return {"rows": rows, "first": first, "notes": notes}


def row_of(code: str, word: str, numbers: list[str], why: str, waits: bool = False) -> Row:
    """waits: there was enough, but jobs waited or failed all the same. That is no reason to buy anything, and what they asked for has to be looked at."""
    return {"code": code, "word": word, "numbers": numbers, "why": why, "waits": waits}


def of_a_part(row: Row, known: int, days: int) -> Row:
    """known: on how many of the days it was measured. Less than half of them say nothing about the whole time that would be worth money."""
    if row["word"] == "unknown" or 2 * known >= days:
        return row
    row = {**row, "numbers": [*row["numbers"], f"{days}일 가운데 {known}일의 기록"]}
    return {**row, "word": "tight", "why": "잰 동안에는 모자랐지만, 이 기간의 절반도 재지 못했습니다. 더 지켜본 뒤에 판단하세요."} if row["word"] == "short" else row


class Given(NamedTuple):
    """What jobs had of the GPUs or CPUs."""

    hours: Sequence[tuple[float, float]]  # Percent that was given in every known hour, and percent that no job could use.
    days: int  # On so many days that is known,
    waited: tuple[int, int] | None  # and so many of the jobs of these days waited long, of how many. None: nobody knows.


def by_jobs(given: dict[str, Given]) -> list[Row]:
    """GPU and CPU where Slurm gives them to jobs."""
    enough = {code: one.hours if one.days >= LEAST_DAYS else () for code, one in given.items()}
    full = {code: share(sum(value >= FULL for value, _ in hours), len(hours)) if hours else None for code, hours in enough.items()}
    # With what nobody could use it may have been full more often. Then there was not surely room.
    most = {code: share(sum(value + away >= FULL for value, away in hours), len(hours)) if hours else 0 for code, hours in enough.items()}
    rows = []
    for code, often in full.items():
        waited = given[code].waited
        long = share(*waited) if waited and waited[1] >= LEAST_JOBS else None
        numbers = [*([f"꽉 찬 시간 {often}%"] if often is not None else []), *([f"한 시간 넘게 기다린 작업 {long}%"] if long is not None else [])]
        # Only what is known for about the same time can be what these jobs waited for.
        others = [THINGS[other] for other, value in full.items() if other != code and (value or 0) >= OFTEN and 2 * given[other].days >= given[code].days]
        waiting = long is not None and long >= OFTEN
        if often is None:
            rows.append(row_of(code, "unknown", numbers, "작업에 얼마나 주었는지 잰 기록이 적어서 알 수 없습니다."))
        elif often >= OFTEN and waiting:
            rows.append(row_of(code, "short", numbers, "꽉 찬 때도 많았고, 오래 기다린 작업도 많았습니다. 늘리는 것을 검토할 때입니다."))
        elif often >= OFTEN and long is None:
            rows.append(row_of(code, "tight", numbers, "꽉 찬 때가 많았습니다. 작업이 얼마나 기다렸는지는 기록이 적어서 알 수 없습니다."))
        elif often >= OFTEN:
            rows.append(row_of(code, "tight", numbers, "꽉 찬 때는 많았지만, 오래 기다린 작업은 많지 않았습니다. 아직은 지켜보면 됩니다."))
        elif most[code] >= OFTEN and long is None:
            rows.append(row_of(code, "unknown", numbers, "서버의 일부를 쓸 수 없던 때가 많아서, 자리가 있었는지 알 수 없습니다."))
        elif most[code] >= OFTEN and waiting:
            rows.append(row_of(code, "tight", numbers, "오래 기다린 작업이 많습니다. 서버의 일부를 쓸 수 없던 때도 많아서, 자리가 있었는지는 알 수 없습니다. 점검 중이거나 꺼진 서버부터 확인하세요."))
        elif most[code] >= OFTEN:
            rows.append(row_of(code, "enough", numbers, "오래 기다린 작업이 많지 않았습니다."))
        elif waiting and others:
            rows.append(row_of(code, "enough", numbers, f"자리가 있었으니 늘릴 이유가 아닙니다. 작업은 꽉 찬 {others[0]}를 기다렸을 수 있습니다."))
        elif waiting and often >= AT_TIMES:
            rows.append(row_of(code, "tight", numbers, "가끔 꽉 찼고, 오래 기다린 작업이 많았습니다. 덜 바쁜 때로 옮길 수 있는 작업이 있는지부터 보세요."))
        elif waiting:
            rows.append(row_of(code, "enough", numbers, "자리가 있었는데도 오래 기다린 작업이 많습니다. 늘릴 이유가 아닙니다. 작업이 요청한 크기와 파티션의 제한을 확인하세요.", waits=True))
        else:
            rows.append(row_of(code, "enough", numbers, "꽉 찬 때도, 오래 기다린 작업도 많지 않았습니다." if long is not None else "꽉 찬 때가 많지 않았습니다."))
    return rows


def by_use(code: str, busy: tuple[int, int], mean: float | None, days: int) -> Row:
    """GPU or CPU without Slurm. busy: in how many hours of all servers together it was busy, of how many that are known. days: on how many days."""
    if days < LEAST_DAYS or not busy[1] or mean is None:
        return row_of(code, "unknown", [], "사용률을 잰 기록이 적어서 알 수 없습니다.")
    often = share(*busy)
    numbers = [f"바쁜 시간 {often}%", f"평균 사용률 {round(mean)}%"]
    if often >= MOSTLY:
        return row_of(code, "short", numbers, "절반이 넘는 시간 동안 바빴습니다. 늘리는 것을 검토할 때입니다.")
    if often >= OFTEN:
        return row_of(code, "tight", numbers, "바쁜 때가 많았습니다. 덜 바쁜 서버나 시간으로 옮길 수 있는 일이 있는지부터 보세요.")
    return row_of(code, "enough", numbers, "바쁜 때가 많지 않았습니다.")


def of_memory(days: Iterable[tuple[int, int]], mean: float | None, failed: tuple[int, int] | None) -> Row:
    """days: of each server on how many days its memory was nearly full, of how many that are known. failed: jobs whose memory was not enough, of all. None: there is no Slurm."""
    known = [share(*pair) for pair in days if pair[1] >= LEAST_DAYS]
    if not known:
        return row_of("memory", "unknown", [], "메모리를 잰 기록이 적어서 알 수 없습니다.")
    full = sum(often >= OFTEN for often in known)
    many = share(full, len(known)) >= OFTEN
    lost = share(*failed) if failed and failed[1] >= LEAST_JOBS else None
    numbers = [f"자주 가득 찬 서버 {len(known)}대 가운데 {full}대", *([f"메모리가 모자라 끝난 작업 {lost}%"] if lost is not None else [f"평균 사용률 {round(mean)}%"] if mean is not None else [])]
    if many and (lost or 0) >= OUT_OF_MEMORY:
        return row_of("memory", "short", numbers, "메모리가 자주 가득 찬 서버도, 메모리가 모자라 끝난 작업도 많았습니다. 늘리는 것을 검토할 때입니다.")
    if many and failed is None and (mean or 0) >= BUSY:
        return row_of("memory", "short", numbers, "메모리를 거의 늘 가득 쓰고 있었습니다. 늘리는 것을 검토할 때입니다.")
    if many:
        return row_of("memory", "tight", numbers, "메모리가 자주 가득 찬 서버가 많습니다. 그 서버에서 무엇이 메모리를 쓰는지부터 확인하세요.")
    if (lost or 0) >= OUT_OF_MEMORY:
        return row_of("memory", "enough", numbers, "메모리가 모자라 끝난 작업이 많지만 서버에는 메모리가 남아 있었습니다. 늘릴 이유가 아닙니다. 그 작업이 메모리를 더 요청하게 하세요.", waits=True)
    return row_of("memory", "enough", numbers, "메모리가 자주 가득 찬 서버가 많지 않았습니다.")


def of_storage(places: Sequence[Row], full: str, close: str) -> Row:
    """full, close: the names of the places that the advice of the report calls full, and of those that are nearly full or fill quickly."""
    fullest = max(places, key=lambda row: row["percent"])
    soon = min((row for row in places if row["full_in"] is not None), key=lambda row: row["full_in"], default=None)
    known = any(row["per_day"] is not None for row in places)
    numbers = [f"가장 많이 찬 곳: {fullest['place']} {round(fullest['percent'])}%", f"{soon['full_in']}일 뒤에 가득 참: {soon['place']}" if soon else "3년 안에 가득 차지 않음" if known else "언제 가득 차는지는 모름"]
    if full:
        return row_of("storage", "short", numbers, f"{full}: 거의 다 찼습니다. 지우거나 옮길 파일이 없으면 늘려야 합니다.")
    if close:
        return row_of("storage", "tight", numbers, f"{close}: 많이 찼거나 빨리 차고 있습니다. 지우거나 옮길 수 있는 파일부터 찾으세요.")
    return row_of("storage", "enough", numbers, "곧 가득 찰 곳이 없습니다.")


def of_power(most: float, mean: float | None, over: str, close: str) -> Row:
    """The load of the UPS and of the power strips. over: the names of those that carried more than they can, close: of those with little room."""
    numbers = [f"가장 높은 부하 {round(most)}%", *([f"평균 부하 {round(mean)}%"] if mean is not None else [])]
    if over:
        return row_of("power", "short", numbers, f"{over}: 견딜 수 있는 것보다 많이 쓴 때가 있었습니다. 서버를 더 연결하지 말고 부하를 나누거나 전원을 늘리세요.")
    if close:
        return row_of("power", "tight", numbers, f"{close}: 여유가 적습니다. 서버를 더 연결하려면 전원부터 늘려야 합니다.")
    return row_of("power", "enough", numbers, "부하가 높았던 때가 없습니다.")


def before_buying(given: float | None, used: float | None, days: int, drained: list[str], names: str) -> list[str]:
    """What is there already and does nothing. days: on how many days somebody saw both what was given and what was used."""
    found = []
    if given is not None and used is not None and days >= LEAST_DAYS and given - used >= IDLE:
        found.append(f"사용률까지 함께 잰 {days}일 동안, 작업에 준 GPU는 평균 {round(given)}%인데 실제로 쓴 것은 {round(used)}%입니다. GPU를 받아 놓고 쓰지 않는 작업부터 찾으세요.")
    if drained:
        found.append(f"{names}: 일주일 넘게 점검 상태인 서버가 {len(drained)}대 있습니다. 다시 쓰게 하면 그만큼 늘어납니다.")
    return found


def advised(capacity: Row, word: str, waits: bool = False) -> list[Row]:
    """The lines for the advice of the report. Storage and power have lines of their own there."""
    rows = [row for row in capacity["rows"] if row["word"] == word and row["waits"] == waits and row["code"] in ("gpu", "cpu", "memory")]
    return [{"servers": [], "count": 0, "thing": row["thing"], "why": row["why"]} for row in rows]
