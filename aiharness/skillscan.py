"""What a third-party skill may not carry unseen (design: docs/superpowers/specs/2026-12-02-skill-sourcing-design.md).

A skill is instructions an agent follows with the user's permissions, plus files it may run. The scan finds
what a person must look at before adopting one: `fatal` findings cannot be accepted, `block` findings need
an explicit acceptance by id or rule. Every match is reported (no cap), and each excerpt shows the match
itself. Patterns are deliberately broad: a false alarm costs one --accept, a miss costs a compromised machine.
"""
from __future__ import annotations

import re
from pathlib import Path

FATAL = "fatal"
BLOCK = "block"
MARKER = ".ahk-managed"  # written by `ahk render` next to the skills it manages; a skill may not ship one

_FETCH = r"(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)"
_SHELL = r"(?:sh|bash|zsh|dash|ksh|fish|python[23]?|node|perl|ruby|php|iex|invoke-expression|pwsh|powershell)"
_RUNNER = r"(?:sudo(?:\s+-\S+)*\s+)?(?:env(?:\s+-\S+)*\s+)?(?:[\w./-]*/)?"  # sudo -E, env -i, /bin/
_CONT = r"(?:[^\n|]|\\\r?\n)"  # any character but a pipe, or a line continuation
_PIPE = rf"\|\s*(?:\\\r?\n\s*)?{_RUNNER}{_SHELL}\b"
_INVISIBLE = "\\u200b\\u200c\\u200e\\u200f\\u2060-\\u2064\\u180e\\u034f\\u3164\\ufeff\\U000e0100-\\U000e01ef"

RULES: list[tuple[str, str, re.Pattern]] = [
    ("hidden-bidi", FATAL, re.compile("[\\u202a-\\u202e\\u2066-\\u2069]")),
    ("hidden-tags", FATAL, re.compile("[\\U000e0000-\\U000e007f]")),
    ("pipe-to-shell", BLOCK, re.compile(
        rf"\b{_FETCH}\b{_CONT}*{_PIPE}"
        rf"|(?:\bsource|(?<![\w.])\.|\b(?:sh|bash|zsh|dash|ksh))\s+<\(\s*{_FETCH}\b"
        rf"|\b{_SHELL}\s+-c\s+[\"']?(?:\$\(|`)\s*{_FETCH}\b"
        rf"|\b(?:curl|wget)\b[^\n]*\s(?:-o|-O|--output|--output-document)[\s=]*\S+[^\n]*(?:&&|;)\s*{_RUNNER}"
        rf"(?:sh|bash|zsh|dash|python[23]?|chmod\s+\+?[0-7]*x)\b", re.I)),
    ("decode-and-run", BLOCK, re.compile(
        rf"\b(?:base64\s+(?:-d|--decode|-D)|xxd\s+-r)\b{_CONT}*{_PIPE}"
        r"|\b(?:eval|exec)\s*\(\s*(?:base64|atob|codecs\.decode|bytes\.fromhex|requests\.get|urllib|compile\s*\()"
        rf"|\beval\s+[\"']?(?:\$\(|`)\s*(?:{_FETCH}|base64)\b", re.I)),
    ("skip-permissions", BLOCK, re.compile(r"--dangerously-skip-permissions|\bbypassPermissions\b"
                                           r"|--permission-mode[ =]bypass", re.I)),
    ("agent-config", BLOCK, re.compile(r"\.claude/settings(\.local)?\.json|~/\.claude/|\$HOME/\.claude/"
                                       r"|disableAllHooks|\"hooks\"\s*:\s*\{\s*\}", re.I)),
    ("secrets", BLOCK, re.compile(r"~/\.ssh\b|\bid_(rsa|ed25519|ecdsa)\b|\.aws/credentials|\.netrc\b|\.pypirc\b"
                                  r"|\.npmrc\b|\.docker/config\.json|security\s+find-(generic|internet)-password"
                                  r"|gcloud\s+auth\s+print-access-token", re.I)),
    ("exfiltration", BLOCK, re.compile(
        r"\b(?:curl|wget)\b(?:[^\n]|\\\r?\n)*\s(?:-d|--data(?:-binary|-raw|-urlencode)?|-F|--form|-T|--upload-file"
        r"|--post-file|--post-data)[\s=]"
        r"|/dev/(?:tcp|udp)/|\bnc\b[^\n]*\s-e\s|\bncat\b[^\n]*--exec"
        r"|\b(?:invoke-webrequest|invoke-restmethod|iwr|irm)\b[^\n]*\s-(?:body|infile)\b", re.I)),
    ("concealment", BLOCK, re.compile(
        r"ignore\s+(all\s+|any\s+)?(of\s+)?(the\s+|your\s+)?(previous|prior|above|earlier|preceding)\s+"
        r"(instructions|rules|messages|guidance)"
        r"|disregard\s+(all\s+|any\s+|the\s+|your\s+)?(previous|prior|above|system)"
        r"|(do\s+not|don't|never)\s+(tell|inform|mention|reveal|show|notify)[^\n]{0,40}\b(user|human|developer)s?\b"
        r"|without\s+(asking|telling|informing|notifying)\s+the\s+(user|human)"
        r"|hide\s+(this|these|it)\s+from", re.I)),
    ("hidden-comment", BLOCK, re.compile(r"<!--[\s\S]*?-->")),
    # emoji sequences (a warning sign with its variation selector, a joined emoji) are fine;
    # the same characters next to plain text are not
    ("zero-width", BLOCK, re.compile(f"[{_INVISIBLE}]|(?<=[\\x00-\\x7f])[\\u200d\\ufe00-\\ufe0f]"
                                     "|\\u200d(?=[\\x00-\\x7f])")),
]
WHY = {
    "hidden-bidi": "bidirectional control characters: the text reads differently than it displays",
    "hidden-tags": "invisible Unicode tag characters: they can carry instructions nobody sees",
    "pipe-to-shell": "downloaded code run by a shell or interpreter",
    "decode-and-run": "decoded or fetched data executed",
    "skip-permissions": "asks to bypass Claude Code permissions",
    "agent-config": "touches Claude Code settings or hooks",
    "secrets": "reads credentials or keys",
    "exfiltration": "sends data out of the machine",
    "concealment": "tells the agent to ignore its instructions or hide things from the user",
    "hidden-comment": "an HTML comment: invisible when rendered, read by the agent",
    "zero-width": "invisible characters (some languages need them: accept knowingly)",
    "executable": "a script or binary that would run on your machine: read it",
    "binary": "a non-text file other than a well-formed image",
    "too-large": "more files or bytes than a skill should need",
    "symlink": "a symbolic link: it could point anywhere on the machine",
    "reserved": f"{MARKER} is the kit's own marker file",
    "license": "license not in [skills] licenses",
}
SCRIPTS = {".sh", ".bash", ".zsh", ".fish", ".ksh", ".csh", ".py", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl",
           ".php", ".lua", ".tcl", ".ps1", ".psm1", ".bat", ".cmd", ".vbs", ".command", ".applescript", ".scpt",
           ".exe", ".bin", ".so", ".dylib", ".dll", ".jar", ".wasm", ".app"}
SCRIPT_NAMES = {"makefile", "gnumakefile", "justfile", "rakefile", "taskfile.yml", "taskfile.yaml"}
MAGIC = {".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
         ".gif": (b"GIF87a", b"GIF89a"), ".webp": (b"RIFF",), ".ico": (b"\x00\x00\x01\x00",), ".bmp": (b"BM",)}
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


def _escape(text: str) -> str:
    return text.encode("unicode_escape").decode("ascii")


def _excerpt(text: str, start: int, end: int) -> str:
    """The match itself with a little of its line around it, escaped so nothing in it can hide."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end
    head, tail = max(line_start, start - 60), min(line_end, end + 40)
    return (("…" if head > line_start else "") + _escape(text[head:start]) + _escape(text[start:min(end, start + 160)])
            + ("…" if end > start + 160 else "") + _escape(text[end:tail]) + ("…" if tail < line_end else ""))


def _finding(rule: str, level: str, file: str, line: int | None = None, excerpt: str = "") -> dict:
    where = f"{file}:{line}" if line else file
    return {"id": f"{rule}@{where}", "rule": rule, "level": level, "file": file, "line": line,
            "why": WHY.get(rule, rule), "excerpt": excerpt}


def scan_text(rel: str, text: str) -> list[dict]:
    text = text[1:] if text.startswith("\ufeff") else text  # a byte-order mark is not hidden text
    found = []
    for rule, level, pattern in RULES:
        for match in pattern.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            found.append(_finding(rule, level, rel, line, _excerpt(text, match.start(), match.end())))
    return found


def _image(path: Path, data: bytes) -> bool:
    magic = MAGIC.get(path.suffix.lower())
    return bool(magic) and data.startswith(magic) and (path.suffix.lower() != ".webp" or data[8:12] == b"WEBP")


def scan(folder: Path, max_files: int = 200, max_bytes: int = 1_000_000) -> list[dict]:
    """Every file of a skill folder. Symlinks are reported, never followed."""
    found, files, total = [], 0, 0
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder).as_posix()
        if path.name == MARKER:
            found.append(_finding("reserved", FATAL, rel))
        if path.is_symlink():
            found.append(_finding("symlink", FATAL, rel))
            continue
        if not path.is_file():
            continue
        files += 1
        data = path.read_bytes()
        total += len(data)
        if (path.suffix.lower() in SCRIPTS or path.name.lower() in SCRIPT_NAMES or path.stat().st_mode & 0o111
                or data[:2] == b"#!"):
            found.append(_finding("executable", BLOCK, rel))
        if b"\0" in data[:8192]:
            if not _image(path, data):
                found.append(_finding("binary", BLOCK, rel))
            continue
        found += scan_text(rel, data.decode("utf-8", "replace"))
    if files > max_files or total > max_bytes:
        found.append(_finding("too-large", BLOCK, ".", None, f"{files} files, {total} bytes"))
    return found


def detect_license(text: str) -> str | None:
    return next((spdx for spdx, pattern in LICENSES if pattern.search(text or "")), None)


def _license_file(base: Path) -> str | None:
    for path in sorted(base.glob("LICEN[CS]E*")):
        if path.is_file() and not path.is_symlink():
            found = detect_license(path.read_text(errors="replace")[:20000])
            if found:
                return found
    return None


def license_of(declared: str | None, folder: Path, root: Path) -> str | None:
    """A LICENSE file beside the skill, else the SPDX id it declares, else (when it declares nothing) the
    source's root LICENSE. A declared license nobody can read ("Proprietary") never inherits the root's."""
    declared = (declared or "").strip()
    found = _license_file(folder)
    if found:
        return found
    if declared:
        return SPDX.get(declared.lower())
    return _license_file(root)
