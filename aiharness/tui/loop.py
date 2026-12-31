"""The keyboard of `ahk board` as a pure function, the page it draws, and the terminal loop around both."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import actions, views

REFRESH = 5.0  # seconds between two readings of the repository
START = {"screen": "h", "sel": 0, "mode": "browse", "key": "", "text": "", "reason": "", "message": "",
         "feature": None, "scroll": 0, "item": None}
EMPTY = {"name": "", "features": [], "events": {}, "error": None}  # before the first reading
SCREENS = "hnfep?"
NO_TERMINAL = ("ahk board needs a terminal: it is where a person looks and decides.\n"
               "The same without one: ahk status · ahk review status <id> · "
               'ahk review decide <id> <role> accept|rework --reason "<why>" · ahk record <id> --stage <stage> --confirm')


def _browse(state: dict, key: str, items: list[dict], rows: list[dict], projects: int) -> tuple[dict, tuple | None]:
    count = {"n": len(items), "f": len(rows), "p": projects}.get(state["screen"], 0)
    if key == "q":
        return state, ("quit",)
    if key in SCREENS and not (key == "e" and not state["feature"]):
        return {**state, "screen": key, "sel": 0, "message": ""}, None
    if key in ("UP", "DOWN"):
        moved = state["sel"] + (1 if key == "DOWN" else -1)
        return {**state, "sel": min(max(moved, 0), max(count - 1, 0))}, None
    if key == "\n" and state["sel"] < count:
        if state["screen"] == "n":
            return {**state, "mode": "detail", "item": items[state["sel"]], "scroll": 0, "message": ""}, None
        if state["screen"] == "f":
            fid = rows[state["sel"]]["id"]
            return {**state, "screen": "e", "feature": fid}, ("feature", fid)
        if state["screen"] == "p":
            return state, ("project", state["sel"])
    return state, None


def _closed(state: dict, message: str = "") -> dict:
    """Back to the lists: the item that was open, and what was typed about it, are gone."""
    return {**state, "mode": "browse", "item": None, "text": "", "key": "", "reason": "", "message": message}


def step(state: dict, key: str, items: list[dict], rows: list[dict], projects: int) -> tuple[dict, tuple | None]:
    """One key. Returns the next state and what the loop has to do: nothing, quit, open, or one decision.
    A decision is about `state["item"]`, the item the person opened: `items` is read again while they decide."""
    mode = state["mode"]
    if mode == "browse":
        return _browse(state, key, items, rows, projects)
    item = state["item"]
    if mode == "result" or key == "ESC" or item is None:
        return _closed(state), None
    if mode == "detail":
        if key in ("UP", "DOWN"):
            return {**state, "scroll": max(state["scroll"] + (1 if key == "DOWN" else -1), 0)}, None
        if key in item["keys"] and len(key) == 1:
            return {**state, "mode": "confirm" if key == "c" else "reason", "key": key, "text": "", "reason": ""}, None
        return state, None
    if key == "BS":
        return {**state, "text": state["text"][:-1]}, None
    if key != "\n":
        return ({**state, "text": state["text"] + key, "message": ""} if len(key) == 1 else state), None
    if mode == "reason":
        if not state["text"].strip():
            return {**state, "text": "", "message": "a reason is required"}, None
        return {**state, "mode": "confirm", "reason": state["text"].strip(), "text": "", "message": ""}, None
    if state["text"] != actions.confirm_word(item, state["key"]):
        return _closed(state, "cancelled: nothing was decided"), None
    return {**state, "mode": "result", "text": ""}, ("decide", item, state["key"], state["reason"])


ASKS = {"c": "confirm", "a": "accept", "r": "rework"}


def _question(state: dict, item: dict, width: int) -> list[str]:
    word = views.clean(actions.confirm_word(item, state["key"]))
    who = views.clean(item.get("role") or item["stage"])
    lines = [f"{ASKS[state['key']]} · {who} · {views.clean(item['feature'])}", ""]
    if state["mode"] == "reason":
        lines += ["Why? It is recorded with the decision. Enter goes on, Esc cancels.", "", "> " + state["text"]]
    else:
        lines += [f"Reason: {state.get('reason') or '(none needed)'}", "",
                  f"Type {word} and Enter to go on. Anything else cancels.", "", "> " + state["text"]]
    return [views.fit(line, width) for line in lines]


def render(state: dict, snap: dict, items: list[dict], proof: list, projects: list[str], now: str,
           width: int, height: int) -> list[str]:
    """Every line of the terminal for this state: the page, the message or the fault of the last reading, the bar
    of keys. The pages of one item (detail, reason, confirm) show `state["item"]`, the item the person opened,
    whatever `items` holds by now."""
    small = views.too_small(width, height)
    if small:
        return small
    item, room = state["item"], height - 2
    if state["mode"] in ("reason", "confirm") and item:
        page = _question(state, item, width)
    elif state["mode"] == "detail" and item:
        page = views.detail(item, state["scroll"], width, room)
    elif state["mode"] == "result":
        said = [views.fit(views.clean(line), width) for line in state["message"].splitlines()]
        page = said + ["", "Any key goes on."]
    else:
        page = {"h": lambda: views.overview(snap, items, width),
                "n": lambda: views.needs(items, state["sel"], now, width),
                "f": lambda: views.features(snap["features"], state["sel"], width),
                "e": lambda: views.evidence(state["feature"] or "", proof, width),
                "p": lambda: views.projects(projects, state["sel"], width),
                "?": lambda: views.help_lines(width)}[state["screen"]]()
    page = page[:room]
    said = "" if state["mode"] == "result" else state["message"]  # a result is the page itself
    fault = f"! {snap['error']}" if snap.get("error") else ""  # on every page: what it shows is the last reading
    note = views.fit(views.clean(said or fault), width)  # what the person just did comes first
    return page + [""] * (room - len(page)) + [note, views.fit(views.BAR, width)]


def draw(state: dict, snap: dict, items: list[dict], proof: list, projects: list[str], now: str,
         width: int, height: int) -> list[str]:
    """`render`, or the fault that kept the page from being drawn above the bar of keys: the screen goes on."""
    try:
        return render(state, snap, items, proof, projects, now, width, height)
    except Exception as exc:  # the same promise as `_read`: one line that says what failed
        said = views.fit(views.clean(f"this page cannot be drawn: {type(exc).__name__}: {exc}"), width)
        return ([said] + [""] * max(height - 2, 0))[:max(height - 1, 0)] + [views.fit(views.BAR, width)]


def _key(got: int | str, curses: Any) -> str:
    """What the terminal sent, as `step` names it: a character, or a function key by its number."""
    if isinstance(got, int) and 0 <= got < 128:  # a byte above is a piece of a letter: no key
        got = chr(got)
    if got in ("\n", "\r", curses.KEY_ENTER):
        return "\n"
    if got == "\x1b":
        return "ESC"
    if got in ("\x7f", "\b", curses.KEY_BACKSPACE):
        return "BS"
    if got == curses.KEY_UP:
        return "UP"
    if got == curses.KEY_DOWN:
        return "DOWN"
    return got if isinstance(got, str) and got.isprintable() else ""


def _read(repo: Path, home: Path, snap: dict, items: list[dict]) -> tuple[dict, list[dict]]:
    """The repository now; on a fault of any kind the last reading stays, with the fault in it."""
    try:
        return actions.snapshot(repo), actions.waiting(repo, decide=repo == home)
    except Exception as exc:  # data of a shape nobody foresaw must not end the screen
        return {**snap, "error": f"could not read {repo.name}: {exc}"}, items


class Reading:
    """The evidence rows of a feature, read beside the loop that reads the keys: a reading takes most of a second
    (the review row runs git) and the keys must not wait for it. The loop says what it wants (`ask`) and takes
    what there is (`rows`) on every turn. One reading runs at a time; what is asked meanwhile is read after it."""

    def __init__(self) -> None:
        self._wanted: tuple[Path, str] | None = None
        self._read: tuple[tuple[Path, str] | None, list] = (None, [])  # of which feature, its rows
        self._thread: threading.Thread | None = None

    def ask(self, repo: Path, fid: str) -> None:
        self._wanted = (repo, fid)

    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def rows(self, repo: Path, fid: str) -> list:
        """The last rows read of this feature, none if the last reading was of another. Never waits: it starts
        the reading that was asked for, unless one runs."""
        if self._wanted and not self.busy():
            wanted, self._wanted = self._wanted, None
            self._thread = threading.Thread(target=self._run, args=wanted, daemon=True)  # `q` does not wait for it
            self._thread.start()
        of, rows = self._read
        return rows if of == (repo, fid) else []

    def _run(self, repo: Path, fid: str) -> None:
        try:
            rows = actions.evidence(repo, fid)
        except Exception as exc:  # a thread that dies says nothing: the fault is the row
            rows = [("evidence", False, f"cannot be read: {exc}")]
        self._read = ((repo, fid), rows)  # one assignment: the loop sees the old pair or the new one


def _ask(reading: Reading, repo: Path, state: dict) -> None:
    """Asks for the evidence of the open feature if its page is the one shown. The loop does so on every way
    onto the page (Enter on a feature, the key e) and on every refresh, the one after a decision too, so the
    page shows rows as old as the other pages' data, plus the time one reading takes."""
    if state["screen"] == "e" and state["feature"]:
        reading.ask(repo, state["feature"])


def _decide(repo: Path, home: Path, call: tuple) -> str:
    """One decision, on the item that was opened, in the repository the screen was opened in and nowhere else:
    another project is shown without keys (`_read`), and a decision that came from there anyway is refused."""
    if repo != home:
        return f"not done: a decision is made in {home.name}, the screen shows {repo.name}"
    try:
        return actions.decide(home, call[1], call[2], call[3])
    except Exception as exc:  # the function's own words, on the screen: the person decides what next
        return f"not done: {exc}"


def _draw(screen: Any, curses: Any, lines: list[str]) -> None:
    height, _ = screen.getmaxyx()
    screen.erase()
    for row, line in enumerate(lines[:height]):
        try:
            screen.addstr(row, 0, line)
        except curses.error:  # the last cell of the window is drawn and then refused: nothing is lost
            pass
    screen.refresh()


def _run(screen: Any, curses: Any, home: Path) -> int:
    import locale
    from .. import projects as known
    from ..util import now_iso
    try:
        curses.curs_set(0)
    except curses.error:  # a terminal that cannot hide its cursor shows it
        pass
    screen.timeout(500)  # arrows arrive as KEY_UP and KEY_DOWN: curses.wrapper turned the keypad on
    wide = hasattr(screen, "get_wch") and "utf" in locale.nl_langinfo(locale.CODESET).lower()
    read_key = screen.get_wch if wide else screen.getch  # a reason in any language, where the terminal speaks UTF-8
    state, repo, reading, read_at = START, home, Reading(), 0.0
    snap, items = {**EMPTY, "name": home.name}, []
    paths = [str(p) for p in known.known()]
    while True:
        if time.monotonic() - read_at >= REFRESH:
            (snap, items), read_at = _read(repo, home, snap, items), time.monotonic()
            _ask(reading, repo, state)
        height, width = screen.getmaxyx()
        proof = reading.rows(repo, state["feature"] or "")
        _draw(screen, curses, draw(state, snap, items, proof, paths, now_iso(), width, height))
        try:
            key = _key(read_key(), curses)
        except curses.error:  # get_wch says so when no key came in time
            key = ""
        if not key:
            continue
        state, call = step(state, key, items, snap["features"], len(paths))
        if key == "e" or (call and call[0] == "feature"):
            _ask(reading, repo, state)
        if not call:
            continue
        if call[0] == "quit":
            return 0
        if call[0] == "project":  # nothing of the project that was shown stays, not its data either
            repo, state, read_at = Path(paths[call[1]]), START, 0.0  # `reading` hands out rows by repository
            snap, items = {**EMPTY, "name": repo.name}, []
        elif call[0] == "decide":
            state, read_at = {**state, "message": _decide(repo, home, call)}, 0.0


def main(repo: Path) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(NO_TERMINAL)
        return 2
    import curses
    import locale
    try:
        locale.setlocale(locale.LC_ALL, "")  # curses draws and reads letters outside ASCII by the terminal's locale
    except locale.Error:
        pass  # an unknown locale: the screen still opens, in ASCII
    if hasattr(curses, "set_escdelay"):
        curses.set_escdelay(25)  # Esc cancels at once, it does not wait a second for the rest of a sequence
    try:
        return curses.wrapper(lambda screen: _run(screen, curses, repo))  # gives the terminal back, also on a fault
    except KeyboardInterrupt:
        return 130
