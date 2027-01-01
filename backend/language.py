"""Says the texts of D-aquila in English.

D-aquila is written in Korean, and english.js holds the English for all of it. The page puts what the server
answers into the language of the reader by itself (see fromServer in lang.js). This does the same for what the
server sends on its own: mails, the Jupyter pages and the messages of the Jupyter job.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Literal


Language = Literal["ko", "en"]

COOKIE = "d_aquila_language"
ENGLISH = Path(__file__).resolve().parents[1] / "english.js"
KOREAN = re.compile("[가-힣]")
NUMBER = "[^" + KOREAN.pattern[1:] + "+"  # Or a letter, or what else a maker writes on a part.
# What stands before one of these is a number: "{}일" are days, while a job can be called "매월 1일".
UNITS = re.compile("일|시간|분|개|건|대|장|번|GB|%|°C")


def of_reader(cookies: Mapping[str, str]) -> Language:
    """Return the language that this browser chose. It is English until somebody chooses, as in lang.js."""
    return "ko" if cookies.get(COOKIE) == "ko" else "en"


def _parts() -> dict[str, dict[str, str]]:
    source = ENGLISH.read_text(encoding="utf-8")
    return json.loads(source[source.index("{"):source.rindex("}") + 1])


@lru_cache(maxsize=1)
def _english() -> tuple[dict[str, str], list[tuple[re.Pattern[str], str]]]:
    parts = _parts()
    # What an older version has written down is still in its lists, in the words of that time.
    texts, alone = {**parts["before"], **parts["server"]}, {key: capital(text) for key, text in (*parts["names"].items(), *parts["states"].items())}
    # A text can fit two keys, such as "{} 응답 없음" and "{} 응답 없음 ({})". The one with more of its own letters is right.
    keys = sorted((key for key in texts if "{}" in key), key=lambda key: -len(key.replace("{}", "")))
    return {**alone, **texts}, [*((_pattern(key), texts[key]) for key in keys), *_of_devices(parts["names"], parts["states"])]


def capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _of_devices(names: Mapping[str, str], states: Mapping[str, str]) -> list[tuple[re.Pattern[str], str]]:
    """"leaf01 팬 4 고장": a switch or a UPS, one of its parts, and what is wrong with it. There are too many of these for a sentence each, so every piece is said by itself."""
    first = lambda texts: sorted(texts, key=lambda text: -len(text))
    found = [(re.compile(f"(.+?) {re.escape(state)}", re.S), f"{{0}}: {states[state]}") for state in first(states)]
    for name in first(names):
        found += [
            (re.compile(f"{re.escape(name)} ({NUMBER})"), f"{capital(names[name])} {{0}}"),
            (re.compile(f"(.+?) {re.escape(name)} ({NUMBER})", re.S), f"{{0}} {names[name]} {{1}}"), (re.compile(f"(.+?) {re.escape(name)}", re.S), f"{{0}} {names[name]}"),
        ]
    return found


def _pattern(key: str) -> re.Pattern[str]:
    first, *others = key.split("{}")
    return re.compile(re.escape(first) + "".join(("([0-9.,]+)" if UNITS.match(part) else "(.*?)") + re.escape(part) for part in others), re.S)


def fill(sentence: str, values: Sequence[str]) -> str:
    """Put the values in: {0} is the first one, and {0:job|jobs} the word that goes with it as a number."""

    def put(match: re.Match[str]) -> str:
        value = values[int(match[1])]
        if match[2] is None:
            return value
        return match[2] if value == "1" else match[3]

    return re.sub(r"\{(\d)(?::([^|}]*)\|([^}]*))?\}", put, sentence)


def of_page(text: str, language: str) -> str:
    """The same for a word of the page itself."""
    return _of_page().get(text, text) if language == "en" else text.partition("|")[0]


@lru_cache(maxsize=1)
def _of_page() -> dict[str, str]:
    return _parts()["page"]


def own_name(name: str, language: str) -> str:
    """Put a name that D-aquila gave by itself, such as the one of its first template, into this language."""
    return _english()[0].get(name, name) if language == "en" else name


def say(text: str, language: str) -> str:
    """Return the text in this language. One that has no English stays Korean."""
    if language != "en" or not KOREAN.search(text):
        return text
    if " · " in text:  # Several texts in one line.
        return " · ".join(say(part, language) for part in text.split(" · "))
    texts, patterns = _english()
    if text in texts:
        return texts[text]
    for pattern, sentence in patterns:
        match = pattern.fullmatch(text)
        if match:
            return fill(sentence, [say(value, language) for value in match.groups()])
    first, colon, rest = text.partition(": ")
    if colon:
        return f"{say(first, language)}: {say(rest, language)}"
    # The names of several parts in one line. A sentence with a comma, but without English, stays as it is.
    several = [say(part, language) for part in text.split(", ")] if ", " in text else [text]
    return text if any(map(KOREAN.search, several)) else ", ".join(several)
