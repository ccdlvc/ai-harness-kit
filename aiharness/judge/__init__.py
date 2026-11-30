"""Judge: one interface (rank · verify · evaluate · gate), pluggable backends.

Every result carries `backend` so the ledger can tell which judge decided.
Backend `none` never decides on its own: it returns verdict "ask_user".
"""
from __future__ import annotations

import os
import urllib.error
import urllib.request
from typing import Protocol

from . import kev, llm, none


class Judge(Protocol):
    name: str

    def rank(self, task: str, candidates: list[str]) -> dict: ...
    def verify(self, task: str, chunks: list[str]) -> dict: ...
    def evaluate(self, task: str, checks: list[str]) -> dict: ...
    def gate(self, action: str, intent: str) -> dict: ...


def _kev_alive(url: str) -> bool:
    try:
        urllib.request.urlopen(f"{url.rstrip('/')}/v1/systemone", timeout=1)
        return True
    except urllib.error.HTTPError:
        return True  # 405 Method Not Allowed on GET means the server is up
    except Exception:
        return False


def get(cfg: dict) -> Judge:
    jcfg = cfg.get("judge", {})
    backend = os.environ.get("AI_HARNESS_JUDGE") or jcfg.get("backend", "auto")
    thresholds = jcfg.get("thresholds", {})
    if backend in ("kev", "auto"):
        kcfg = jcfg.get("kev", {})
        if backend == "kev" or _kev_alive(kcfg.get("url", "http://127.0.0.1:8009")):
            return kev.KevJudge(kcfg, thresholds.get("kev", {}))
    if backend in ("llm", "auto"):
        lcfg = jcfg.get("llm", {})
        if backend == "llm" or os.environ.get(lcfg.get("api_key_env", "ANTHROPIC_API_KEY")):
            return llm.LlmJudge(lcfg, thresholds.get("llm", {}))
    return none.NoneJudge()
