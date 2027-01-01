"""Every text of D-aquila needs its English in english.js. These tests read all texts out of the program and compare."""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import unittest
from collections import Counter
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

from backend import d_aquila, jupyter, language, slurm_jobs


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = sorted(name for name in d_aquila.PAGE_FILES if name.endswith(".js") and name != "english.js")
# D-aquila names racks "랙 1" by itself and stores that. The page puts it into the language when it shows it.
STORED = {"랙 {}"}
# These have no Korean of their own, but join a Korean text to something else.
JOINED = {"{} (Slurm: {})"}
# Google and Microsoft call them that on their own pages, a browser one in its print window, and Windows, macOS, iOS and Android the others where they take a certificate.
NAMES_ELSEWHERE = {
    "앱 비밀번호", "워크플로", "채널에 웹후크 경고 보내기", "채팅에 웹후크 경고 보내기", "PDF로 저장",
    "인증서 설치", "신뢰할 수 있는 루트 인증 기관", "키체인 접근", "신뢰", "항상 신뢰", "일반", "정보", "인증서 신뢰 설정", "CA 인증서",
}
NAME_IN_SENTENCE = re.compile(r"'([^'{}]*[가-힣][^'{}]*)'")


class Script:
    """Reads the texts out of a script, just well enough to tell which of them go through t()."""

    TOKEN = re.compile(r"""(?P<gap>\s+|//[^\n]*|/\*.*?\*/)|(?P<string>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|[\w$]+|.""", re.S)
    REGEX = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*")
    HINT = re.compile(r'\s*,\s*"(\w+)"\)')

    def __init__(self, code: str) -> None:
        self.code = code
        self.at = 0
        self.texts: list[tuple[bool, str]] = []
        self.read()

    @staticmethod
    def unescape(text: str) -> str:
        return re.sub(r"\\(.)", lambda match: {"n": "\n", "t": "\t"}.get(match[1], match[1]), text)

    def read(self, inside: bool = False) -> None:
        before, last, depth = "", "", 0
        while self.at < len(self.code):
            char = self.code[self.at]
            if inside and char == "}" and not depth:
                return
            if char == "`":
                self.texts.append((last == "t", self.template()))
                before, last = last, "`"
                continue
            starts_value = not last or last in {"return", "typeof"} or last in "(,=:[!&|?{};+->"
            match = (self.REGEX.match(self.code, self.at) if char == "/" and starts_value else None) or self.TOKEN.match(self.code, self.at)
            self.at = match.end()
            if match.re is self.TOKEN and match["gap"]:
                continue
            if match.re is self.TOKEN and match["string"]:
                marked = (before, last) == ("t", "(")
                hint = self.HINT.match(self.code, self.at) if marked else None
                text = self.unescape(match[0][1:-1])
                self.texts.append((marked, f"{text}|{hint[1]}" if hint else text))
            depth += {"{": 1, "}": -1}.get(char, 0)
            before, last = last, match[0]

    def template(self) -> str:
        text = ""
        self.at += 1
        while self.code[self.at] != "`":
            if self.code.startswith("${", self.at):
                self.at += 2
                self.read(inside=True)
                self.at += 1
                text += "{}"
            else:
                size = 2 if self.code[self.at] == "\\" else 1
                text += self.unescape(self.code[self.at:self.at + size])
                self.at += size
        self.at += 1
        return text


class Page(HTMLParser):
    """Reads the texts out of index.html the way translatePage in lang.js does."""

    VOID = {"input", "meta", "link", "br", "img", "hr"}

    def __init__(self, source: str) -> None:
        super().__init__()
        self.open: list[dict[str, str | None]] = [{}]
        self.texts: list[str] = []
        self.feed(source)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("lang") != "ko" or tag == "html":
            self.texts += [values[name] for name in ("placeholder", "title", "aria-label") if values.get(name)]
        if tag not in self.VOID:
            self.open.append({} if tag == "html" else values)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.open.pop()

    def handle_endtag(self, tag: str) -> None:
        self.open.pop()

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if text and self.open[-1].get("lang") != "ko":
            hint = self.open[-1].get("data-hint")
            self.texts.append(f"{text}|{hint}" if hint else text)


def script_texts() -> Iterator[tuple[str, bool, str]]:
    for name in SCRIPTS:
        for marked, text in Script((ROOT / name).read_text(encoding="utf-8")).texts:
            if language.KOREAN.search(text) and (marked or text not in STORED):
                yield name, marked, text


def server_texts() -> Iterator[str]:
    for path in sorted((ROOT / "backend").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        inner = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
        notes = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        patterns = {id(part) for node in ast.walk(tree) if isinstance(node, ast.Call) and ast.unparse(node.func) == "re.compile" for part in node.args}
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                text = "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in inner | notes | patterns:
                text = re.sub(r"\{[^{}]*\}", "{}", node.value) if node.value != jupyter.SCRIPT else ""
            else:
                continue
            if text in JOINED or (language.KOREAN.search(text) and text not in STORED):
                yield text
    yield from jupyter.MESSAGES.findall(jupyter.SCRIPT)


def english() -> dict[str, dict[str, str]]:
    def once(pairs: list[tuple[str, object]]) -> dict[str, object]:
        """The last of two would win without a word."""
        if twice := [name for name, count in Counter(name for name, _value in pairs).items() if count > 1]:
            raise AssertionError(f"texts that stand there twice: {twice}")
        return dict(pairs)

    source = language.ENGLISH.read_text(encoding="utf-8")
    return json.loads(source[source.index("{"):source.rindex("}") + 1], object_pairs_hook=once)


class DictionaryTests(unittest.TestCase):
    def test_every_text_of_a_script_goes_through_t(self):
        self.assertEqual([(name, text) for name, marked, text in script_texts() if not marked], [])

    def test_a_hint_is_a_value_of_its_own(self):
        """In the text itself, whoever reads Korean would read it as well."""
        for name in SCRIPTS:
            self.assertEqual(re.findall(r'\bt\("[^"\n]*\|[a-z ]+"\)', (ROOT / name).read_text(encoding="utf-8")), [], name)

    def test_the_page_has_english_for_everything_and_nothing_more(self):
        page = Page((ROOT / "index.html").read_text(encoding="utf-8"))
        used = {text for text in page.texts if language.KOREAN.search(text)} | {text for _, _, text in script_texts()}
        known = set(english()["page"])
        self.assertEqual(sorted(used - known), [], "texts without English")
        self.assertEqual(sorted(known - used), [], "English that nothing uses")

    def test_the_server_has_english_for_everything_and_nothing_more(self):
        used, known = set(server_texts()), {text for part in ("server", "names", "states") for text in english()[part]}
        self.assertEqual(sorted(used - known), [], "texts without English")
        self.assertEqual(sorted(known - used), [], "English that nothing uses")

    def test_what_an_older_version_wrote_down_is_still_english(self):
        """The troubles of the last year keep the words of the version that found them. Whoever changes such a text moves the old one there."""
        parts = english()
        before = set(parts.pop("before"))
        self.assertEqual(sorted(before & set(server_texts())), [], "texts that are not old at all")
        for text, said in (
            ("mds01 디스크 묶음에서 디스크가 빠져 있음: md0", "mds01: a disk is missing from md0"), ("pdu01 차단기 3 뒤의 전기가 끊김", "pdu01 breaker 3: no power behind it"), ("D-aquila 인증서가 곧 끝남", "The certificate of D-aquila ends soon"),
            ("n1에서 응답하지 않습니다. 여기에 있는 파일을 쓰는 작업은 멈춥니다.", "It does not answer on n1. Jobs that use files there stand still."), ("디스크를 뺐음", "the disk was taken out"),
        ):
            with self.subTest(text=text):
                self.assertEqual(language.say(text, "en"), said)
        self.assertIn("{ ...ENGLISH.before, ...ENGLISH.server }", (ROOT / "lang.js").read_text(encoding="utf-8"))

    def test_english_is_english_and_uses_the_same_values(self):
        for part, texts in english().items():
            for korean, sentence in texts.items():
                with self.subTest(part=part, text=korean):
                    self.assertTrue(sentence.strip())
                    self.assertIsNone(language.KOREAN.search(sentence))
                    values = {int(number) for number in re.findall(r"\{(\d)(?::[^|}]*\|[^}]*)?\}", sentence)}
                    self.assertEqual(values, set(range(korean.count("{}"))))
                    self.assertNotIn("{}", sentence)
                    # These would end an attribute of the page or a quote of the Jupyter script.
                    self.assertNotRegex(sentence, r'["<>`\\]')
                    self.assertEqual(re.findall(r"\$\w+", sentence), re.findall(r"\$\w+", korean))

    def test_a_sentence_calls_things_what_the_screen_calls_them(self):
        """Many sentences say where to switch something. Whoever reads them has to find it there, in both languages."""
        page = english()["page"]
        for korean, spoken in (item for part in english().values() for item in part.items()):
            for name in set(NAME_IN_SENTENCE.findall(korean)) - NAMES_ELSEWHERE:
                with self.subTest(sentence=korean, name=name):
                    names = [text for key, text in page.items() if key.split("|")[0] == name]
                    self.assertTrue(any(text.lower() in spoken.lower() for text in names), names)
        told = [line for line in (ROOT / "scripts/install.sh").read_text(encoding="utf-8").splitlines() if "관리/설정" in line]
        self.assertTrue(told)
        for name in (name for line in told for name in NAME_IN_SENTENCE.findall(line)):
            self.assertIn(name, page)


class SayTests(unittest.TestCase):
    def test_korean_readers_get_the_text_as_it_is(self):
        self.assertEqual(language.say("node01 꺼짐", "ko"), "node01 꺼짐")

    def test_every_sentence_of_the_server_can_be_said_in_english(self):
        for korean, sentence in english()["server"].items():
            with self.subTest(text=korean):
                self.assertEqual(language.say(korean.replace("{}", "7"), "en"), language.fill(sentence, ["7"] * korean.count("{}")))

    def test_values_keep_their_place(self):
        self.assertEqual(language.fill("{1} of {0}", ["a", "b"]), "b of a")
        self.assertEqual(language.fill("{0} {0:job|jobs}", ["1"]), "1 job")
        self.assertEqual(language.fill("{0} {0:job|jobs}", ["12"]), "12 jobs")

    def test_texts_inside_a_text_are_said_in_english_too(self):
        self.assertEqual(language.say("파티션 값이 올바르지 않습니다: a b", "en"), "Partition is not valid: a b")

    def test_the_reason_in_front_of_what_slurm_said_is_english_too(self):
        for needle, _ in slurm_jobs.ERROR_HINTS:
            said = language.say(slurm_jobs.explain_error(f"sbatch: error: {needle}"), "en")
            self.assertIsNone(language.KOREAN.search(said), said)
            self.assertTrue(said.endswith(f" (Slurm: {needle})"), said)

    def test_a_name_with_blanks_ends_before_the_number(self):
        for text, said in (("oss01 ME484 (2) 7번 디스크 고장", "oss01 ME484 (2): disk 7 is broken"), ("저장 서버 1 (oss01) 3번 디스크 이상 징후", "저장 서버 1 (oss01): disk 3 may fail soon"),
                           ("gpu server 2 0번 GPU 고장", "gpu server 2: GPU 0 is broken")):
            self.assertEqual(language.say(text, "en"), said)
        # The page does it by the same rule.
        self.assertIn(f"const UNITS = /^(?:{language.UNITS.pattern})/;", (ROOT / "lang.js").read_text(encoding="utf-8"))

    def test_a_part_of_a_device_and_what_is_wrong_with_it(self):
        """There are far too many of these for a sentence each. Every piece is said by itself, and a name that somebody typed stays."""
        for text, said in (
            ("leaf01 팬 4 고장", "leaf01 fan 4: failed"), ("leaf01 전원 장치 2 빠짐", "leaf01 power supply 2: missing"), ("팬 4 고장", "Fan 4: failed"), ("ats01 전원 A 들어오는 전원이 끊김", "ats01 source A: no incoming power"),
            ("pdu01 뱅크 2 과부하", "pdu01 bank 2: overloaded"), ("pdu01 L1 한계에 가까움", "pdu01 L1: close to its limit"), ("ups01 정전, 배터리로 동작 중", "ups01: power is out, running on battery"), ("ups01 UPS 본체 고장", "ups01: UPS itself failed"),
            ("leaf01 포트 Gi 1/0/3 연결 끊김", "leaf01 port Gi 1/0/3 is not connected"), ("포트 7 속도가 느려짐", "Port 7: slower than before"), ("leaf01 차단기 3 내려감", "leaf01 breaker 3: tripped"), ("leaf01 PSU-2 Fan 고장", "leaf01 PSU-2 Fan: failed"),
            ("뱅크 2", "Bank 2"), ("온도", "Temperature"), ("과부하", "Overloaded"), ("서버실 스위치 팬 1 고장", "서버실 스위치 fan 1: failed"), ("입력 서버", "입력 서버"), ("leaf01 스위치 응답 없음", "leaf01 (switch) does not answer"),
            ("core switch 1 UPS 응답 없음", "core switch 1 (UPS) does not answer"), ("leaf01 상태를 볼 수 없음", "The state of leaf01 cannot be read"),
        ):
            with self.subTest(text=text):
                self.assertEqual(language.say(text, "en"), said)

    def test_the_names_of_several_parts_in_one_line(self):
        """Not every part has a number behind its name."""
        for text, said in (
            ("pdu01 내부 전원, leaf01 전원 이중화, leaf01 팬 4", "pdu01 internal power, leaf01 power redundancy, leaf01 fan 4"), ("pdu01 내부 전원, node01 PSU 1 외 3개", "pdu01 internal power, node01 PSU 1 and 3 more"),
            ("node01 전원 예비, node02 서버 덮개", "node01 spare power supply, node02 cover"), ("모르는 글, node01", "모르는 글, node01"),
        ):
            with self.subTest(text=text):
                self.assertEqual(language.say(text, "en"), said)

    def test_every_word_for_what_is_wrong_is_english_behind_a_name(self):
        for korean in (*english()["states"], *english()["names"]):
            with self.subTest(text=korean):
                self.assertIsNone(language.KOREAN.search(language.say(f"leaf01 {korean}", "en")))
                self.assertIsNone(language.KOREAN.search(language.say(korean, "en")))

    def test_the_longer_of_two_sentences_wins(self):
        self.assertEqual(language.say("Slurm 응답 없음 (시각 초과)", "en"), "Slurm does not answer (시각 초과)")
        self.assertEqual(language.say("2일 3시간", "en"), "2 d 3 h")

    def test_a_text_without_english_stays_korean(self):
        self.assertEqual(language.say("모르는 글", "en"), "모르는 글")

    def test_names_that_people_typed_stay_as_they_are(self):
        self.assertEqual(language.own_name("CPU 기본 작업", "en"), "Basic CPU job")
        self.assertEqual(language.own_name("학습 3일", "en"), "학습 3일")
        self.assertEqual(language.own_name("CPU 기본 작업", "ko"), "CPU 기본 작업")
        self.assertEqual(language.say("매월 1일 (작업 12)", "en"), "매월 1일 (job 12)")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_page_says_it_like_the_mails(self):
        """The same text stands in a mail and on the page, and each of them has a translator of its own."""
        texts = [
            *(key.replace("{}", value) for part in ("before", "server", "names", "states") for key in english()[part] for value in (("7", "leaf01 팬 4") if "{}" in key else ("",))), *(f"leaf01 {key}" for part in ("names", "states") for key in english()[part]),
            "pdu01 내부 전원, leaf01 전원 이중화, leaf01 팬 4", "pdu01 내부 전원, node01 PSU 1 외 3개", "모르는 글, node01", "모르는 글", "서버 부품 · 스위치와 전원 장치", "2일 3시간", "매월 1일 (작업 12)", "oss01 ME484 (2) 7번 디스크 고장", "node01", "",
        ]
        page = 'globalThis.document = { cookie: "", documentElement: { classList: { add() {} } }, addEventListener() {} };'
        scripts = "\n".join((ROOT / name).read_text(encoding="utf-8") for name in ("english.js", "lang.js"))
        done = subprocess.run(["node", "-"], input=f"{page}\n{scripts}\nconsole.log(JSON.stringify({json.dumps(texts)}.map(fromServer)));", capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual([(text, on_page) for text, on_page in zip(texts, json.loads(done.stdout), strict=True) if on_page != language.say(text, "en")], [])

    def test_it_is_english_until_the_reader_chooses_korean(self):
        self.assertEqual(language.of_reader({"d_aquila_language": "ko"}), "ko")
        self.assertEqual(language.of_reader({"d_aquila_language": "en"}), "en")
        self.assertEqual(language.of_reader({"d_aquila_language": "de"}), "en")
        self.assertEqual(language.of_reader({}), "en")


if __name__ == "__main__":
    unittest.main()
