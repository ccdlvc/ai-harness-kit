"""What each screen of `ahk board` shows: data in, lines out. No terminal, no file, no clock."""
from __future__ import annotations

import datetime as _dt
import re
import textwrap

MIN_WIDTH, MIN_HEIGHT = 80, 24
_ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]")
_CONTROLS = re.compile("[\\x00-\\x1f\\x7f-\\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")  # and the marks that turn the direction of text
COUNTS = (("Features done", "feature_done"), ("Reviews sent back", "review_changes_requested"),
          ("Verify failed", "verify_failed"), ("Verify blocked", "verify_blocked"), ("Gates that asked", "gate_ask"))
KEYS = (("h", "overview"), ("n", "what needs you"), ("f", "features by stage"), ("e", "evidence of the open feature"),
        ("p", "pick another project, to look"), ("Enter", "open the line"), ("Esc", "back, or cancel"),
        ("c", "confirm a stage"), ("a  r", "accept or send back an escalated review"), ("q", "leave"))
BAR = "h overview  n needs you  f features  e evidence  p projects  ? keys  q leave"


def clean(text: object) -> str:
    """A string from a repository, safe to draw: no escape sequence, no control character, and in the order it
    is stored (no mark that turns the direction of the text)."""
    return _CONTROLS.sub("", _ESCAPES.sub("", str(text if text is not None else ""))).strip()


def fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[:max(width - 1, 0)] + "…"


def too_small(width: int, height: int) -> list[str] | None:
    if width >= MIN_WIDTH and height >= MIN_HEIGHT:
        return None
    return [f"ahk board needs {MIN_WIDTH}x{MIN_HEIGHT}, this terminal is {width}x{height}"]


def _page(title: str, body: list[str], width: int) -> list[str]:
    return [fit(line, width) for line in [title, ""] + body]


def _waited(since: str | None, now: str) -> str:
    try:
        seconds = (_dt.datetime.fromisoformat(now) - _dt.datetime.fromisoformat(str(since))).total_seconds()
    except (ValueError, TypeError):  # no time, or one without a zone: how long is not known
        return ""
    hours = int(max(seconds, 0) // 3600)
    return f"{hours // 24} d" if hours >= 24 else f"{hours} h"


def overview(snap: dict, items: list[dict], width: int) -> list[str]:
    body = [f"{label:<18} {snap['events'].get(key, 0)}" for label, key in COUNTS]
    body += ["", "Last 7 days.", "", f"{len(items)} waits for you: press n" if items else "Nothing waits for you."]
    if snap.get("error"):
        body += ["", f"! {clean(snap['error'])}"]
    return _page(f"{clean(snap['name'])} · overview", body, width)


def needs(items: list[dict], selected: int, now: str, width: int) -> list[str]:
    body = []
    for index, item in enumerate(items):
        keys = f"[{' '.join(item['keys'])}]" if item["keys"] else "run: " + clean(item["command"])
        what = clean(item.get("role") or item["stage"] or item["kind"])
        body.append(f"{'>' if index == selected else ' '} {clean(item['feature'])}  {item['kind']}: {what}"
                    f"  {_waited(item.get('since'), now)}  {keys}")
    return _page("What needs you", body or ["  Nothing waits for you."], width)


def detail(item: dict, scroll: int, width: int, height: int) -> list[str]:
    body = [clean(item["text"]), ""]
    for line in item.get("detail", []):  # wrapped, not cut: the page scrolls; an indented line goes on the one above
        mark = "  " if str(line).startswith(" ") else "- "
        body += textwrap.wrap(clean(line), max(width - 2, 1), initial_indent=mark, subsequent_indent="  ") or [mark]
    body = body[scroll:scroll + max(height - 4, 1)]
    keys = {"c": "c confirm", "a": "a accept", "r": "r send back"}
    foot = "  ".join(keys[k] for k in item["keys"]) or "run: " + clean(item["command"])
    return _page(f"{clean(item['feature'])} · {item['kind']}", body + ["", foot + "  Esc back"], width)


def features(rows: list[dict], selected: int, width: int) -> list[str]:
    body, last = [], object()
    for index, row in enumerate(rows):  # in the order given, which is the order UP and DOWN move in
        if row.get("stage") != last:
            last = row.get("stage")
            body.append(clean(last) if last else "unreadable")
        mark = ">" if index == selected else " "
        tail = clean(row["error"]) if row.get("error") else f"{clean(row.get('title'))}  {row['done']}/{row['total']}"
        body.append(f"{mark} {clean(row['id'])}  {tail}")
    return _page("Features by stage", body or ["  No feature yet: ahk feature-init <id>"], width)


def evidence(fid: str, rows: list[tuple[str, bool, str]], width: int) -> list[str]:
    body = [f"{'ok ' if ok else 'no '} {name:<14} {clean(why)}" for name, ok, why in rows]
    return _page(f"{clean(fid)} · evidence", body, width)


def projects(paths: list[str], selected: int, width: int) -> list[str]:
    body = [f"{'>' if i == selected else ' '} {clean(path)}" for i, path in enumerate(paths)]
    return _page("Projects (to look, not to decide)", body or ["  No other project is known."], width)


def help_lines(width: int) -> list[str]:
    return _page("Keys", [f"{key:<6} {what}" for key, what in KEYS], width)
