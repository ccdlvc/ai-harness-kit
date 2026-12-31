"""The keyboard of `ahk board` as a pure function, the page it draws, and the terminal loop around both."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from . import actions, views

REFRESH = 5.0  # seconds between two readings of the repository
START = {"screen": "h", "sel": 0, "mode": "browse", "key": "", "text": "", "reason": "", "message": "",
         "feature": None, "scroll": 0, "item": None}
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
