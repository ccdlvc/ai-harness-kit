"""Metadata-only notifications (Slack webhook or Telegram bot) from the event log.

Only allowlisted keys leave the machine: never content, logs or customer data.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from . import config, events
from .util import in_eval

ALLOWED_KEYS = ("type", "feature", "stage", "judge", "question", "owner", "page_id", "suites", "decision", "action_name")


def _text(repo: Path, event: dict) -> str:
    parts = [f"[harness] {repo.name}"] + [f"{k}={event[k]}" for k in ALLOWED_KEYS if event.get(k)]
    return " · ".join(str(p) for p in parts)[:500]


def _post(url: str, body: dict) -> None:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10).read()


def send(cfg: dict, text: str) -> bool:
    ncfg = cfg.get("notify", {})
    kind = ncfg.get("type", "none")
    try:
        if kind == "slack":
            url = os.environ.get(ncfg.get("webhook_env", "AHK_SLACK_WEBHOOK"), "")
            if not url:
                return False
            _post(url, {"text": text})
            return True
        if kind == "telegram":
            token = os.environ.get(ncfg.get("telegram_token_env", ""), "")
            chat = os.environ.get(ncfg.get("telegram_chat_env", ""), "")
            if not (token and chat):
                return False
            _post(f"https://api.telegram.org/bot{token}/sendMessage", {"chat_id": chat, "text": text})
            return True
    except (urllib.error.URLError, OSError):
        return False
    return False


def flush(repo: Path) -> int:
    if in_eval():  # replayed runs are synthetic: nobody should be told about them
        return 0
    cfg = config.load(repo)
    if cfg.get("notify", {}).get("type", "none") == "none":
        return 0
    wanted = set(cfg["notify"].get("events", []))
    offset_file = repo / ".harness" / "notify.offset"
    offset = int(offset_file.read_text()) if offset_file.is_file() else 0
    log = events.read(repo)
    sent = 0
    for i, event in enumerate(log[offset:], start=offset):
        if event["type"] in wanted:
            if not send(cfg, _text(repo, event)):
                offset_file.write_text(str(i))  # retry from here next time
                return sent
            sent += 1
    offset_file.parent.mkdir(parents=True, exist_ok=True)
    offset_file.write_text(str(len(log)))
    return sent
