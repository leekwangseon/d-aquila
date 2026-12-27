"""What D-aquila cannot see any more. An alarm that does not come means "all is well" to people, so they have to hear of it when nobody looks.

A question that gets no answer leaves everything as it was. For a minute that is right: a server is busy. After a while it is not.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from backend.alerts import Findings, Problem


# So long nobody hears of it. A server that is started again, or an update, takes some minutes.
PATIENCE = 900
# And so new an answer has to be until it counts as seen again. A look takes place every half minute.
SEEN = 120

BUSY = "D-aquila가 설치된 서버가 너무 바쁘지 않은지, 멈춘 디스크가 없는지, D-aquila의 로그에 오류가 없는지 확인하세요."
# What it is called, and what to do about it.
PLACES = {
    "servers": ("서버와 Slurm", BUSY),
    "space": ("저장 공간", BUSY),
    "spaces": ("다른 서버의 저장 공간", "Prometheus가 답은 하지만 이 값만 주지 못합니다. Prometheus가 있는 서버가 너무 바쁘지 않은지 확인하세요."),
    "lustre": ("Lustre 저장소", "D-aquila가 설치된 서버에서 lctl 명령이 답하는지 확인하세요."),
    "disks": ("디스크 상태", BUSY),
    "parts": ("서버 부품", BUSY),
    "devices": ("GPU와 네트워크 연결", BUSY),
    "inside": ("서버의 서비스와 폴더", BUSY),
    "signs": ("메모리 오류와 전송 오류", BUSY),
    "clusters": ("다른 클러스터", BUSY),
    "gear": ("스위치와 전원 장치", BUSY),
    "services": ("서비스와 정기 작업", BUSY),
}


def judge(ages: Mapping[str, float], now: float, when: Callable[[float], str]) -> Findings:
    """ages: how many seconds ago each of these was seen for the last time. What is not in there is not looked at, or somebody else tells about it."""
    found = Findings()
    for name, (label, todo) in PLACES.items():
        place, age = f"sight {name} weak", ages.get(name)
        if age is None:
            continue
        if age >= PATIENCE:
            since = now - age
            detail = f"{when(since)}부터 새로 확인하지 못했습니다. 그동안 여기에 문제가 생겨도 알려 드리지 못합니다. {todo}"
            found.bad.append(Problem("aquila.trouble", place, f"D-aquila가 확인하지 못함: {label}", detail, since))
        elif age < SEEN:
            found.good.add(f"aquila.trouble:{place}")
    return found
