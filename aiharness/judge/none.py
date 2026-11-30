"""Backend used when no judge is available: defer every decision to the user."""
from __future__ import annotations


class NoneJudge:
    name = "none"

    def rank(self, task: str, candidates: list[str]) -> dict:
        return {"backend": self.name, "verdict": "ask_user", "best": None,
                "ranking": [{"candidate": c, "p": None} for c in candidates]}

    def verify(self, task: str, chunks: list[str]) -> dict:
        return {"backend": self.name, "results": [
            {"chunk": c[:160], "relevance": None, "verdict": "unverified"} for c in chunks]}

    def evaluate(self, task: str, checks: list[str]) -> dict:
        return {"backend": self.name, "checks": [
            {"check": c, "yes": None, "verdict": "ask_user"} for c in checks]}

    def gate(self, action: str, intent: str) -> dict:
        return {"backend": self.name, "action": action, "decision": "ask_user",
                "reason": "no judge backend available; a human must approve"}
