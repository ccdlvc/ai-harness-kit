"""Judge: one interface (rank · verify · evaluate · gate), pluggable backends.

Every result carries `backend` so the ledger can tell which judge decided.
Backend `none` never decides on its own: it returns verdict "ask_user".
"""
from __future__ import annotations

import os
import urllib.error
from typing import Protocol

from .. import egress
from . import kev, llm, none


class Judge(Protocol):
    name: str

    def rank(self, task: str, candidates: list[str]) -> dict: ...
    def verify(self, task: str, chunks: list[str]) -> dict: ...
    def evaluate(self, task: str, checks: list[str]) -> dict: ...
    def gate(self, action: str, intent: str) -> dict: ...


def _kev_alive(url: str) -> bool:
    try:
        kev.open_url(f"{url.rstrip('/')}/v1/models", timeout=1)
        return True
    except urllib.error.HTTPError:
        return True  # any HTTP answer (401 behind an API key, 404 on an older kev) means the server is up
    except Exception:
        return False


class Guarded:
    """A judge that may send text off this machine is an egress (design §11.1): every string is redacted, and
    free text whose class may not reach the judge's provider raises JudgeUnavailable, so callers fall back
    to asking the user. Callers holding classified items (RAG chunks, experience) check `egress.denied`
    against `provider` before sending them."""

    def __init__(self, inner: Judge, cfg: dict, provider: str):
        self._inner, self._cfg, self.provider, self.name = inner, cfg, provider, inner.name

    @property
    def timeout(self) -> float:
        return self._inner.timeout

    @timeout.setter
    def timeout(self, value: float) -> None:
        self._inner.timeout = value  # hooks shorten it; it must reach the backend's HTTP call

    def _out(self, value: str | list[str]) -> str | list[str]:
        cls = egress.denied(self._cfg, {"source": "default"}, self.provider)
        if cls:
            raise kev.JudgeUnavailable(f"classification {cls} may not be sent to judge provider {self.provider}")
        return egress.text(self._cfg, value) if isinstance(value, str) else [egress.text(self._cfg, v) for v in value]

    def rank(self, task: str, candidates: list[str]) -> dict:
        return self._inner.rank(self._out(task), self._out(candidates))

    def verify(self, task: str, chunks: list[str]) -> dict:
        return self._inner.verify(self._out(task), self._out(chunks))

    def evaluate(self, task: str, checks: list[str]) -> dict:
        return self._inner.evaluate(self._out(task), self._out(checks))

    def gate(self, action: str, intent: str) -> dict:
        return self._inner.gate(self._out(action), self._out(intent))


def _guarded(judge: Judge, cfg: dict, bcfg: dict) -> Judge:
    """Only a kev on loopback counts as local (it connects directly, never through a proxy). An llm judge is
    always guarded: a loopback URL may be a gateway or tunnel that forwards anywhere."""
    if judge.name == "kev" and kev.is_loopback(judge.url):
        return judge
    return Guarded(judge, cfg, bcfg.get("provider", judge.name))


def get(cfg: dict, probe: bool = True) -> Judge:
    jcfg = cfg.get("judge", {})
    backend = os.environ.get("AHK_JUDGE") or jcfg.get("backend", "auto")
    thresholds = jcfg.get("thresholds", {})
    if backend in ("kev", "auto"):
        kcfg = jcfg.get("kev", {})
        if backend == "kev" or (probe and _kev_alive(kcfg.get("url", "http://127.0.0.1:8009"))):
            return _guarded(kev.KevJudge(kcfg, thresholds.get("kev", {})), cfg, kcfg)
    if backend in ("llm", "auto"):
        lcfg = jcfg.get("llm", {})
        if backend == "llm" or os.environ.get(lcfg.get("api_key_env", "ANTHROPIC_API_KEY")):
            return _guarded(llm.LlmJudge(lcfg, thresholds.get("llm", {})), cfg, lcfg)
    return none.NoneJudge()
