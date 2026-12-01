"""Egress guard (design §11.1): one gate for everything sent to the model provider.

Items whose classification may not go to the provider become placeholders (the agent learns a source
exists and can ask the user); the rest are redacted. Withheld items are logged without content.
"""
from __future__ import annotations

from pathlib import Path

from .knowledge.redact import redact, sensitive_fields
from .util import append_jsonl, now_iso

SOURCE_DEFAULT = {"code": "internal", "rules": "internal", "experience": "internal"}
TEXT_FIELDS = ("title", "summary", "full", "text")


def provider(cfg: dict) -> str:
    return cfg.get("model_provider", "anthropic")


def classification(item: dict) -> str:
    meta = item.get("meta") or {}
    return str(meta.get("classification") or SOURCE_DEFAULT.get(item.get("source"), "internal"))


def allowed(cfg: dict, cls: str) -> bool:
    targets = cfg.get("egress", {}).get(cls)
    return targets is not None and ("*" in targets or provider(cfg) in targets)  # unknown class: fail closed


def text(cfg: dict, s: str) -> str:
    return redact(s, sensitive_fields(cfg))


def guard(repo: Path, cfg: dict, items: list[dict]) -> list[dict]:
    fields = sensitive_fields(cfg)
    out = []
    for item in items:
        cls = classification(item)
        if allowed(cfg, cls):
            out.append({**item, **{k: redact(item[k], fields) for k in TEXT_FIELDS if isinstance(item.get(k), str)}})
            continue
        append_jsonl(repo / ".harness" / "context" / "log.jsonl",
                     {"at": now_iso(), "kind": "withheld", "id": item.get("id"), "source": item.get("source"),
                      "classification": cls, "provider": provider(cfg)})
        out.append({"id": item.get("id"), "source": item.get("source"), **{k: "" for k in TEXT_FIELDS},
                    "title": f"[withheld: {cls}]", "withheld": cls})
    return out
