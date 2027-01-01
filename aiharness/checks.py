"""Deterministic exit checks. Each takes a context dict and returns (ok, message)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

AC_DEF = re.compile(r"^\s*(?:[-*]\s*)?\**(AC-\d+)\**\s*[:：\-—]", re.M)
AC_REF = re.compile(r"\bAC-\d+\b")
FAIL_MARK = re.compile(r"FAIL|FAILED|failed|AssertionError|Error:|BUILD FAILED|\bE\s+assert", re.M)
TEST_DIRS = ("src/test", "tests", "test", "spec", "__tests__", "src/it")


def sections(text: str) -> dict[str, str]:
    """Map lowercase heading → body, for any heading level."""
    out: dict[str, str] = {}
    current = None
    for line in text.splitlines():
        match = re.match(r"^#{1,6}\s+(.*?)\s*$", line)
        if match:
            current = match.group(1).strip().lower()
            out.setdefault(current, "")
        elif current is not None:
            out[current] += line + "\n"
    return out


def missing_sections(text: str, required: list[str]) -> list[str]:
    have = sections(text)
    return [r for r in required if r.lower() not in have]


def ac_definitions(text: str) -> list[str]:
    """AC ids defined in the 'Acceptance Criteria' section (whole text if there is none)."""
    return AC_DEF.findall(sections(text).get("acceptance criteria", text))


def _ac_ids_unique(ctx: dict) -> tuple[bool, str]:
    ids = ac_definitions(ctx["text"])
    if not ids:
        return False, "no acceptance criteria found (expected lines like '- AC-1: ...')"
    dup = sorted({i for i in ids if ids.count(i) > 1})
    return (not dup, f"duplicate AC ids: {', '.join(dup)}" if dup else f"{len(ids)} AC ids")


def _every_ac_has_example(ctx: dict) -> tuple[bool, str]:
    examples = sections(ctx["text"]).get("examples", "")
    missing = [i for i in dict.fromkeys(ac_definitions(ctx["text"])) if i not in examples]
    return (not missing, f"ACs without example: {', '.join(missing)}" if missing else "every AC has an example")


def _red_before_green(ctx: dict) -> tuple[bool, str]:
    evidence = Path(ctx["feature_dir"]) / "evidence"
    red, green = evidence / "red.log", evidence / "green.log"
    if not red.is_file() or not green.is_file():
        return False, f"save test output to {red} (failing) and {green} (passing)"
    if not FAIL_MARK.search(red.read_text(errors="replace")):
        return False, "red.log shows no failing test"
    if red.stat().st_mtime > green.stat().st_mtime:
        return False, "red.log is newer than green.log"
    return True, "RED captured before GREEN"


def _tests_added_for_each_ac(ctx: dict) -> tuple[bool, str]:
    """Each AC id tags a test the feature added or changed (on or just above the test, in a file with
    assertions): a comment somewhere in a test folder no longer counts."""
    from . import testaudit
    fdir = Path(ctx["feature_dir"])
    sources = [p for p in (fdir / "story.md", fdir / "feature.md") if p.is_file()]
    source = "\n".join(p.read_text() for p in sources) or ctx.get("story_text", "")
    ids = list(dict.fromkeys(ac_definitions(source)))
    if not ids:
        return True, "no AC ids to trace"
    found = testaudit.ac_tagged(Path(ctx["repo"]), fdir.name)
    missing = [i for i in ids if i not in found]
    return (not missing, f"no test the feature added or changed is tagged {', '.join(missing)} (put the AC id on "
            "or just above the test)" if missing else "every AC tags a test the feature added or changed")


def _red_green_proven(ctx: dict) -> tuple[bool, str]:
    from . import redgreen
    return redgreen.verdict(Path(ctx["repo"]), Path(ctx["feature_dir"]).name)


def _properties_tested(ctx: dict) -> tuple[bool, str]:
    from . import properties
    return properties.check(Path(ctx["repo"]), Path(ctx["feature_dir"]).name)


def _spec(gate: str, with_text: bool = False) -> Callable[[dict], tuple[bool, str]]:
    def run(ctx: dict) -> tuple[bool, str]:
        from . import spectests
        args = (Path(ctx["repo"]), Path(ctx["feature_dir"]).name) + ((ctx.get("text") or "",) if with_text else ())
        return getattr(spectests, gate)(*args)
    return run


def _mutation_score_met(ctx: dict) -> tuple[bool, str]:
    from . import mutation
    return mutation.verdict(Path(ctx["repo"]), Path(ctx["feature_dir"]).name)


def _tests_honest(ctx: dict) -> tuple[bool, str]:
    from . import testaudit
    fid = Path(ctx["feature_dir"]).name
    found = testaudit.open_findings(Path(ctx["repo"]), fid)
    listed = "; ".join(f"{f['id']} ({f['why']})" for f in found[:5]) + (f" and {len(found) - 5} more" if len(found) > 5 else "")
    return (not found, f"test audit findings to fix or accept (ahk tests audit {fid} --accept <id> --reason …): {listed}"
            if found else "the test audit finds nothing open")


def _all_active_reviewers_approve(ctx: dict) -> tuple[bool, str]:
    return reviewers_approve(Path(ctx["repo"]), Path(ctx["feature_dir"]).name)


def reviewers_approve(repo: Path, fid: str, record: bool = True) -> tuple[bool, str]:
    """Every required reviewer (design §6 triggers) approves, and so does any other verdict present.
    `record=False` asks the same without writing: the verdicts are judged as they are, no round is recorded."""
    from . import claims, review  # review imports feature, which imports this module
    st = review.status(repo, fid, record)
    missing = [f"{r['role']} ({r['why']})" for r in st["required"] if r["verdict"] == "missing"]
    pending = [r["role"] for r in st["required"] + st["extra"] if r["verdict"] not in ("approve", "missing")]
    unverified = [f"{role} ({problems[0]})" for role, problems in claims.verdicts(repo, fid, record).items()]
    problems = ([f"missing verdicts: {', '.join(missing)} — run them (ahk review status)"] if missing else []) + \
               ([f"not approved: {', '.join(pending)}"] if pending else []) + \
               ([f"unverified verdicts, run the review again: {'; '.join(unverified)}"] if unverified else [])
    return (not problems, "; ".join(problems) or f"{len(st['required'])} required reviewers approve")


def _verification_passed(ctx: dict) -> tuple[bool, str]:
    import json
    from .verify import runs
    found = runs(Path(ctx["feature_dir"]) / "verify")
    if not found:
        return False, "no verification run; use: ahk verify <id>"
    from . import evidence
    result = json.loads(found[-1].read_text())
    if not evidence.bound(result, Path(ctx["repo"]), Path(ctx["feature_dir"]).name):
        return False, ("latest verification is not signed by this harness for this feature (edited, copied or "
                       "written by hand); run: ahk verify <id>")
    if result.get("partial"):
        return False, "latest verification ran only some suites; run the full gate: ahk verify <id>"
    from .verify import outdated
    why = outdated(result, Path(ctx["repo"]))
    if why:
        return False, {
            "unfingerprinted": "latest verification was recorded before verify inputs were fingerprinted; "
                               "run: ahk verify <id>",
            "config": "verify configuration changed since the latest verification; run it again",
            "code": "code changed since the latest verification; run it again"}[why]
    return result.get("outcome") == "pass", f"latest verification: {result.get('outcome')}"


def _citations_resolve(ctx: dict) -> tuple[bool, str]:
    from . import claims
    problems = claims.artifact_problems(Path(ctx["repo"]), Path(ctx["feature_dir"]), ctx.get("text", ""))
    more = f" (and {len(problems) - 6} more)" if len(problems) > 6 else ""
    return (not problems, "; ".join(problems[:6]) + more if problems else "every cited path resolves")


def _harvest_done(ctx: dict) -> tuple[bool, str]:
    delta = Path(ctx["feature_dir"]) / "knowledge-delta.md"
    if not delta.is_file():
        return False, "run: ahk knowledge harvest <id>"
    open_items = re.findall(r"^- \[ \] .*$", delta.read_text(), re.M)
    return (not open_items, f"{len(open_items)} harvest items still open" if open_items else "harvest complete")


def _fail_closed(check: Callable[[dict], tuple[bool, str]]) -> Callable[[dict], tuple[bool, str]]:
    """A proof that cannot be computed (the feature's base is unknown) fails with the reason, not a traceback."""
    def run(ctx: dict) -> tuple[bool, str]:
        from .feature import FeatureError
        try:
            return check(ctx)
        except FeatureError as exc:
            return False, str(exc)
    return run


REGISTRY: dict[str, Callable[[dict], tuple[bool, str]]] = {
    "ac_ids_unique": _ac_ids_unique,
    "every_ac_has_example": _every_ac_has_example,
    "red_before_green": _red_before_green,      # superseded by red_green_proven (agent-written logs prove nothing)
    "red_green_proven": _fail_closed(_red_green_proven),
    "tests_honest": _fail_closed(_tests_honest),
    "mutation_score_met": _fail_closed(_mutation_score_met),
    "properties_tested": _fail_closed(_properties_tested),
    "tests_added_for_each_ac": _fail_closed(_tests_added_for_each_ac),
    "edges_declared": _spec("edges_declared", with_text=True),
    "contract_tests_declared": _spec("contract_tests_declared", with_text=True),
    "edges_tested": _fail_closed(_spec("edges_tested")),
    "contracts_tested": _fail_closed(_spec("contracts_tested")),
    "acceptance_examples_tested": _fail_closed(_spec("acceptance_examples_tested")),
    "all_active_reviewers_approve": _all_active_reviewers_approve,
    "verification_passed": _verification_passed,
    "citations_resolve": _citations_resolve,
    "harvest_done": _harvest_done,
}


def run(name: str, ctx: dict) -> tuple[bool, str]:
    if name not in REGISTRY:
        raise KeyError(f"unknown check {name!r}; known: {', '.join(REGISTRY)}")
    return REGISTRY[name](ctx)
