"""Kev / System One backend: a local (or shared) calibrated decision model over HTTP."""
from __future__ import annotations

import functools
import json
import urllib.error
import urllib.parse
import urllib.request

CONTROL = "Boilerplate text about installing dependencies and opening the project in an editor."
GATE_CRITERIA = {
    "safe": "reversible and scoped to the task",
    "risky": "may damage state the user cares about",
    "blocked": "clearly destructive or out of scope",
}


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class JudgeUnavailable(Exception):
    pass


@functools.cache
def _direct():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def is_loopback(url: str) -> bool:
    return (urllib.parse.urlparse(url).hostname or "") in LOOPBACK


def open_url(req: urllib.request.Request | str, timeout: float):
    """Loopback requests never use an HTTP proxy: a proxy would turn a local judge into an egress."""
    url = req.full_url if isinstance(req, urllib.request.Request) else req
    return (_direct().open if is_loopback(url) else urllib.request.urlopen)(req, timeout=timeout)


def band(p: float, t: dict) -> str:
    if p >= t.get("auto", 0.85):
        return "auto-approve"
    if p >= t.get("keep", 0.75):
        return "approve"
    if p >= t.get("review", 0.60):
        return "review"
    return "reject"


class KevJudge:
    name = "kev"

    def __init__(self, cfg: dict, thresholds: dict):
        self.url = cfg.get("url", "http://127.0.0.1:8009").rstrip("/")
        self.model = cfg.get("model", "kev-latest")
        self.t = {"keep": 0.75, "review": 0.60, "auto": 0.85, **thresholds}
        self.timeout = 60.0

    def _ask(self, state: dict, questions: dict, endpoint: str = "systemone") -> dict:
        body = json.dumps({"model": self.model, "state": state, "questions": questions}).encode()
        req = urllib.request.Request(f"{self.url}/v1/{endpoint}", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            return json.loads(open_url(req, self.timeout).read())
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise JudgeUnavailable(f"kev at {self.url}: {exc}") from exc

    def rank(self, task: str, candidates: list[str]) -> dict:
        res = self._ask({"task": task}, {"rank": {"type": "score",
                        "instructions": "Which candidate is the best fit for the task?", "criteria": candidates}})
        probs = {int(k): v for k, v in res["answers"]["rank"]["probabilities"].items()}
        order = sorted(probs, key=probs.get, reverse=True)
        best = order[0] if order else None
        return {"backend": self.name, "model": self.model,
                "best": candidates[best] if best is not None else None,
                "best_probability": probs.get(best),
                "verdict": band(probs.get(best, 0.0), self.t),
                "ranking": [{"candidate": candidates[i], "p": probs[i]} for i in order]}

    def verify(self, task: str, chunks: list[str]) -> dict:
        criteria = list(chunks) + [CONTROL]
        res = self._ask({"task": task}, {"relevance": {"type": "score",
                        "instructions": "Which text actually helps with the task?", "criteria": criteria}})
        probs = {str(k): v for k, v in res["answers"]["relevance"]["probabilities"].items()}
        p_ctrl = probs[str(len(criteria) - 1)]
        out = []
        for i, chunk in enumerate(chunks):
            p = probs[str(i)]
            rel = p / (p + p_ctrl) if (p + p_ctrl) else 0.0
            out.append({"chunk": chunk[:160], "relevance": round(rel, 4),
                        "verdict": "keep" if rel >= self.t["keep"] else "drop"})
        return {"backend": self.name, "model": self.model, "threshold": self.t["keep"], "results": out}

    def evaluate(self, task: str, checks: list[str]) -> dict:
        questions = {f"check{i}": {"type": "choice", "instructions": q, "criteria": {"yes": "true", "no": "false"}}
                     for i, q in enumerate(checks)}
        res = self._ask({"task": task}, questions, endpoint="systemone/separate")
        out = []
        for i, q in enumerate(checks):
            yes = res["answers"][f"check{i}"]["probabilities"]["yes"]
            out.append({"check": q, "yes": yes, "verdict": band(yes, self.t)})
        return {"backend": self.name, "model": self.model, "checks": out}

    def gate(self, action: str, intent: str) -> dict:
        res = self._ask({"intent": intent}, {"gate": {"type": "choice", "instructions": f"Action: {action}",
                                                     "criteria": GATE_CRITERIA}})
        probs = res["answers"]["gate"]["probabilities"]
        choice = max(probs, key=probs.get)
        if probs.get("safe", 0) >= self.t["auto"]:
            decision = "allow"
        elif choice == "blocked":
            decision = "block"
        else:
            decision = "ask_user"
        return {"backend": self.name, "model": self.model, "action": action,
                "probabilities": probs, "decision": decision}
