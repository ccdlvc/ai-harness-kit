"""Egress guard (design §11.1): one gate for everything that leaves the machine.

Destinations: the model provider (`model_provider`) and a remote judge (§4, see `judge.Guarded`). An item's
classes are its own `classification`, which may only raise the bar, plus the trusted floor for its RAG scope
or context source (`knowledge.classification`, never read from a project's harness.toml). Every class must
be allowed for the destination in `[egress]`; unknown or empty classes are withheld (fail closed).

A withheld item becomes a placeholder with an opaque id, so the agent learns a source exists and can ask
the user without seeing its name; the local, content-free log keeps the real id for the user.
"""
from __future__ import annotations

import secrets
from pathlib import Path

from .knowledge.redact import redact, sensitive_fields
from .util import append_jsonl, now_iso

TEXT_FIELDS = ("title", "summary", "full", "text")
UNCLASSIFIED = "unclassified"


def provider(cfg: dict) -> str:
    return cfg.get("model_provider", "anthropic")


def classes(cfg: dict, item: dict) -> list[str]:
    """The document's own class first (the more telling label), then the trusted floor."""
    meta = item.get("meta") or {}
    own = [str(meta["classification"]).strip() or UNCLASSIFIED] if "classification" in meta else []
    keys = (item.get("scopes") or [item.get("scope")]) if item.get("source") == "rag" else [item.get("source", "default")]
    floors = cfg.get("knowledge", {}).get("classification", {})
    return own + [str(floors.get(k) or UNCLASSIFIED) for k in keys]


def allowed(cfg: dict, cls: str, to: str) -> bool:
    targets = cfg.get("egress", {}).get(cls)
    return isinstance(targets, list) and ("*" in targets or to in targets)


def denied(cfg: dict, item: dict, to: str) -> str | None:
    """The first class of `item` that may not be sent to provider `to`, or None."""
    return next((c for c in classes(cfg, item) if not allowed(cfg, c, to)), None)


def text(cfg: dict, s: str) -> str:
    return redact(s, sensitive_fields(cfg))


def guard(repo: Path, cfg: dict, items: list[dict], to: str | None = None, log: bool = True) -> list[dict]:
    to = to or provider(cfg)
    fields = sensitive_fields(cfg)
    out = []
    for item in items:
        if item.get("withheld"):  # already a placeholder: keep its label, do not log it twice
            out.append(item)
            continue
        cls = denied(cfg, item, to)
        if cls is None:
            out.append({**item, **{k: redact(item[k], fields) for k in TEXT_FIELDS if isinstance(item.get(k), str)}})
            continue
        handle = f"withheld:{secrets.token_hex(5)}"  # random: a guessed source name cannot be confirmed
        if log:
            append_jsonl(repo / ".harness" / "context" / "log.jsonl",
                         {"at": now_iso(), "kind": "withheld", "handle": handle, "id": item.get("id"),
                          "source": item.get("source"), "classification": cls, "provider": to})
        out.append({"id": handle, "source": item.get("source"), **{k: "" for k in TEXT_FIELDS},
                    "title": f"[withheld: {cls}]", "withheld": cls})
    return out
