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
    "Slurm에서만 꺼짐": "서버는 켜져 있는데",
    "꺼짐": "서버가 꺼졌거나",
    "점검 상태": "새 작업을 받지 않고",
    "수집 중단": "그래프가 비어 있습니다",
    "Prometheus 응답 없음": "그래프가 비어 있습니다",
    "Slurm 응답 없음": "새 작업을 받을 수 없습니다",
    " GPU 1°C": "너무 뜨거우면",
    "1% 사용": "공간이 모두 차면",
    "파일 수 1% 사용": "파일의 개수에도 한도가",
    "저장소 응답 없음": "멈춰서 기다립니다",
    "저장소 서버 응답 없음": "멈춰서 기다립니다",
    "연결 끊김": "이 서버에서는 빠져 있습니다",
    "디스크 고장": "디스크 하나가 고장 났습니다",
    "디스크 이상 징후": "곧 고장 날 수 있다는 신호",
    "부품 고장: 1": "관리 보드(BMC)가 고장이라고",
    "부품 이상 징후: 1": "평소와 다르다고",
    "D-aquila 서버가 꺼졌다 켜졌습니다": "다른 서버들을 살피지 못했고",
    "D-aquila가 멈췄다가 다시 시작했습니다": "D-aquila가 멈춰 있었습니다",
    "소식 끊김": "소식을 보내지 않았습니다",
    "1 · 1": "다른 클러스터에서 생긴 일",
}
# What to do about a part hangs on the reason, which backend/parts.py writes behind its name. None: the words for any part.
REASONS = {
    "PSU 2 · 전원이 들어오지 않음": "전기가 들어오지 않았습니다",
    "서버 덮개 · 서버 덮개가 열림": "덮개가 열려 있거나",
    "전원 예비 · 예비 없이 돌아가는 중": "여유가 없어졌습니다",
    "CPU 1 · 기준 90°C 이상": "온도가 정해진 기준을 벗어났습니다",
    "Inlet Ambient · 원격 관리 보드가 고장으로 표시함": "온도가 정해진 기준을 벗어났습니다",
    "Fan 3A · 멈춤": None,
    "P12V · 기준 11 V 이하": None,
    "RAID Battery · 원격 관리 보드가 이상으로 표시함 · Log: an attempt to charge it failed.": None,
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

    def test_a_sign_out_takes_every_line_off_the_page(self):
        filled = EmptyBoxes().names
        self.assertLessEqual({"logVerdict", "logList", "logOrdinaryLines", "logChanges"}, filled)
        # The buttons for the hours say nothing about the servers.
        self.assertEqual(filled - {"logHours"} - set(re.findall(r'"(log\w+)"', function_in(SCRIPT, "hideLogs"))), set(), "hideLogs() has to empty it")
        self.assertIn("hideLogs();", function_in((ROOT / "app.js").read_text(encoding="utf-8"), "showLogin"))


if __name__ == "__main__":
    unittest.main()
