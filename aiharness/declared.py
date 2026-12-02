"""Ids a feature's spec declares (design: docs/superpowers/specs/2026-12-02-spec-first-tests-design.md).

Acceptance criteria `AC-n` come from the Acceptance Criteria sections, with their examples under Examples; edge
cases `EDGE-n`, contract checks `CT-n` and properties `PROP-n` / `INV-n` from anywhere in the design. Each is a
list item (`- EDGE-1: [] → 0`, its statement possibly continued on the next lines) or a markdown table row
whose first cell is the id (`| EDGE-1 | [] | 0 |`), so boundary tables stay tables. The first statement of an
id wins. Only the artifacts of the stages before implementation are read — what `ahk record` pins — so a
declaration cannot vanish without making its stage stale.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import config, feature
from . import stages as stages_mod

KINDS = {"acceptance": ("AC",), "edges": ("EDGE",), "contract": ("CT",), "properties": ("PROP", "INV")}
ANY = re.compile(r"\b(?:AC|EDGE|CT|PROP|INV)-\d+\b")
CONTINUES = re.compile(r"(?i)(?:given|when|then|and|but)\b")


def _head(prefixes: tuple[str, ...]) -> re.Pattern:
    ids = "|".join(prefixes)
    return re.compile(rf"^[ \t]*(?:[-*][ \t]*)?\**((?:{ids})-\d+)\**[ \t]*(?:\([^)\n]*\))?[ \t]*[:：\-—][ \t]*(.*?)[ \t]*$"
                      rf"|^[ \t]*\|[ \t]*\**((?:{ids})-\d+)\**[ \t]*\|(.+?)\|?[ \t]*$")


ANY_HEAD = _head(("AC", "EDGE", "CT", "PROP", "INV"))


def ids_of(kind: str) -> re.Pattern:
    return re.compile(rf"\b(?:{'|'.join(KINDS[kind])})-\d+\b")


def _found(regex: re.Pattern, text: str) -> list[tuple[str, str]]:
    lines, found = text.split("\n"), []
    for n, line in enumerate(lines):
        m = regex.match(line)
        if not m:
            continue
        if m.group(3):
            found.append((m.group(3), " | ".join(c.strip() for c in m.group(4).split("|") if c.strip())))
            continue
        statement, more = m.group(2).strip(), []
        for following in lines[n + 1:]:  # a statement on the next lines, or Given / When / Then steps
            stripped = following.strip()
            if not stripped or stripped.startswith(("#", "|")) or ANY_HEAD.match(following):
                break
            if statement and not (following[:1].isspace() or CONTINUES.match(stripped)):
                break
            more.append(stripped.lstrip("-* ").strip())
        statement = " ".join([statement, *more]).strip()
        if statement:
            found.append((m.group(1), statement))
    return found


def _design(repo: Path, fid: str) -> list[tuple[str, str]]:
    """(stage id, text) of each stage before implementation: its artifact, or its section of a small
    feature's feature.md."""
    state = feature.load(repo, fid)
    texts = []
    for stage in stages_mod.load(config.load(repo)):
        if stage.get("task_type") == "implement":
            break
        path = feature.artifact_path(repo, state, stage)
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")  # the spec's arrows, whatever the locale
        if state["size"] == "small":
            text = feature.small_section(text, stage["id"]) or ""
        texts.append((stage["id"], text))
    return texts


HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$")
FENCE = re.compile(r"^[ \t]*(```|~~~)")


def section(text: str, name: str) -> str | None:
    """Everything under the headings called `name` (any level), their sub-headings included, each up to the
    next heading of the same or a higher level; None when there is no such heading."""
    out, level, fence = None, 0, None
    for line in text.split("\n"):
        opened = FENCE.match(line)
        if opened and (fence is None or opened.group(1) == fence):
            fence = None if fence else opened.group(1)
        m = None if fence or opened else HEADING.match(line)  # a `# comment` in a code block is no heading
        if level and m and len(m.group(1)) <= level:
            level = 0
        if not level and m and m.group(2).strip().lower() == name:
            out, level = (out or []), len(m.group(1))
            continue
        if level:
            out.append(line)
    return None if out is None else "\n".join(out)


def _sections(repo: Path, fid: str, name: str) -> list[str]:
    design = _design(repo, fid)
    found = [part for _, text in design if (part := section(text, name))]
    if found or name != "acceptance criteria":
        return found
    return [text for sid, text in design if sid == "story"]  # a story without the heading


def definitions(repo: Path, fid: str, kind: str) -> dict[str, str]:
    """id → statement for one kind: acceptance, edges, contract or properties."""
    regex = _head(KINDS[kind])
    texts = _sections(repo, fid, "acceptance criteria") if kind == "acceptance" else \
        [text for _, text in _design(repo, fid)]
    found: dict[str, str] = {}
    for text in texts:
        for ident, statement in _found(regex, text):
            found.setdefault(ident, statement)
    return found


def examples(repo: Path, fid: str) -> dict[str, str]:
    """AC id → its examples under Examples (several joined with '; ')."""
    found: dict[str, str] = {}
    for text in _sections(repo, fid, "examples"):
        for ident, example in _found(_head(("AC",)), text):
            found[ident] = f"{found[ident]}; {example}" if ident in found else example
    return found
