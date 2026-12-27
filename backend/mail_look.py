"""The drawn form of a mail. It is made of the text that goes with it for old mail programs, so the two can never say different things.

Everything that D-aquila writes keeps to a small grammar: an empty line between paragraphs, "- " before what is listed, and two spaces before what
belongs to the line above. A first line without an end of a sentence is a heading. Mail programs know little more than tables with a style at every
part: Outlook draws them with Word, and Gmail throws a <style> away.
"""

from __future__ import annotations

import html
import logging
import re

from backend import language


logger = logging.getLogger(__name__)

# The strong colour, the ground of the title, and the ink on that ground.
TONES = {"bad": ("#d6293a", "#fdeeef", "#a01824"), "warn": ("#f0a30a", "#fff6e2", "#754c00"), "good": ("#2e9e44", "#ebf7ee", "#176329"), "plain": ("#0a69b8", "#e6f1fb", "#0a4d86")}
# What stands in brackets before a line, by the words of report.py and inspection.py.
BADGES = {"바로": "bad", "고장": "bad", "곧": "warn", "주의": "warn", "확인 필요": "warn", "정상": "good", "계획": "plain", "확인 못 함": ""}
BLUE, INK, SOFT, MUTED, LINE, GROUND = "#0a69b8", "#1f2a36", "#3f4d5c", "#5d6b7a", "#d8dee4", "#eef1f4"
FONT = "font-family:'Segoe UI','Malgun Gothic','Apple SD Gothic Neo',Arial,sans-serif"
ENDS = re.compile(r"[.!?:…]$")
IN_BRACKETS = re.compile(r"\[([^\[\]]{1,20})\] ?(.*)", re.S)
VALUE = re.compile(r"([^:]{1,60}): (.+)", re.S)
UNIT = re.compile(r"(.+) \(([^()\s]{1,8})\)")
NUMBER = r"-?\d[\d,]*(?:\.\d+)?"
BEFORE = re.compile(rf"({NUMBER}) \((\D+) ({NUMBER})\)")
DATE = re.compile(r"\b\d{4}-\d\d-\d\d\b")
SHORT = 24  # Letters of a value that is read as a number.

Row = tuple[str, list[str]]


def parts(text: str) -> list[tuple[str, str | list[Row]]]:
    """Take a text apart: ("head", words), ("say", words) and ("rows", [(words, what belongs to it), ...])."""
    found: list[tuple[str, str | list[Row]]] = []
    for paragraph in re.split(r"\n[ \t]*\n", text.strip()):
        lines = [line for line in paragraph.split("\n") if line.strip()]
        rows: list[Row] | None = None
        for number, line in enumerate(lines):
            if line.startswith("- "):
                if rows is None:  # An empty line between two rows makes the text easier to read, but it is still one list.
                    rows = found[-1][1] if found and found[-1][0] == "rows" else []
                    found += [] if rows else [("rows", rows)]
                rows.append((line[2:].strip(), []))
            elif rows and line.startswith("  "):
                rows[-1][1].append(line.strip())
            else:
                rows = None
                heading = not number and (IN_BRACKETS.fullmatch(line) or len(lines) > 1 and (not ENDS.search(line) or lines[1].startswith("  ")))
                found.append(("head" if heading else "say", line.strip()))
    return found


def drawn(subject: str, text: str, tone: str, reader: str, link: tuple[str, str] = ("", "")) -> str:
    """tone: one of TONES. link: the words of a button and where it leads. Gives "" when it does not work out: an alarm has to go out, with or without its looks."""
    try:
        return _page(subject, text, tone, reader, link)
    except Exception:
        logger.exception("A mail goes out as plain text only")
        return ""


def _page(subject: str, text: str, tone: str, reader: str, link: tuple[str, str]) -> str:
    strong, ground, ink = TONES[tone]
    said = parts(text)
    # The last words tell who sent this and why. They are for whoever wonders, and not what the mail is about.
    foot = [str(said.pop()[1])] if len(said) > 1 and said[-1][0] == "say" else []
    badges = {language.say(words, reader): look for words, look in BADGES.items()}
    body = [_head(str(what), badges) if kind == "head" else _say(str(what)) if kind == "say" else _rows(what, badges) for kind, what in said]
    if link[1]:
        body.append(f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:22px 0 6px"><tr><td bgcolor="{BLUE}" style="border-radius:3px;background:{BLUE}">'
                    f'<a href="{html.escape(link[1])}" style="display:inline-block;padding:10px 20px;color:#ffffff;font-size:15px;font-weight:bold;text-decoration:none">{html.escape(link[0])}</a></td></tr></table>')
    last = f'<tr><td style="padding:14px 24px 18px;border-top:1px solid {LINE};color:{MUTED};font-size:13px;line-height:20px">{_text(foot[0])}</td></tr>' if foot else ""
    return (
        f'<!DOCTYPE html><html lang="{reader}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><meta name="color-scheme" content="light"><title>{html.escape(subject)}</title></head>'
        f'<body style="margin:0;padding:0;background:{GROUND}"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{GROUND}" style="background:{GROUND}"><tr><td align="center" style="padding:18px 8px">'
        f'<table role="presentation" width="640" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="width:100%;max-width:640px;background:#ffffff;border:1px solid {LINE};{FONT};color:{INK};text-align:left;word-break:keep-all;overflow-wrap:anywhere">'
        f'<tr><td bgcolor="{BLUE}" style="padding:10px 24px;background:{BLUE};color:#ffffff;font-size:15px;font-weight:bold">D-aquila</td></tr>'
        f'<tr><td bgcolor="{ground}" style="padding:16px 24px 17px 19px;background:{ground};border-left:5px solid {strong};color:{ink};font-size:20px;line-height:28px;font-weight:bold">{_marked(subject, badges)}</td></tr>'
        f'<tr><td style="padding:10px 24px 20px;font-size:15px;line-height:24px">{"".join(body)}</td></tr>{last}</table></td></tr></table></body></html>'
    )


def _text(words: str) -> str:
    """Nobody wants to read half a date at the end of a line, and a phone would cut it there."""
    return DATE.sub(r'<span style="white-space:nowrap">\g<0></span>', html.escape(words))


def _badge(words: str, tone: str) -> str:
    strong, ground, ink = TONES[tone] if tone else (LINE, GROUND, SOFT)
    return f'<span style="display:inline-block;padding:0 8px;background:{ground};border:1px solid {strong};border-radius:3px;color:{ink};font-size:13px;line-height:20px;font-weight:bold;white-space:nowrap">{html.escape(words)}</span>'


def _marked(words: str, badges: dict[str, str]) -> str:
    """What stands in brackets becomes a badge, but only where it is a word of D-aquila: the name of a job may begin like that as well."""
    match = IN_BRACKETS.fullmatch(words)
    if not match or match[1] not in badges:
        return _text(words)
    return " ".join(filter(None, (_badge(match[1], badges[match[1]]), _text(match[2]))))


def _head(words: str, badges: dict[str, str]) -> str:
    return f'<p style="margin:22px 0 6px;color:{INK};font-size:16px;line-height:24px;font-weight:bold">{_marked(words, badges)}</p>'


def _say(words: str) -> str:
    return f'<p style="margin:8px 0;color:{SOFT}">{_text(words)}</p>'


def _rows(rows: list[Row], badges: dict[str, str]) -> str:
    values = [None if more else VALUE.fullmatch(words) for words, more in rows]
    if len(rows) > 1 and all(values):
        return _values([(match[1], match[2]) for match in values if match])
    made = []
    for words, more in rows:
        about = f'<div style="color:{MUTED};font-size:14px;line-height:22px">{"<br>".join(map(_text, more))}</div>' if more else ""
        weight, space = ("bold", 10) if more else ("normal", 5)
        made.append(f'<tr><td style="padding:{space}px 0;border-top:1px solid {LINE}"><div style="color:{INK};font-weight:{weight}">{_marked(words, badges)}</div>{about}</td></tr>')
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:8px 0;border-bottom:1px solid {LINE}">{"".join(made)}</table>'


def _values(rows: list[tuple[str, str]]) -> str:
    """Names and their values below each other. Numbers stand in a column. What they were before stands below the name: a phone has no room for a third column."""
    numbers = all(len(value) <= SHORT or BEFORE.fullmatch(value) for _, value in rows)
    line, made = f"border-top:1px solid {LINE}", []
    for name, value in rows:
        unit, before = UNIT.fullmatch(name) if numbers else None, BEFORE.fullmatch(value)
        name, value = _text(unit[1] if unit else name), _text(before[1] if before else value)
        if unit:
            value += f"&nbsp;{html.escape(unit[2])}"
        if numbers:
            past = f'<div style="color:{MUTED};font-size:13px;line-height:18px">{_change(before)}</div>' if before else ""
            cells = f'<td style="padding:7px 0;{line};color:{INK}">{name}{past}</td><td align="right" style="padding:7px 0 7px 12px;{line};font-size:17px;font-weight:bold;white-space:nowrap">{value}</td>'
        else:
            cells = f'<td width="34%" valign="top" style="padding:7px 0;{line};color:{INK}">{name}</td><td valign="top" style="padding:7px 0 7px 14px;{line};color:{SOFT}">{value}</td>'
        made.append(f"<tr>{cells}</tr>")
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:8px 0;border-bottom:1px solid {LINE}">{"".join(made)}</table>'


def _change(match: re.Match[str]) -> str:
    """What it was, and by how much there is more or less now: "앞 기간 98.1 (▲ 1.1)"."""
    now, before = (float(text.replace(",", "")) for text in (match[1], match[3]))
    digits = max(len(text.partition(".")[2]) for text in (match[1], match[3]))
    more = f" ({'▲' if now > before else '▼'} {abs(now - before):,.{digits}f})" if now != before else ""
    return f"{html.escape(match[2])} {html.escape(match[3])}{more}"
