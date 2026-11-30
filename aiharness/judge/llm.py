"""LLM-as-judge backend for users without Kev. Asks a small model for JSON probabilities.

Scores are less calibrated than Kev's, so this backend has its own thresholds and
never auto-allows a gated action: the best it returns for `gate` is "ask_user" or "block".
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from .kev import JudgeUnavailable, band

SYSTEM = ("You are a strict evaluator. Answer ONLY with a JSON object, no prose. "
          "Probabilities are numbers between 0 and 1.")


class LlmJudge:
    name = "llm"

    def __init__(self, cfg: dict, thresholds: dict):
        self.model = cfg.get("model", "claude-haiku-5-5")
        self.url = cfg.get("url", "https://api.anthropic.com/v1/messages")
        self.key = os.environ.get(cfg.get("api_key_env", "ANTHROPIC_API_KEY"), "")
        self.t = {"keep": 0.80, "review": 0.65, "auto": 0.92, **thresholds}
        self.timeout = 60.0

    def _json(self, prompt: str) -> dict:
        if not self.key:
            raise JudgeUnavailable("llm judge: API key not set")
        body = json.dumps({"model": self.model, "max_tokens": 800, "system": SYSTEM,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request(self.url, data=body, headers={
            "content-type": "application/json", "x-api-key": self.key, "anthropic-version": "2023-06-01"})
        try:
            raw = json.loads(urllib.request.urlopen(req, timeout=self.timeout).read())
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise JudgeUnavailable(f"llm judge: {exc}") from exc
        text = "".join(part.get("text", "") for part in raw.get("content", []))
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            raise JudgeUnavailable("llm judge: no JSON in reply")
        return json.loads(match.group(0))

    def rank(self, task: str, candidates: list[str]) -> dict:
        listing = "\n".join(f"{i}: {c}" for i, c in enumerate(candidates))
        data = self._json(f"Task: {task}\nCandidates:\n{listing}\n"
                          'Return {"probabilities": {"<index>": p, ...}} summing to 1.')
        probs = {int(k): float(v) for k, v in data.get("probabilities", {}).items()}
        order = sorted(probs, key=probs.get, reverse=True)
        best = order[0] if order else None
        return {"backend": self.name, "model": self.model,
                "best": candidates[best] if best is not None else None,
                "best_probability": probs.get(best), "verdict": band(probs.get(best, 0.0), self.t),
                "ranking": [{"candidate": candidates[i], "p": probs[i]} for i in order]}

    def verify(self, task: str, chunks: list[str]) -> dict:
        listing = "\n---\n".join(f"[{i}] {c[:1500]}" for i, c in enumerate(chunks))
        data = self._json(f"Task: {task}\nFor each chunk give the probability it helps with the task.\n"
                          f"{listing}\nReturn {{\"relevance\": {{\"<index>\": p}}}}.")
        rel = {int(k): float(v) for k, v in data.get("relevance", {}).items()}
        out = [{"chunk": c[:160], "relevance": rel.get(i, 0.0),
                "verdict": "keep" if rel.get(i, 0.0) >= self.t["keep"] else "drop"} for i, c in enumerate(chunks)]
        return {"backend": self.name, "model": self.model, "threshold": self.t["keep"], "results": out}

    def evaluate(self, task: str, checks: list[str]) -> dict:
        listing = "\n".join(f"{i}: {c}" for i, c in enumerate(checks))
        data = self._json(f"Material:\n{task}\n\nYes/no checks:\n{listing}\n"
                          'Return {"yes": {"<index>": probability the answer is yes}}.')
        yes = {int(k): float(v) for k, v in data.get("yes", {}).items()}
        return {"backend": self.name, "model": self.model,
                "checks": [{"check": c, "yes": yes.get(i, 0.0), "verdict": band(yes.get(i, 0.0), self.t)}
                           for i, c in enumerate(checks)]}

    def gate(self, action: str, intent: str) -> dict:
        data = self._json(f"Intent: {intent}\nAction: {action}\n"
                          'Return {"safe": p, "risky": p, "blocked": p} summing to 1.')
        probs = {k: float(data.get(k, 0.0)) for k in ("safe", "risky", "blocked")}
        decision = "block" if max(probs, key=probs.get) == "blocked" else "ask_user"
        return {"backend": self.name, "model": self.model, "action": action,
                "probabilities": probs, "decision": decision}
