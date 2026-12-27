"""Why a disk is not well, in the words of the screens.

Arrays, boards, enclosures, Linux and scripts/disk-states.py each say it in their own English, and join several reasons
with ", ". Here they become Korean like every other text of the server, joined with " · ", so that the page and the mails
can say each of them in the language of the reader. What nobody foresaw stays as it was said.
"""

from __future__ import annotations

import re
from collections.abc import Callable


MARKED, USELESS, OFF, LIGHT, GONE = "고장으로 표시됨", "쓸 수 없음", "관리자가 사용을 멈춤", "고장 표시등이 켜짐", "디스크가 없음"

WORDS = {
    # Whoever used to know it says nothing.
    "not listed": "목록에 없음", "not in the list of disks": "디스크 목록에 없음", "no news": "새 소식 없음", "the server is off": "서버가 꺼져 있음",
    "no word about its health": "상태를 알려 주지 않음", "its health is only read when the server starts": "상태는 서버를 켤 때만 확인됨",
    "the BMC says nothing about it": "관리 보드가 상태를 알려 주지 않음", "the BMC names two disks for this bay": "관리 보드가 이 슬롯에 디스크가 두 개 있다고 함",
    "this server does not see the disk": "이 서버에서 보이지 않는 디스크", "the server has just started and has not found this disk yet": "서버를 막 켜서 아직 찾지 못함",
    "so nobody knows whether a pool has trouble with this disk": "이 디스크를 쓰는 곳에 문제가 있는지 알 수 없음", "the tool of the RAID controller": "RAID 컨트롤러의 프로그램",
    "md says nothing": "Linux RAID가 상태를 알려 주지 않음", "the controller says nothing": "컨트롤러가 상태를 알려 주지 않음",
    "Linux says nothing": "Linux가 상태를 알려 주지 않음", "the enclosure says nothing": "디스크 상자가 상태를 알려 주지 않음",
    "only the tool of the RAID controller can see this disk": "RAID 컨트롤러의 프로그램으로만 볼 수 있음", "and it did not answer or is not installed": "그 프로그램이 없거나 답하지 않음",
    # It is broken, or somebody took it away.
    "warn": "이상 징후가 있음", "rebuild": "복구 중", "rebuilding": "복구 중", "unrecoverable": "복구할 수 없음", "failed due to predictive spare activation": "고장 조짐이 있어 예비 디스크로 바뀜",
    "communication failure": "통신이 되지 않음", "carrier communication failure": "디스크를 끼우는 틀과 통신이 되지 않음",
    "failed": MARKED, "faulty": MARKED, "faulted": MARKED, "bad": MARKED, "unconfigured bad": MARKED, "hardware failure": "하드웨어 고장", "external device fault": "외부 장치 고장",
    "the enclosure found a fault": "디스크 상자가 고장을 알림", "its fault light is on": LIGHT, "fault light": LIGHT,
    "missing": GONE, "missing device": GONE, "removed": GONE, "taken out": "디스크가 빠져 있음", "was missing before": "전에 사라진 적이 있음",
    "taken offline": OFF, "switched off by somebody": OFF, "offline": "오프라인 상태", "blocked": "막혀 있음", "timed out": "제때 답하지 않음",
    "unavailable": USELESS, "unusable": USELESS, "the array cannot use it": USELESS, "the array has given it up": "저장소 장비가 더 이상 쓰지 않음",
    "cannot open": "열 수 없음", "Linux cannot read its size": "Linux가 크기를 읽지 못함", "invalid label": "디스크에 적힌 정보가 올바르지 않음",
    "corrupted data": "데이터가 손상됨", "insufficient replicas": "남은 복사본이 부족함", "degraded": "온전하지 않음", "read-only": "읽기만 됨",
    # It still works, but not for long.
    "predicted failure": "곧 고장 날 것으로 보임", "predictive fail": "곧 고장 날 것으로 보임", "wants to be replaced": "교체가 필요함", "too many errors": "오류가 너무 많음", "medium errors": "읽지 못하는 곳이 있음",
    "write errors": "쓰기 오류가 있음", "recovered errors": "오류가 있었지만 복구됨", "experienced I/O failures": "읽기나 쓰기에 실패함",
    "one of its SMART values is below its limit": "SMART 값 하나가 기준보다 낮음", "its reliability is degraded": "안정성이 떨어짐", "its spare blocks run out": "예비 공간이 거의 없음",
    "too hot or too cold": "온도가 너무 높거나 낮음", "too hot": "온도가 너무 높음", "its backup for a power cut failed": "정전에 대비한 전원이 고장 남", "its persistent memory is read-only": "영구 메모리가 읽기만 됨",
    "the SSD is worn out": "SSD 수명이 다함", "the SSD is nearly worn out": "SSD 수명이 거의 다함",
    # It is not a part of anything, or not yet.
    "waits to be filled": "복구를 기다림", "the rebuild failed": "복구하지 못함", "left over from a disk group": "예전 디스크 그룹에서 쓰던 디스크",
    "foreign: it belongs to another RAID": "다른 RAID에서 쓰던 디스크", "unsupported": "지원하지 않는 디스크", "not supported": "지원하지 않는 디스크",
    "size not valid": "크기가 맞지 않음", "non authentic drive": "정품으로 확인되지 않음", "erase failed": "내용을 지우지 못함", "erase aborted": "내용을 지우다가 멈춤",
    "shielded: the controller examines it": "컨트롤러가 검사하는 중", "is being erased": "내용을 지우는 중",
}

# With something in between. The first one that fits counts.
SENTENCES: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...] = (
    (re.compile(r"the whole box is gone since (.+)"), lambda said: f"상자 전체가 {said[1]}부터 보이지 않음"),
    (re.compile(r"gone since (.+)"), lambda said: f"{said[1]}부터 보이지 않음"),
    (re.compile(r"not listed since (.+)"), lambda said: f"{said[1]}부터 목록에 없음"),
    (re.compile(r"no news since (.+)"), lambda said: f"{said[1]}부터 새 소식 없음"),
    (re.compile(r"(.+) has not answered since (.+)"), lambda said: f"{said[2]}부터 {one(said[1])} 응답 없음"),
    (re.compile(r"(.+) does not answer"), lambda said: f"{said[1]} 응답 없음"),
    (re.compile(r"at the same time as (\d+) others?"), lambda said: f"다른 디스크 {said[1]}개와 동시에"),
    (re.compile(r"(\S+) read errors?"), lambda said: f"읽기 오류 {said[1]}번"),
    (re.compile(r"(\S+) write errors?"), lambda said: f"쓰기 오류 {said[1]}번"),
    (re.compile(r"(\S+) checksum errors?"), lambda said: f"체크섬 오류 {said[1]}번"),
    (re.compile(r"(\S+) media errors?"), lambda said: f"미디어 오류 {said[1]}번"),
    (re.compile(r"(\d+)% of its life is used"), lambda said: f"정해진 수명의 {said[1]}%를 씀"),
    (re.compile(r"was thrown out of (.+?): (.+)"), lambda said: f"{said[1]}에서 빠짐: {one(said[2])}"),
    (re.compile(r"(.+) is not here any more"), lambda said: f"{said[1]}: 지금 이 서버에 없음"),
    (re.compile(r"and it called this disk broken: (.+)"), lambda said: f"그때 이 디스크를 고장으로 봄: {one(said[1])}"),
    (re.compile(r"(.+) has trouble with a volume of the RAID controller"), lambda said: f"{said[1]}: RAID 컨트롤러의 볼륨에 문제가 있음"),
    (re.compile(r"and nobody can tell which disk that is: (.+)"), lambda said: f"어느 디스크인지 알 수 없음: {one(said[1])}"),
    (re.compile(r"(.+) misses the disk that had this name: (.*)"), lambda said: f"{said[1]}에서 이 이름의 디스크를 찾지 못함: {one(said[2])}"),
    (re.compile(r"(.+) lost it for a moment and has to be mounted again"), lambda said: f"{said[1]} 연결이 잠시 끊겨 다시 마운트해야 함"),
    (re.compile(r"the BMC cannot read it \(no answer\)"), lambda said: "관리 보드가 읽지 못함 (답이 없음)"),
    (re.compile(r"the BMC cannot read it \(not allowed\)"), lambda said: "관리 보드가 읽지 못함 (권한이 없음)"),
    (re.compile(r"the BMC cannot read it \(HTTP (.+)\)"), lambda said: f"관리 보드가 읽지 못함 (HTTP {said[1]})"),
    (re.compile(r"Linux says (.+)"), lambda said: f"Linux가 알려 준 상태: {said[1]}"),
    (re.compile(r"(?:the enclosure) says (.+)"), lambda said: f"디스크 상자가 알려 준 상태: {said[1]}"),
    (re.compile(r"the controller says (.+)"), lambda said: f"컨트롤러가 알려 준 상태: {said[1]}"),
    (re.compile(r"ZFS says (.+)"), lambda said: f"ZFS가 알려 준 상태: {said[1]}"),
    (re.compile(r"md says (.+)"), lambda said: f"Linux RAID가 알려 준 상태: {said[1]}"),
    (re.compile(r'says "(.*)"'), lambda said: f"알려 준 상태: {said[1]}"),
    (re.compile(r"RAID status (.+)"), lambda said: f"RAID 상태: {said[1]}"),
    (re.compile(r"health (.+)"), lambda said: f"건강 상태: {said[1]}"),
    (re.compile(r"state (.+)"), lambda said: f"동작 상태: {said[1]}"),
    (re.compile(r"status (.+)"), lambda said: f"상태: {said[1]}"),
    (re.compile(r"light (.+)"), lambda said: f"표시등: {said[1]}"),
)


def one(reason: str) -> str:
    if reason in WORDS:
        return WORDS[reason]
    for pattern, sentence in SENTENCES:
        said = pattern.fullmatch(reason)
        if said:
            return sentence(said)
    return reason


def behind(card: str) -> str:
    """Why nobody would hear of it when one of these disks breaks."""
    return f"디스크가 RAID 컨트롤러({card}) 뒤에 있어서, 고장 나도 알려 드리지 못합니다."


# HPE warns of older firmware of this small card to start from: whoever only reads through the board can do harm while its disks are rebuilt (a00117194en_us).
DELICATE = "NS204"


def to_see_it(card: str, tool: str, why: str, board: str | None, file: str, delicate: bool = False) -> str:
    """What to do about the disks behind a card, see hidden_by() in scripts/disk-states.py. "board" is how the last look at the board management of this server
    ended: None is a server without an account for it, and "" one that nobody has looked at yet. "file" is the one for these accounts, and "delicate" is a server
    that has a DELICATE card, be it this one or another."""
    if board == "":
        return "서버 관리 보드(BMC: iDRAC, iLO 등)를 처음 읽고 있습니다. 몇 분 뒤에 저절로 나옵니다."
    if tool and why == "silent":
        return f"RAID 컨트롤러의 프로그램({tool})이 답하지 않습니다. 그 서버에서 이 프로그램이 실행되는지 확인하세요."
    if board in (None, "refused") and not tool and (delicate or DELICATE in card):
        return (
            "먼저 그 서버의 NS204i 부팅 카드의 펌웨어가 1.0.14.1055 이상인지 확인하세요. 그보다 낮으면 디스크를 복구하는 동안 관리 보드로 읽기만 해도 데이터가 어긋날 수 있다고 HPE가 알렸습니다. "
            f"그다음 서버 관리 보드(iLO)의 계정을 D-aquila 서버의 {file} 파일에 적으세요.")
    if board == "refused":
        if tool:
            return f"서버 관리 보드(BMC: iDRAC, iLO 등)가 로그인을 거절합니다. D-aquila 서버의 {file} 파일에 적은 계정과 비밀번호가 맞는지, 그 계정에 웹 로그인 권한이 있는지 확인하세요. 그 서버에 RAID 컨트롤러의 프로그램({tool})을 설치해도 됩니다."
        return f"서버 관리 보드(BMC: iDRAC, iLO 등)가 로그인을 거절합니다. D-aquila 서버의 {file} 파일에 적은 계정과 비밀번호가 맞는지, 그 계정에 웹 로그인 권한이 있는지 확인하세요."
    if board == "silent":
        if tool:
            return f"서버 관리 보드(BMC: iDRAC, iLO 등)가 답하지 않습니다. D-aquila 서버의 {file} 파일에 적은 주소와 관리 보드의 네트워크를 확인하세요. 그 서버에 RAID 컨트롤러의 프로그램({tool})을 설치해도 됩니다."
        return f"서버 관리 보드(BMC: iDRAC, iLO 등)가 답하지 않습니다. D-aquila 서버의 {file} 파일에 적은 주소와 관리 보드의 네트워크를 확인하세요."
    if tool and board is None and not delicate:
        return f"그 서버에 RAID 컨트롤러의 프로그램({tool})을 설치하거나, 서버 관리 보드(BMC: iDRAC, iLO 등)의 계정을 D-aquila 서버의 {file} 파일에 적으세요. 몇 분 뒤에 저절로 나옵니다."
    if tool:
        return f"그 서버에 RAID 컨트롤러의 프로그램({tool})을 설치하세요. 몇 분 뒤에 저절로 나옵니다."
    if board is None:
        return f"서버 관리 보드(BMC: iDRAC, iLO 등)의 계정을 D-aquila 서버의 {file} 파일에 적으세요. 몇 분 뒤에 저절로 나옵니다."
    return "서버 관리 보드(BMC: iDRAC, iLO 등)도 이 디스크를 알려 주지 않습니다. 그 서버의 표시등이나 제조사의 프로그램으로 확인하세요."


def korean(reasons: str) -> str:
    if not reasons:
        return ""
    # Who says nothing any more has often told before that something was wrong. That still counts.
    now, _, before = reasons.partition(", before that: ")
    return " · ".join([*(one(reason) for reason in now.split(", ")), *(f"{one(reason)} (그 전 상태)" for reason in before.split(", ") if reason)])
