"""Remove secrets and sensitive values before any text leaves the machine."""
from __future__ import annotations

import re
from pathlib import Path

PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[REDACTED KEY]"),
    (re.compile(r"\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@", re.I), r"\1[REDACTED]@"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED AWS KEY]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,})\b"), "[REDACTED TOKEN]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/-]{16,}=*"), r"\1 [REDACTED]"),
    (re.compile(r"""(?i)\b(password|passwd|pwd|secret|api[_-]?key|token)\b(["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|\S+)"""),
     r"\1\2[REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED EMAIL]"),
]


def sensitive_fields(cfg: dict) -> list[str]:
    comp = cfg.get("compliance", {})
    fields = list(comp.get("sensitive_fields", []))
    file = comp.get("sensitive_fields_file")
    if file:
        for org_path in cfg.get("_user", {}).get("orgs", {}).values():
            path = Path(org_path).expanduser() / file
            if path.is_file():
                fields += [ln.strip("-* \t") for ln in path.read_text().splitlines() if ln.strip("-* \t")]
    return fields


def redact(text: str, fields: list[str] | tuple = ()) -> str:
    for pattern, repl in PATTERNS:
        text = pattern.sub(repl, text)
    for name in fields:
        text = re.sub(rf"""(?i)(\b{re.escape(name)}\b["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|\S+)""", r"\1[REDACTED]", text)
    return text
