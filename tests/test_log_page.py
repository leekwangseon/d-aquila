"""The words of the log screen stand in logs.js. These tests read them there, and compare them with what the server can say."""

from __future__ import annotations

import ast
import re
import unittest
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "logs.js").read_text(encoding="utf-8")
# How the titles of the problems end that D-aquila finds itself, and words of the explanation that fits. The longest end counts: a server that is
# "Slurm에서만 꺼짐" is not "꺼짐".
EXPLAINED = {
    "전력 1% 사용": "차단기가 내려가면",
    "배정한 전력을 넘음 (1%)": "차단기가 내려가면",
    "Slurm에서만 꺼짐": "서버는 켜져 있는데",
    "꺼짐": "서버가 꺼졌거나",
    "점검 상태": "새 작업을 받지 않고",
    "측정 중단": "그래프가 비어 있습니다",
    "수집 중단": "그래프가 비어 있습니다",
    "Prometheus 응답 없음": "그래프가 비어 있습니다",
    "Slurm 응답 없음": "새 작업을 받을 수 없습니다",
    " GPU 1°C": "너무 뜨거우면",
    "1% 사용": "공간이 모두 차면",
    "파일 수 1% 사용": "파일의 개수에도 한도가",
    " GPU 1°C, 매우 뜨거움": "너무 뜨거우면",
    "저장 공간이 거의 남지 않음 (1%)": "공간이 모두 차면",
    "파일 수가 거의 남지 않음 (1%)": "파일의 개수에도 한도가",
    "저장소 응답 없음": "멈춰서 기다립니다",
    "저장소 서버 응답 없음": "멈춰서 기다립니다",
    "서버 응답 없음": "서버 자신도 답하지 않습니다",
    "연결 끊김": "이 서버에서는 빠져 있습니다",
    " 서비스 멈춤": "늘 돌고 있어야",
    "메모리가 모자라 프로그램이 종료됨": "메모리가 바닥나서",
    "저절로 다시 켜짐": "정상으로 꺼진 기록 없이",
    "연결 안 됨": "켜질 때마다 연결하던 디스크나 저장소",
    "읽기 전용으로 바뀜": "스스로 쓰기를 막습니다",
    "번 GPU 고장": "GPU 카드가 고장을 알렸습니다",
    "번 GPU 메모리 고장": "GPU 카드가 고장을 알렸습니다",
    "번 GPU 이상 징후": "평소와 다른 상태를",
    " GPU 1장 중 1장만 보임": "일부를 서버가 찾지 못합니다",
    " GPU 드라이버가 바뀌었는데 다시 켜지 않음": "이미 돌고 있는 작업은 괜찮지만",
    "서버 1대에서 GPU 드라이버가 바뀌었는데 다시 켜지 않음": "이미 돌고 있는 작업은 괜찮지만",
    " GPU가 하나도 보이지 않음": "GPU 자체보다 드라이버에",
    "서버실이 너무 더움 (1°C)": "에어컨이 멈췄을 때",
    " InfiniBand 연결 끊김 (1)": "신호가 사라졌습니다",
    " 네트워크 연결 끊김 (1)": "신호가 사라졌습니다",
    " 연결이 자꾸 끊겼다가 붙음 (1)": "짧게 끊겼다가 다시",
    " 연결이 자꾸 끊겼다가 붙음": "짧게 끊겼다가 다시",
    " 연결에 전송 오류가 늘고 있음 (1)": "데이터가 중간에 깨지고",
    " 연결에 전송 오류가 늘고 있음": "데이터가 중간에 깨지고",
    " 메모리 고장": "고치지 못한 오류를",
    " 메모리 이상 징후": "작은 오류가 여러 날",
    " 메모리가 1 GB에서 1 GB로 줄어듦": "메모리가 전보다 줄었습니다",
    " 연결이 느려짐 (1)": "낮은 속도로 연결되어",
    " 시계가 1 빠름": "서버마다 시계가 다르면",
    " 시계가 1 느림": "서버마다 시계가 다르면",
    "Slurm 기록 서비스(slurmdbd) 응답 없음": "끝난 작업과 사용량을 적어 두는",
    "디스크 고장": "디스크 하나가 고장 났습니다",
    "디스크 이상 징후": "곧 고장 날 수 있다는 신호",
    " SSD 수명이 거의 다함": "100%를 넘어도",
    " 디스크 1개에 한꺼번에 문제가 생김": "케이블이 빠졌거나",
    " 디스크 1개가 한꺼번에 빠짐": "사람이 뺐을 때",
    " 디스크 그룹에서 디스크가 빠져 있음: 1": "어느 슬롯의 디스크인지는 알 수 없습니다",
    " 디스크 그룹에 손상된 데이터가 있음: 1": "디스크를 바꿔도 돌아오지 않습니다",
    " 디스크 그룹에서 잘못된 데이터를 고침: 1": "파일은 모두 괜찮습니다",
    " 디스크 그룹에 서로 맞지 않는 데이터가 있음: 1": "패리티가 맞지 않는 곳이",
    "부품 고장: 1": "관리 보드(BMC)가 이 부품이 고장이라고",
    "부품 이상 징후: 1": "평소와 다르다고",
    "1 알림이 나가지 않음": "보내는 길 하나가 막혀",
    "D-aquila 서버가 꺼졌다 켜졌습니다": "다른 서버들을 살피지 못했고",
    "D-aquila가 멈췄다가 다시 시작했습니다": "D-aquila가 멈춰 있었습니다",
    "D-aquila가 기록을 남기지 못함": "자기 폴더에 아무것도 쓰지 못하고",
    "D-aquila가 확인하지 못함: 1": "15분 넘게 새로 확인하지",
    "D-aquila 설정이 사라짐": "새로 설치한 것처럼",
    "D-aquila 설정을 사본으로 되살림": "사본으로 켰습니다",
    "D-aquila 자료의 사본을 만들지 못함": "매일 밤 만드는데",
    "D-aquila 자료의 사본을 다른 곳에 두지 못함": "이틀 밤을 이어서",
    "D-aquila의 기록 파일이 손상됨": "기록을 모아 두는 파일을 읽을 수 없습니다",
    "리포트 메일이 나가지 않음": "하루가 넘도록 보내지 못했습니다",
    "D-aquila 접속이 암호화되지 않음": "암호화 없이 켜졌습니다",
    "의 모든 연결이 끊김": "스위치가 꺼졌을 때가 많습니다",
    " 사이의 케이블 1개가 끊김": "남은 케이블로 계속 연결되지만",
    " 쿠버네티스를 볼 수 없음": "API 서버에서 상태를 읽지 못했습니다",
    " 쿠버네티스 노드가 준비되지 않음": "다른 노드로 옮깁니다",
    " 쿠버네티스 노드에 메모리가 모자람": "새 파드를 받지 않습니다",
    " 쿠버네티스 노드에 디스크 공간이 모자람": "새 파드를 받지 않습니다",
    " 쿠버네티스 노드에 프로세스가 너무 많음": "새 파드를 받지 않습니다",
    " 파드가 계속 다시 시작함": "제대로 돌지 않습니다",
    " 파드가 이미지를 받지 못함": "제대로 돌지 않습니다",
    " 파드가 시작하지 못함": "제대로 돌지 않습니다",
    " 파드가 들어갈 노드가 없음": "제대로 돌지 않습니다",
    "지켜보는 서비스가 모두 응답하지 않음": "네트워크 문제일 때가 많습니다",
    " 서비스 이상": "답하지 않거나 오류를 냈습니다",
    " 서비스 인증서 기간이 끝남": "다른 프로그램은 접속을 거부할 수 있습니다",
    " 서비스 인증서 기간이 곧 끝남": "다른 프로그램은 접속을 거부할 수 있습니다",
    " 정기 작업 소식 없음": "신호가 오지 않았습니다",
    " 정기 작업 실패": "실패했다고 알렸습니다",
    "D-aquila 인증서 기간이 끝남": "유효 기간이 있습니다",
    "D-aquila 인증서 기간이 곧 끝남": "유효 기간이 있습니다",
    "소식 끊김": "소식을 보내지 않았습니다",
    "1 · 1": "다른 클러스터에서 생긴 일",
    # The words of older versions, which stay in the lists for a year.
    "1 디스크 묶음에서 디스크가 빠져 있음: 1": "어느 슬롯의 디스크인지는 알 수 없습니다",
    "1 만들 수 있는 파일 수가 거의 남지 않음 (1%)": "파일의 개수에도 한도가",
    "1 알림이 나가지 않습니다": "보내는 길 하나가 막혀",
    "월간 리포트 메일이 나가지 않음": "하루가 넘도록 보내지 못했습니다",
    "D-aquila 인증서가 끝남": "유효 기간이 있습니다",
    "D-aquila 인증서가 곧 끝남": "유효 기간이 있습니다",
    "pdu01 차단기 3 뒤의 전기가 끊김": "차단기가 내려갔거나",
    "pdu01 퓨즈 3 끊김": "차단기가 내려갔거나",
}
# What backend/gear.py says of a switch, a UPS or a power unit, behind its name.
OF_DEVICES = {
    "응답 없음": "5분 넘게 답하지 않았습니다",
    "상태를 볼 수 없음": "계정을 받아 주지 않습니다",
    "UPS 본체와 관리 카드의 통신이 끊김": "본체와 통신하지 못합니다",
    "통신이 끊김": "본체와 통신하지 못합니다",
    "정전, 배터리로 동작 중": "UPS의 배터리로 서버들이 돌고",
    "배터리가 곧 바닥남": "배터리가 거의 남지 않았습니다",
    "출력이 꺼져 있음": "전기를 제대로 내보내지 못하고",
    "UPS가 꺼져 있음": "전기를 제대로 내보내지 못하고",
    "UPS가 곧 꺼질 예정": "전기를 제대로 내보내지 못하고",
    "UPS가 지금 꺼지는 중": "전기를 제대로 내보내지 못하고",
    "나가는 전원이 허용 범위를 벗어남": "전기를 제대로 내보내지 못하고",
    "바이패스로 동작 중": "UPS를 거치지 않고",
    "바이패스 전원 이상": "UPS를 거치지 않고",
    "배터리 고장": "배터리가 약해졌거나",
    "배터리를 교체할 때가 됨": "배터리가 약해졌거나",
    "배터리 충전기 고장": "배터리가 약해졌거나",
    "자가 진단에 실패": "배터리가 약해졌거나",
    "마지막 자가 진단에 실패": "배터리가 약해졌거나",
    "배터리가 거의 비어 있음": "정전 바로 뒤라면",
    "온도가 높음": "너무 뜨겁습니다",
    "배터리 온도가 높음": "너무 뜨겁습니다",
    "온도가 허용 범위를 벗어남": "너무 뜨겁습니다",
    "과부하": "버틸 수 있는 양에 가깝거나",
    "부하가 높음": "버틸 수 있는 양에 가깝거나",
    "한계에 가까움": "버틸 수 있는 양에 가깝거나",
    "부하가 한쪽으로 치우침": "버틸 수 있는 양에 가깝거나",
    "들어오는 전원이 끊김": "들어오는 전기 한쪽이",
    "들어오는 전원이 허용 범위를 벗어남": "들어오는 전기 한쪽이",
    "한쪽 전원만 쓸 수 있음": "들어오는 전기 한쪽이",
    "전환 장치 고장": "두 곳에서 받아",
    "차단기가 내려감": "차단기가 내려갔거나",
    "차단기 뒤쪽 전기가 끊김": "차단기가 내려갔거나",
    "퓨즈가 끊어짐": "차단기가 내려갔거나",
    "퓨즈 끊어짐": "차단기가 내려갔거나",
    "연결 끊김": "스위치 포트에서 신호가",
    "속도가 느려짐": "전보다 낮은 속도로",
    "자꾸 끊겼다가 붙음": "신호가 자꾸 끊기거나",
    "전송 오류가 늘고 있음": "신호가 자꾸 끊기거나",
    "장비가 이상을 알림": "무엇이 문제인지까지는",
    "UPS 본체 고장": "무엇이 문제인지까지는",
    "팬 고장": "부품 하나가 고장 났거나",
    "고장": "부품 하나가 고장 났거나",
    "멈춤": "부품 하나가 고장 났거나",
    "빠짐": "부품 하나가 고장 났거나",
    "이상 징후": "부품 하나가 고장 났거나",
}
# What to do about a part hangs on the reason, which backend/parts.py writes behind its name. None: the words for any part.
REASONS = {
    "PSU 2 · 전원이 들어오지 않음": "전기가 들어오지 않았습니다",
    "서버 덮개 · 서버 덮개가 열림": "덮개가 열려 있거나",
    "전원 예비 · 예비 없이 돌아가는 중": "여유가 없어졌습니다",
    "CPU 1 · 기준 90°C 이상": "온도가 정해진 기준을 벗어났습니다",
    "Inlet Ambient · 관리 보드가 고장으로 표시함": "온도가 정해진 기준을 벗어났습니다",
    "Fan 3A · 멈춤": None,
    "P12V · 기준 11 V 이하": None,
    "RAID Battery · 관리 보드가 이상으로 표시함 · Log: an attempt to charge it failed.": None,
}


def list_in_script(name: str) -> str:
    return re.search(rf"^const {name} = [\[{{]\n(.*?)^[\]}}];", SCRIPT, re.S | re.M)[1]


def function_in(script: str, name: str) -> str:
    return re.search(rf"^function {name}\(.*?\n(.*?)^}}", script, re.S | re.M)[1]


def explanations(name: str) -> list[tuple[re.Pattern[str], str]]:
    """What a list like LOG_PROBLEMS says to which texts, in its order."""
    found = []
    for entry in re.split(r"^  (?=\[/)", list_in_script(name), flags=re.M)[1:]:
        text, constant = re.search(r'means: (?:t\("([^"]+)"\)|(\w+))', entry).groups()
        pattern, any_case = re.match(r"\[/(.+?)/(i?), \{", entry).groups()
        found.append((re.compile(pattern, re.I if any_case else 0), text or re.search(rf'^const {constant} = t\("([^"]+)"\);', SCRIPT, re.M)[1]))
    return found


def texts(node: ast.expr, named: dict[str, list[ast.expr]]) -> list[str]:
    """Every text that this can be in the program, with a 1 for whatever is filled in."""
    if isinstance(node, ast.Constant):
        return [str(node.value)]
    if isinstance(node, ast.JoinedStr):
        return ["".join(str(part.value) if isinstance(part, ast.Constant) else "1" for part in node.values)]
    if isinstance(node, ast.IfExp):
        return texts(node.body, named) + texts(node.orelse, named)
    if isinstance(node, ast.Name):
        return [text for value in named.get(node.id, []) for text in texts(value, named)]
    return []


def problems() -> Iterator[tuple[str, list[str]]]:
    """Every place in the server that makes a Problem(kind, place, title, detail), and the titles that it can give. What is over when it is noticed is
    never a Problem, but written into the book as {"kind": ..., "title": ..., "since": ...} at once."""
    for file in sorted((ROOT / "backend").glob("*.py")):
        if file.name == "gear.py":  # Its words come from lists as well. See test_every_trouble_of_a_device_has_the_explanation_that_fits.
            continue
        tree = ast.parse(file.read_text(encoding="utf-8"))
        functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for part in functions + [node for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign))]:
            named: dict[str, list[ast.expr]] = {}
            for node in ast.walk(part):
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                    named.setdefault(node.targets[0].id, []).append(node.value)
            for node in ast.walk(part):
                if isinstance(node, ast.Call) and "Problem" in (getattr(node.func, "id", ""), getattr(node.func, "attr", "")) and len(node.args) > 2:
                    yield f"{file.name}:{node.lineno}", texts(node.args[2], named)
                if isinstance(node, ast.Dict):
                    row = {key.value: value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)}
                    if {"title", "since"} <= set(row) and isinstance(row.get("kind"), ast.Constant):
                        yield f"{file.name}:{node.lineno}", texts(row["title"], named)


class EmptyBoxes(HTMLParser):
    """Finds what is empty in the log screen of index.html, because logs.js fills it."""

    def __init__(self) -> None:
        super().__init__()
        self.open: list[dict[str, object]] = []
        self.names: set[str] = set()
        self.feed((ROOT / "index.html").read_text(encoding="utf-8"))

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        known = dict(attributes)
        if self.open:
            self.open[-1]["filled"] = True
        if tag != "input" and (self.open or known.get("data-view-panel") == "logs"):
            self.open.append({"name": known.get("id"), "filled": False})

    def handle_startendtag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        if self.open:
            self.open[-1]["filled"] = True

    def handle_data(self, data: str) -> None:
        if self.open and data.strip():
            self.open[-1]["filled"] = True

    def handle_endtag(self, tag: str) -> None:
        box = self.open.pop() if self.open else {}
        if box.get("name") and not box["filled"]:
            self.names.add(str(box["name"]))


class LogPage(unittest.TestCase):
    def test_every_problem_has_the_explanation_that_fits(self):
        found = dict(problems())
        self.assertGreater(len(found), 8)
        self.assertEqual([place for place, titles in found.items() if not titles], [], "this test cannot read the titles made there")
        words = explanations("LOG_PROBLEMS")
        for title in sorted({title for titles in found.values() for title in titles} | set(EXPLAINED)):
            with self.subTest(title):
                end = max((end for end in EXPLAINED if title.endswith(end)), key=len, default="")
                self.assertTrue(end, "a new title: it needs words in LOG_PROBLEMS of logs.js, and a line in EXPLAINED")
                self.assertIn(EXPLAINED[end], next((text for pattern, text in words if pattern.search(title)), "only the words for anything"))

    def test_every_trouble_of_a_device_has_the_explanation_that_fits(self):
        from backend import gear, gear_makers

        def by_makers(thing):
            if isinstance(thing, gear_makers.Either):
                return [text for one in thing.several for text in by_makers(one)]
            return [text for text in thing.why.values()] if isinstance(thing, gear_makers.State) else []

        said = {text for maker in gear_makers.MAKERS for thing in maker.things for text in by_makers(thing)} | {text for _, _, text in gear.ALARMS.values()} | {text for _, text, _ in gear.OUTPUT.values()} | {gear.ON_ITS_BATTERY}
        tree = ast.parse((ROOT / "backend" / "gear.py").read_text(encoding="utf-8"))
        for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "part" and len(node.args) > 3:
                    said |= set(texts(node.args[3], {}))
                if function.name == "judge_port" and isinstance(node, ast.Return):
                    said |= set(texts(node.value.elts[1], {}))
        self.assertGreater(len(said), 30)
        self.assertEqual(said - {""} - set(OF_DEVICES), set(), "a new trouble: it needs words in LOG_PROBLEMS of logs.js, and a line in OF_DEVICES")
        words, titles = explanations("LOG_PROBLEMS"), {}
        for device in gear.KINDS:
            row = {"name": "rack-1", "kind": device, "since": 1.0, "reach": "", "level": "bad", "parts": [], "ports": {}, "looked": 2.0}
            for reach, what in (("silent", "응답 없음"), ("refused", "상태를 볼 수 없음")):
                titles[gear.findings([{**row, "reach": reach}]).bad[0].title] = what
            for kind, name in (("fan", "팬 1"), ("load", "L1"), ("breaker", "차단기 1"), ("fuse", "퓨즈 1"), ("temperature", "온도"), ("temperature", "온도 1"), ("other", "본체"), ("input", "전원 A")):
                for what in set(OF_DEVICES) - {"응답 없음", "상태를 볼 수 없음", "고장", "이상 징후"}:
                    if (what, kind) in {("연결 끊김", kind), ("속도가 느려짐", kind), ("자꾸 끊겼다가 붙음", kind), ("전송 오류가 늘고 있음", kind)}:
                        port = {"name": "Eth1/1", "level": "warn", "what": what, "why": "", "state": "up"}
                        titles[gear.findings([{**row, "reach": "ok", "ports": {"1": port}}]).bad[0].title] = what
                    else:
                        titles[gear.findings([{**row, "reach": "ok", "parts": [gear.part(kind, name, "warn", what)]}]).bad[0].title] = what
                for level, what in (("bad", "고장"), ("warn", "이상 징후")):
                    titles[gear.findings([{**row, "reach": "ok", "parts": [gear.part(kind, name, level)]}]).bad[0].title] = what
        for title, what in sorted(titles.items()):
            with self.subTest(title):
                self.assertIn(OF_DEVICES[what], next((text for pattern, text in words if pattern.search(title)), "only the words for anything"))

    def test_the_reason_decides_what_to_do_about_a_part(self):
        words = explanations("LOG_PARTS")
        for part, fits in REASONS.items():
            with self.subTest(part):
                found = next((text for pattern, text in words if pattern.search(f"node01 부품 이상 징후: {part}")), None)
                self.assertIn(fits, found or "") if fits else self.assertIsNone(found)

    @unittest.skipUnless((ROOT / "backend" / "parts.py").exists(), "the part that asks the boards of the servers is not here")
    def test_the_reasons_are_those_of_the_server(self):
        from backend import parts

        reasons = {part.split(" · ")[1] for part in REASONS}
        self.assertLessEqual({parts.NO_CURRENT, parts.OPEN, parts.NOT_SPARE, parts.STOPPED, parts.by_limits({}, 95, {"high_bad": 90}, "°C")[1]}, reasons)

    @unittest.skipUnless((ROOT / "backend" / "happened.py").exists(), "the part that reads the logs is not here")
    def test_every_kind_and_topic_has_words(self):
        from backend import happened

        self.assertLessEqual(set(happened.KINDS), set(re.findall(r"^  (\w+): \{$", list_in_script("LOG_KINDS"), re.M)))
        self.assertLessEqual({topic for topic, *_ in happened.KINDS.values()}, set(re.findall(r"(\w+): \[", list_in_script("LOG_TOPICS"))))

    def test_a_folder_that_is_not_connected_is_no_file_server(self):
        words = [(re.compile(pattern), text) for pattern, text in re.findall(r'\[/((?:\\.|[^/])+)/, t\("([^"]+)"\)\]', list_in_script("LOG_SERVICES"))]
        for service, fits in (("data-lab.mount", "폴더에 연결"), ("nfs-data.mount", "폴더에 연결"), ("nfs-server", "파일을 함께"), ("lustre", "파일을 함께")):
            with self.subTest(service):
                self.assertIn(fits, next((text for pattern, text in words if pattern.search(service)), "nothing"))

    def test_a_sign_out_takes_every_line_off_the_page(self):
        filled = EmptyBoxes().names
        self.assertLessEqual({"logVerdict", "logList", "logOrdinaryLines", "logChanges"}, filled)
        # The buttons for the hours say nothing about the servers.
        self.assertEqual(filled - {"logHours"} - set(re.findall(r'"(log\w+)"', function_in(SCRIPT, "hideLogs"))), set(), "hideLogs() has to empty it")
        self.assertIn("hideLogs();", function_in((ROOT / "app.js").read_text(encoding="utf-8"), "showLogin"))


if __name__ == "__main__":
    unittest.main()
