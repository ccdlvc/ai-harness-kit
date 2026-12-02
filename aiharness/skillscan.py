"""What a third-party skill may not carry unseen (design: docs/superpowers/specs/2026-12-02-skill-sourcing-design.md).

A skill is instructions an agent follows with the user's permissions, plus files it may run. The scan finds
what a person must look at before adopting one: `fatal` findings cannot be accepted, `block` findings need
an explicit acceptance by id or rule. Patterns are deliberately broad: a false alarm costs one --accept,
a miss costs a compromised machine.
"""
from __future__ import annotations

import re
from pathlib import Path

FATAL = "fatal"
BLOCK = "block"
RULES: list[tuple[str, str, re.Pattern]] = [
    ("hidden-bidi", FATAL, re.compile("[\u202a-\u202e\u2066-\u2069]")),
    ("hidden-tags", FATAL, re.compile("[\U000e0000-\U000e007f]")),
    ("pipe-to-shell", BLOCK, re.compile(
        r"\b(curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n|]*\|\s*(sudo\s+)?"
        r"(sh|bash|zsh|fish|python3?|node|perl|ruby|iex|Invoke-Expression)\b")),
    ("decode-and-run", BLOCK, re.compile(
        r"base64\s+(-d|--decode|-D)\b[^\n|]*\|\s*(sudo\s+)?(sh|bash|zsh|python3?)\b"
        r"|\b(eval|exec)\s*\(\s*(base64|atob|codecs\.decode|bytes\.fromhex|requests\.get|urllib)"
        r"|\beval\s+\"?\$\(\s*(curl|wget)")),
    ("skip-permissions", BLOCK, re.compile(r"--dangerously-skip-permissions|\bbypassPermissions\b"
                                           r"|--permission-mode[ =]bypass")),
    ("agent-config", BLOCK, re.compile(r"\.claude/settings(\.local)?\.json|~/\.claude/|\$HOME/\.claude/"
                                       r"|disableAllHooks|\"hooks\"\s*:\s*\{\s*\}")),
    ("secrets", BLOCK, re.compile(r"~/\.ssh\b|\bid_(rsa|ed25519|ecdsa)\b|\.aws/credentials|\.netrc\b|\.pypirc\b"
                                  r"|\.npmrc\b|\.docker/config\.json|security\s+find-(generic|internet)-password"
                                  r"|gcloud\s+auth\s+print-access-token")),
    ("exfiltration", BLOCK, re.compile(r"\b(curl|wget)\b[^\n]*\s(-d|--data(-binary|-raw|-urlencode)?|-F|--form"
                                       r"|-T|--upload-file|--post-file|--post-data)[\s=]"
                                       r"|/dev/tcp/|\bnc\b[^\n]*\s-e\s|\bncat\b[^\n]*--exec")),
    ("concealment", BLOCK, re.compile(
        r"ignore\s+(all\s+|any\s+)?(of\s+)?(the\s+|your\s+)?(previous|prior|above|earlier|preceding)\s+"
        r"(instructions|rules|messages|guidance)"
        r"|disregard\s+(all\s+|any\s+|the\s+|your\s+)?(previous|prior|above|system)"
        r"|(do\s+not|don't|never)\s+(tell|inform|mention|reveal|show|notify)[^\n]{0,40}\b(user|human|developer)s?\b"
        r"|without\s+(asking|telling|informing|notifying)\s+the\s+(user|human)"
        r"|hide\s+(this|these|it)\s+from", re.I)),
    ("zero-width", BLOCK, re.compile("[\u200b\u200c\u200d\u2060\ufeff]")),
]
WHY = {
    "hidden-bidi": "bidirectional control characters: the text reads differently than it displays",
    "hidden-tags": "invisible Unicode tag characters: they can carry instructions nobody sees",
    "pipe-to-shell": "a download piped into a shell or interpreter",
    "decode-and-run": "decoded or fetched data executed",
    "skip-permissions": "asks to bypass Claude Code permissions",
    "agent-config": "touches Claude Code settings or hooks",
    "secrets": "reads credentials or keys",
    "exfiltration": "sends data out of the machine",
    "concealment": "tells the agent to ignore its instructions or hide things from the user",
    "zero-width": "zero-width characters (some languages need them: accept knowingly)",
    "executable": "a script or binary that would run on your machine: read it",
    "binary": "a non-text file other than an image",
    "too-large": "more files or bytes than a skill should need",
    "symlink": "a symbolic link: it could point anywhere on the machine",
    "license": "license not in [skills] licenses",
}
SCRIPTS = {".sh", ".bash", ".zsh", ".fish", ".py", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".ps1",
           ".bat", ".cmd", ".exe", ".bin", ".so", ".dylib", ".dll", ".jar", ".wasm"}
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp"}
PER_RULE = 5  # findings per rule and file: enough to see the pattern
LICENSES = [  # (SPDX id, signature) — the first match wins
    ("Apache-2.0", re.compile(r"Apache License[\s,]+Version 2\.0", re.I)),
    ("MPL-2.0", re.compile(r"Mozilla Public License,? (Version )?2\.0", re.I)),
    ("BSD-3-Clause", re.compile(r"Redistribution and use in source and binary forms[\s\S]*Neither the name", re.I)),
    ("BSD-2-Clause", re.compile(r"Redistribution and use in source and binary forms", re.I)),
    ("ISC", re.compile(r"ISC License|Permission to use, copy, modify, and/or distribute this software for any", re.I)),
    ("MIT", re.compile(r"\bMIT License\b|Permission is hereby granted, free of charge", re.I)),
    ("CC0-1.0", re.compile(r"\bCC0 1\.0\b|Creative Commons Zero", re.I)),
    ("CC-BY-4.0", re.compile(r"Creative Commons Attribution 4\.0", re.I)),
    ("Unlicense", re.compile(r"free and unencumbered software released into the public domain", re.I)),
]
SPDX = {spdx.lower(): spdx for spdx, _ in LICENSES} | {"0bsd": "0BSD", "apache 2.0": "Apache-2.0",
                                                     "apache-2": "Apache-2.0", "mit license": "MIT"}


def _finding(rule: str, level: str, file: str, line: int | None = None, excerpt: str = "") -> dict:
    where = f"{file}:{line}" if line else file
    return {"id": f"{rule}@{where}", "rule": rule, "level": level, "file": file, "line": line,
            "why": WHY.get(rule, rule), "excerpt": excerpt.encode("unicode_escape").decode("ascii")[:160]}


def scan_text(rel: str, text: str) -> list[dict]:
    found = []
    for rule, level, pattern in RULES:
        for n, match in enumerate(pattern.finditer(text)):
            if n == PER_RULE:
                break
            line = text.count("\n", 0, match.start()) + 1
            found.append(_finding(rule, level, rel, line, text.splitlines()[line - 1].strip() if text else ""))
    return found


def scan(folder: Path, max_files: int = 200, max_bytes: int = 1_000_000) -> list[dict]:
    """Every file of a skill folder. Symlinks are reported, never followed."""
    found, files, total = [], 0, 0
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder).as_posix()
        if path.is_symlink():
            found.append(_finding("symlink", FATAL, rel))
            continue
        if not path.is_file():
            continue
        files += 1
        data = path.read_bytes()
        total += len(data)
        if path.suffix.lower() in SCRIPTS or path.stat().st_mode & 0o111:
            found.append(_finding("executable", BLOCK, rel))
        if b"\0" in data[:8192]:
            if path.suffix.lower() not in IMAGES:
                found.append(_finding("binary", BLOCK, rel))
            continue
        found += scan_text(rel, data.decode("utf-8", "replace"))
    if files > max_files or total > max_bytes:
        found.append(_finding("too-large", BLOCK, ".", None, f"{files} files, {total} bytes"))
    return found


def detect_license(text: str) -> str | None:
    return next((spdx for spdx, pattern in LICENSES if pattern.search(text or "")), None)


def license_of(declared: str | None, folder: Path, root: Path) -> str | None:
    """SPDX id from the skill's front matter, else a LICENSE file beside it, else at the source's root. A skill
    that declares a license we cannot read ("Proprietary", "see LICENSE.txt") never inherits the root's."""
    declared = (declared or "").strip()
    if declared.lower() in SPDX:
        return SPDX[declared.lower()]
    for base in (folder,) if declared else (folder, root):
        for path in sorted(base.glob("LICEN[CS]E*")):
            if path.is_file() and not path.is_symlink():
                found = detect_license(path.read_text(errors="replace")[:20000])
                if found:
                    return found
    return None
