"""`ahk` command line. Every command works without an LLM; agents call the same commands."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from . import (changes, claims, config, context, doctor, egress, evals, experience, feature, feedback, hooks,
               init, inplace, install, mutation, properties, redgreen, testaudit,
               components, guardrails, intake, mcp_server, notify, plan, replay, review, skills, stack,
               update, verify)
from . import judge as judge_mod
from .judge import calibrate, ledger
from .knowledge.redact import sensitive_fields
from .knowledge import cross, harvest, publish, scopes, search as ksearch, wiki
from .util import RefusedRepository, harness_home, in_eval, load_toml, repo_root, safe_id

# Commands that change state shared beyond the repository; refused inside an eval replay (AHK_EVAL), where
# the agent's runs are synthetic. None = every action of that command.
EVAL_BLOCKED = {"memory": ("promote", "mark", "decay", "propose"), "knowledge": ("add", "sync", "publish", "harvest",
                "link", "index"), "feedback": ("decide",), "ledger": ("label", "index"), "org": None, "install": None,
                "update": None, "notify": None, "skills": ("add", "adopt", "update", "retire")}

KNOWN_ERRORS = (feature.FeatureError, intake.IntakeError, config.ConfigError, experience.ExperienceError,
                guardrails.GuardrailError, update.UpdateError, replay.EvalError, skills.SkillError,
                inplace.SwapError,
                init.InitError, install.InstallError, publish.PublishError, KeyError, ValueError, FileNotFoundError,
                subprocess.CalledProcessError, tomllib.TOMLDecodeError, stack.StackError)


def _update(a) -> int:
    """`ahk update [--plugin]`: the checkout and the plugin are reported separately; 1 when the plugin step failed."""
    result = {"updated": False, "plugin": update.refresh_plugin()} if a.plugin else update.apply()
    if result["updated"]:
        print(f"checkout: updated {result['from']} → {result['to']}")
        print("\n".join(f"  {line}" for line in result["log"]))
    elif not a.plugin:
        print(f"checkout: up to date ({result['head']} = {result['upstream']})")
    plugin = result["plugin"]
    if plugin:  # the step ran now
        print(f"plugin: {plugin['status']}" + (f" ({plugin['detail']})" if plugin["detail"] else ""))
        if plugin["status"] == "failed":
            print("run ahk update again to retry the plugin step")
        elif plugin["status"] == "refreshed":
            print("restart Claude Code to load the updated plugin")
    if result["updated"]:
        print("In each initialized repository run `ahk render` so generated agents pick up new templates.")
    return 1 if plugin and plugin["status"] == "failed" else 0


def _repo() -> Path:
    return repo_root(Path.cwd())


def _fid(repo: Path, given: str | None) -> str:
    fid = given or feature.active(repo)
    if not fid:
        raise feature.FeatureError("no feature given and none active; run: ahk feature-init <id>")
    return fid


def _orientation_report(repo: Path) -> dict:
    """`ahk status` with no feature to show, as data: where this repository stands and the next command."""
    harness = repo / ".harness"
    features = []
    if not (harness / "harness.toml").is_file():
        state, command = ("proposal", "ahk init --accept") if (harness / "_proposal").is_dir() else \
            ("not_initialized", "ahk init")
    else:
        for fid in sorted(p.parent.name for p in (harness / "features").glob("*/state.json")):
            try:
                features.append({"id": fid, "stage": feature.load(repo, fid)["stage"]})
            except (feature.FeatureError, ValueError, OSError):
                features.append({"id": fid, "stage": None})
        state, command = "no_feature", "ahk status <ID> --json" if features else 'ahk feature-init <ID> --title "…"'
    return {"schema_version": feature.STATUS_SCHEMA, "state": state, "feature": None, "stage": None, "stages": [],
            "blockers": [], "questions": [], "features": features,
            "next": {"stage": None, "title": None, "verb": None, "artifact": None, "roles": [], "command": command}}


def _orientation(repo: Path) -> str:
    """The same in words."""
    report = _orientation_report(repo)
    if report["state"] == "proposal":
        return ("the harness is not set up here yet: a proposal waits in .harness/_proposal — review it, then "
                "ahk init --accept")
    if report["state"] == "not_initialized":
        return "the harness is not set up here: ahk init"
    if not report["features"]:
        return 'no feature yet: ahk feature-init <ID> --title "…"'
    rows = [f"  {f['id']}: {f['stage'] or 'unreadable'}" for f in report["features"]]
    return "no active feature. Features here:\n" + "\n".join(rows) + "\npick one: ahk use <ID>"


def _print(obj) -> None:
    print(obj if isinstance(obj, str) else json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def cmd_init(a, repo):
    if a.accept_stack:
        result = stack.accept(repo)
        for w in result["warnings"]:
            print(f"warning: {w}")
        print(f"created   {result['adr'].relative_to(repo)}")
        print("Proposal written:\n  " + "\n  ".join(str(p.relative_to(repo)) for p in result["proposal"]))
        for profile, cmd in result["bootstrap"]:
            print(f"Bootstrap {profile} (the agent asks before running it): {cmd}")
        print("Next: bootstrap the code, review .harness/_proposal, then: ahk init --accept. If the generated layout "
              "differs, adjust [layers.*].paths in .harness/harness.toml, then: ahk render")
        return 0
    current = load_toml(repo / ".harness" / "harness.toml")
    if a.mode and current and a.mode != current.get("mode", "company"):
        raise init.InitError(f"this project is already mode {current.get('mode', 'company')!r}; "
                             "change `mode` in .harness/harness.toml to switch")
    if a.accept:
        _print([str(p) for p in init.accept(repo, force=a.force)])
    elif current and a.spec:
        for path in init.planning(repo, current.get("mode", "company"), a.spec):
            print(f"created   {path.relative_to(repo)}")
    elif not current:
        if not a.profile and init.detect_profiles(repo) == ["generic"]:
            if not a.mode:
                print("No stack detected. A new project? Start with: ahk init --mode indie   (idea → goal → stack)\n"
                      "  or: ahk init --mode company --spec <link|file>   (business spec → stack)")
            else:
                for path in init.greenfield(repo, a.mode, spec=a.spec, org=a.org):
                    print(f"created   {path.relative_to(repo)}")
                if a.mode == "indie":
                    print("Next: fill .harness/idea.md and .harness/goal.toml (the harness-init skill brainstorms them "
                          "with you), then: ahk plan check")
                else:
                    print("Next: the harness-init skill reads .harness/spec/biz-spec.md, asks what it leaves open and "
                          "writes .harness/stack.toml (ahk stack catalog, ahk stack check), then: ahk init --accept-stack")
                return 0
        paths = init.propose(repo, a.profile, mode=a.mode)
        print("Proposal written:\n  " + "\n  ".join(str(p.relative_to(repo)) for p in paths))
        for path in init.planning(repo, a.mode or "company", a.spec):  # indie plan / spec for existing code too
            print(f"created   {path.relative_to(repo)}")
        if not a.yes:
            print("Review it (or let an agent refine it with the harness-init skill), then: ahk init --accept")
            return 0
        init.accept(repo)
    for path, action in init.render(repo, dry_run=a.dry_run):
        print(f"{action:<9} {path.relative_to(repo)}")
    if shutil.which("graphify") and not (repo / "graphify-out").exists():
        print("Tip: build the code graph once with the /graphify skill (graphify is installed).")
    print(doctor.format_report(doctor.run(repo)))
    return 0


def cmd_render(a, repo):
    for path, action in init.render(repo, dry_run=a.dry_run):
        print(f"{action:<9} {path.relative_to(repo)}")
    return 0


def cmd_feature_init(a, repo):
    state = feature.init_feature(repo, a.id, title=a.title, size=a.size)
    if a.sources:
        intake.add_sources(repo, a.id, a.sources)
    print(f"feature {state['id']} created ({state['size']}) at {feature.feature_dir(repo, a.id).relative_to(repo)}")
    print("Next: " + feature.next_action(repo, a.id))
    return 0


def cmd_intake(a, repo):
    fid = _fid(repo, a.id)
    if a.refresh:
        print("stale: " + (", ".join(intake.refresh(repo, fid)) or "none"))
        for url in intake.mcp_sources(repo, fid):
            print(f"re-fetch via MCP, then: ahk intake {fid} --paste <stage> --source {url} --revision <rev>")
    if a.paste:
        _print(intake.add_paste(repo, fid, a.paste, sys.stdin.read(), source=a.source, revision=a.revision))
    if a.sources:
        _print(intake.add_sources(repo, fid, a.sources))
    return 0


def cmd_record(a, repo):
    fid = _fid(repo, a.id)
    if not a.stage:
        a.stage = feature.load(repo, fid)["stage"]
        if a.stage == "done":
            print(f"{fid} is done: every stage is recorded")
            return 0
        print(f"recording {a.stage}, the current stage of {fid}")
    try:
        state = feature.record(repo, fid, a.stage, artifacts=a.artifact, pins=a.pin, confirm=a.confirm)
    except feature.NeedsConfirmation as exc:
        print(str(exc))
        return 3
    if state["stages"][a.stage].get("user_confirmed") == "carried":
        print(f"note: the judge did not approve {a.stage}; your earlier confirmation was reused because the judged "
              "text is nearly unchanged (judge.carry_min_similarity). Re-check with --confirm if that is wrong.")
    print(f"recorded {a.stage}. Next: {feature.next_action(repo, fid)}")
    written = [s for s in state.get("skeletons") or [] if s.get("path")]
    if written:
        print("spec-first tests written (each fails until someone writes it):")
    for item in state.get("skeletons") or []:
        if item.get("error"):
            print(f"warning: no test skeletons written: {item['error']}")
        elif item.get("path"):
            print(f"  {item['path']}: {', '.join(item['ids'])}")
            for note in item.get("notes") or []:
                print(f"    note: {note}")
    return 0


def cmd_check(a, repo):
    problems = feature.check_before(repo, _fid(repo, a.id), a.before)
    print("clean" if not problems else "\n".join(f"✖ {p}" for p in problems))
    return 0 if not problems else 1


def cmd_question(a, repo):
    fid = _fid(repo, a.id)
    if a.action == "add":
        if a.text.lstrip().startswith("[review:"):
            raise ValueError("a question that starts with [review: is one ahk asks the user about a review; word it differently")
        print(feature.add_question(repo, fid, a.text, owner=a.owner, affects=[s for s in a.affects.split(",") if s]))
    else:
        feature.answer(repo, fid, a.qid, a.text, assumed=a.action == "assume")
    return 0


def cmd_context(a, repo):
    if a.action == "prepare":
        print(context.prepare(repo, a.text, stage=a.stage, task_type_=a.task_type, budget=a.budget, live=a.live)["text"])
    elif a.action == "expand":
        print(context.expand(repo, a.text, a.pack))
    elif a.action == "l0":
        print(context.l0(repo))
    return 0


def cmd_knowledge(a, repo):
    cfg = config.load(repo)
    if a.action == "search":
        kept, withheld, info = ksearch.search_guarded(repo, cfg, a.arg, a.scope or list(scopes.SCOPES[:4]))
        hits = ksearch.verify(cfg, a.arg, kept)
        print(f"engine: {info['engine']}" + (f" (fallback: {info['fallback']})" if info["fallback"] else ""))
        for w in withheld:
            print(f"- {w['id']} [withheld: {w['withheld']}] — ask the user for this source")
        for h in hits:
            flags = " ".join(f for f, on in (("unverified", h["verdict"] == "unverified"),
                                             ("stale-source", h["stale_source"]), ("proposed", h["unverified_source"])) if on)
            print(f"- {h['id']} [{h['scope']}] {h['ref']} {flags}\n  {' '.join(h['text'].split())[:240]}")
    elif a.action == "add":  # a page the agent fetched through MCP, text on stdin
        if sys.stdin.isatty():
            raise ValueError("pipe the page text in: ahk knowledge add --source … --revision … < page.md")
        path = wiki.add(repo, cfg, sys.stdin.read(), a.source or "", a.revision or "", a.title, a.classification)
        print(f"written {path}" if path else "unchanged: the stored revision is the same or newer")
    elif a.action == "sync":
        print(wiki.sync(repo, cfg))
    elif a.action == "index":
        print(ksearch.index(repo, cfg))
    elif a.action == "cross":
        print(cross.gather(repo, cfg))
    elif a.action == "link":
        _print([str(p) for p in scopes.link_project(repo, cfg)])
    elif a.action == "harvest":
        print(harvest.harvest(repo, _fid(repo, a.arg)).read_text())
    elif a.action == "publish":
        _print(publish.publish_from_dir(repo, _fid(repo, a.arg)))
    return 0


def cmd_memory(a, repo):
    if a.action == "capture":
        rec = {"type": a.type, "trigger": a.trigger, "root_cause": a.root_cause, "resolution": a.resolution,
               "evidence": a.evidence or [], "symbols": a.symbol or [], "reuse_scope": a.scope}
        print(experience.capture(repo, _fid(repo, a.id), rec))
    elif a.action == "promote":  # several --name at once: the batch approval at harvest
        failed = 0
        for name in a.name:
            try:
                print(experience.promote(repo, _fid(repo, a.id), name, approve=a.approve))
            except (experience.ExperienceError, ValueError) as exc:  # report each, keep going
                failed += 1
                print(f"error: {name}: {exc}")
        return 1 if failed else 0
    elif a.action == "recall":
        hits = experience.recall(repo, a.query)
        for h in egress.guard(repo, config.load(repo), [{**h, "source": "experience"} for h in hits]):
            if h.get("withheld"):
                print(f"- {h['id']} [withheld: {h['withheld']}] — ask the user for this source")
            else:
                print(f"- {h['id']} ({h['meta'].get('confidence')}, score {h['score']}): {h['summary']}")
    elif a.action == "mark":
        _print(experience.mark(a.name[-1], a.outcome))
    elif a.action == "decay":
        _print(experience.decay(repo))
    elif a.action == "propose":
        _print([str(p) for p in experience.propose_proven(repo)])
    return 0


def cmd_feedback(a, repo):
    if a.action == "review":
        feedback.build_proposals(config.load(repo))
        print(feedback.digest(scope=a.scope))
    elif a.action == "decide":
        out = feedback.decide(repo, a.pid, a.decision)
        print(f"{a.decision}ed" + (f"; draft: {out}" if out else ""))
    elif a.action == "scan-rework":
        _print(feedback.scan_rework(repo))
    return 0


CHANGED_SHOWN = 5  # files named when the code changed during a verification run


def cmd_verify(a, repo):
    fid = a.id or feature.active(repo)
    try:
        res = verify.run(repo, fid, only=a.suite,
                         on_start=lambda s: print(f"▶ {s['name']}: {s['command']}  (log: {s['log']})", flush=True))
    except verify.UnknownSuite as exc:  # nothing ran: no conclusion about the code, like a blocked run
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for s in res["suites"]:
        print(f"{s['outcome']:<8} {s['name']:<24} {s['seconds']}s  {res['dir']}/{s['log']}")
    print(f"outcome: {res['outcome']}" + ("  (interrupted: the suite tree was stopped)" if res.get("interrupted") else ""))
    if res.get("inputs_changed"):  # the result is about code that changed under the suites
        shown = res["changed"][:CHANGED_SHOWN]
        more = f" and {len(res['changed']) - len(shown)} more" if len(res["changed"]) > len(shown) else ""
        print(f"changed during the run: {', '.join(shown)}{more}; run it again, or ignore generated files "
              "in .gitignore")
    return 130 if res.get("interrupted") else {"pass": 0, "fail": 1, "blocked": 2}[res["outcome"]]


def cmd_install(a, repo):
    steps = install.install(a.component, dry_run=a.dry_run)
    print(("would run:\n  " if a.dry_run else "ran:\n  ") + "\n  ".join(steps))
    return 0


def cmd_jev(a, repo):
    print({"up": lambda: install.jev_up(a.size), "down": install.jev_down, "status": install.jev_status}[a.action]())
    return 0


def cmd_org(a, repo):
    name = safe_id(a.name, "org name")
    target = Path(a.source).expanduser()
    if not target.exists():
        target = harness_home() / "orgs" / name
        if not target.exists():
            subprocess.run(["git", "clone", "--", a.source, str(target)], check=True)
    if not (target / "org.toml").is_file():
        raise config.ConfigError(f"{target} has no org.toml")
    cfg_path = config.user_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    text = cfg_path.read_text() if cfg_path.is_file() else ""
    if name in tomllib.loads(text).get("orgs", {}):
        print(f"org pack {name} already registered")
        return 0
    line = f"{name} = {json.dumps(str(target.resolve()))}\n"
    if re.search(r"^\[orgs\]\s*$", text, re.M):
        text = re.sub(r"^\[orgs\]\s*$\n?", lambda m: "[orgs]\n" + line, text, count=1, flags=re.M)
    else:
        text = text.rstrip() + "\n\n[orgs]\n" + line
    tomllib.loads(text)  # never write an unreadable config
    cfg_path.write_text(text)
    print(f"registered org pack {a.name} → {target}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ahk", description="Spec-driven, test-driven AI harness for any repo.")
    p.add_argument("--version", action="version", version=f"ahk {update.version()}")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("monitor"); s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-open", action="store_true"); s.add_argument("--html", metavar="FILE")
    s.add_argument("--support", action="store_true",
                   help="print tool timings, token totals and feature stages of this repository: no content")
    sub.add_parser("board", help="this repository in one terminal screen: what waits for you, and your decisions")
    s = sub.add_parser("update"); only = s.add_mutually_exclusive_group()
    only.add_argument("--check", action="store_true")
    only.add_argument("--plugin", action="store_true", help="only refresh the Claude Code plugin (no fetch, no Git change)")
    s.add_argument("--refresh-cache", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("versions"); s.add_argument("action", choices=["check"]); s.add_argument("--write", action="store_true")
    s.add_argument("--min-age-days", type=int, default=components.MIN_AGE_DAYS)
    s = sub.add_parser("init"); s.add_argument("--profile"); s.add_argument("--yes", action="store_true")
    s.add_argument("--mode", choices=list(config.MODES)); s.add_argument("--spec")
    once = s.add_mutually_exclusive_group()
    once.add_argument("--accept", action="store_true"); once.add_argument("--accept-stack", action="store_true")
    s.add_argument("--force", action="store_true"); s.add_argument("--org")
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("render"); s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("doctor"); s.add_argument("--json", action="store_true")
    s.add_argument("--offline", action="store_true", help="do not probe the kev server")
    s = sub.add_parser("feature-init"); s.add_argument("id"); s.add_argument("--title")
    s.add_argument("--size", choices=["small", "standard"]); s.add_argument("--from", dest="sources", action="append")
    s = sub.add_parser("use"); s.add_argument("id")
    for name in ("status", "resume"):
        s = sub.add_parser(name); s.add_argument("id", nargs="?"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("artifact"); s.add_argument("id"); s.add_argument("stage")
    s = sub.add_parser("plan"); s.add_argument("action", choices=["check", "status"])
    s = sub.add_parser("stack"); s.add_argument("action", choices=["catalog", "check"]); s.add_argument("--json", action="store_true")
    s = sub.add_parser("intake"); s.add_argument("id", nargs="?"); s.add_argument("--from", dest="sources", action="append")
    s.add_argument("--paste", metavar="STAGE"); s.add_argument("--source"); s.add_argument("--revision"); s.add_argument("--refresh", action="store_true")
    s = sub.add_parser("record"); s.add_argument("id", nargs="?")
    s.add_argument("--stage", help="default: the feature's current stage")
    s.add_argument("--artifact", action="append"); s.add_argument("--pin", action="append", default=[])
    s.add_argument("--confirm", action="store_true")
    s = sub.add_parser("check"); s.add_argument("id", nargs="?"); s.add_argument("--before", required=True)
    s = sub.add_parser("question"); s.add_argument("action", choices=["add", "resolve", "assume"])
    s.add_argument("id", nargs="?"); s.add_argument("--qid"); s.add_argument("--text", required=True)
    s.add_argument("--owner", default="product"); s.add_argument("--affects", default="")
    s = sub.add_parser("context"); s.add_argument("action", choices=["prepare", "expand", "l0"])
    s.add_argument("text", nargs="?", default=""); s.add_argument("--stage"); s.add_argument("--task-type")
    s.add_argument("--budget", type=int); s.add_argument("--live", action="store_true")
    s.add_argument("--pack", help="expand: the pack the item came from (its header names it)")
    s = sub.add_parser("knowledge")
    s.add_argument("action", choices=["search", "link", "harvest", "publish", "add", "sync", "cross", "index"])
    s.add_argument("arg", nargs="?"); s.add_argument("--scope", action="append")
    s.add_argument("--source"); s.add_argument("--revision"); s.add_argument("--title"); s.add_argument("--classification")
    s = sub.add_parser("memory"); s.add_argument("action", choices=["capture", "promote", "recall", "mark", "decay", "propose"])
    s.add_argument("--id"); s.add_argument("--name", action="append"); s.add_argument("--query", default="")
    s.add_argument("--outcome", choices=["used_ok", "wrong"]); s.add_argument("--approve", action="store_true")
    s.add_argument("--type", default="episodic", choices=["episodic", "failure"]); s.add_argument("--trigger", default="")
    s.add_argument("--root-cause", default=""); s.add_argument("--resolution", default="")
    s.add_argument("--evidence", action="append"); s.add_argument("--symbol", action="append")
    s.add_argument("--scope", default="project", choices=["feature", "project", "stack", "org"])
    s = sub.add_parser("feedback"); s.add_argument("action", choices=["review", "decide", "scan-rework"])
    s.add_argument("pid", nargs="?"); s.add_argument("decision", nargs="?", choices=["accept", "reject"])
    s.add_argument("--scope", choices=["project", "stack", "org"])
    s = sub.add_parser("verify"); s.add_argument("id", nargs="?"); s.add_argument("--suite", action="append")
    s = sub.add_parser("install"); s.add_argument("component", choices=["rag", "kev", "graph"])
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("jev"); s.add_argument("action", choices=["up", "down", "status"]); s.add_argument("--size")
    s = sub.add_parser("org"); s.add_argument("action", choices=["add"]); s.add_argument("source"); s.add_argument("--name", required=True)
    s = sub.add_parser("notify"); s.add_argument("action", choices=["flush", "test"])
    s = sub.add_parser("eval")
    s.add_argument("action", choices=["report", "run", "baseline", "capture", "replay", "ab", "retrieval", "mine"])
    s.add_argument("feature", nargs="?", help="capture: the shipped feature to turn into a golden case")
    s.add_argument("--head", help="capture: the commit the feature ended at (default: its state, else HEAD)")
    s.add_argument("--case", action="append", help="replay/ab: only this case (repeatable)")
    s.add_argument("--trials", type=int, help="replay/ab: runs per case, per arm for ab (default [evals] trials)")
    s.add_argument("--keep", action="store_true", help="replay/ab: keep the worktrees for inspection")
    s.add_argument("--runs", type=int, default=1, help="retrieval: runs per case, for the time percentiles")
    s.add_argument("--seed", type=int, help="ab: decides which arm goes first in which trial (default: a new one)")
    s.add_argument("--expect", choices=list(replay.OUTCOMES),
                   help="capture: the outcome every trial of this case must have, else a replay exits 1 "
                        "(kept when captured again; to drop it, delete the line in the case's case.toml)")
    s.add_argument("--baseline", action="store_true", dest="save_baseline",
                   help="replay/retrieval: save this run as the baseline later runs compare with")
    s = sub.add_parser("claims"); s.add_argument("id", nargs="?")
    s = sub.add_parser("tests")
    s.add_argument("action", choices=["audit", "prove", "mutate", "properties", "check"])
    s.add_argument("id", nargs="?"); s.add_argument("--accept", action="append", default=[])
    s.add_argument("--reason", default="")
    s = sub.add_parser("skills")
    s.add_argument("action", choices=["search", "add", "adopt", "status", "verify", "update", "retire"])
    s.add_argument("arg", nargs="?", help="search: query · add: <source>/<skill> · adopt/update/retire: <skill>")
    s.add_argument("--source"); s.add_argument("--offline", action="store_true")
    s.add_argument("--layer", action="append", default=[]); s.add_argument("--accept", action="append", default=[])
    s.add_argument("--upstream", action="store_true"); s.add_argument("--reason", default="")
    s = sub.add_parser("judge"); s.add_argument("action", choices=["gate", "rank", "calibrate"])
    s.add_argument("args", nargs="*"); s.add_argument("--backend", choices=["kev", "llm"])
    s = sub.add_parser("guardrail"); s.add_argument("action", choices=["check", "new", "adopt", "retire", "report"])
    s.add_argument("id", nargs="?"); s.add_argument("--from", dest="source"); s.add_argument("--baseline", action="store_true")
    s.add_argument("--reason", default="")
    s = sub.add_parser("review"); s.add_argument("action", choices=["status", "decide"]); s.add_argument("id", nargs="?")
    s.add_argument("role", nargs="?"); s.add_argument("choice", nargs="?", choices=["accept", "rework"])
    s.add_argument("--reason", default="")
    s = sub.add_parser("ledger"); s.add_argument("action", choices=["label", "export", "index"])
    s.add_argument("entry", nargs="?"); s.add_argument("label", nargs="?", choices=["good", "bad", "unknown"])
    s.add_argument("--evidence", default=""); s.add_argument("--out")
    s = sub.add_parser("hook"); s.add_argument("event", choices=list(hooks.HANDLERS))
    sub.add_parser("mcp")
    for parser in (p, *sub.choices.values()):
        parser.allow_abbrev = False  # `--acc` must not mean `--accept`: gates match what is written
    return p


def _need(value, usage: str):
    if not value:
        raise skills.SkillError(f"usage: {usage}")
    return value


def cmd_tests(a, repo) -> int:
    fid = _fid(repo, a.id)
    if a.action == "audit":
        if a.accept:
            testaudit.accept(repo, fid, a.accept, a.reason)
        found = testaudit.open_findings(repo, fid)
        for f in found:
            where = f"{f['file']}:{f['line']}" if f.get("line") else f["file"]
            print(f"  {f['id']}  {where}: {f['why']}" + (f" — {f['text']}" if f.get("text") else ""))
        print("test audit: nothing open" if not found else
              f"{len(found)} finding(s): fix them, or accept each: ahk tests audit {fid} --accept <id> --reason …")
        return 1 if found else 0
    if a.action == "prove":
        result = redgreen.prove(repo, fid)
        ok, why = redgreen.verdict(repo, fid)
        label = "not proven" if not ok else "proven" if result["red"] == "fail" or not (result["red"] or result["linked"]) \
            else "accepted"
        print(f"green: {result['green']} · red without the change: {result['red'] or 'not run'} · "
              f"evidence: {result['evidence']}\n{label}: {why}")
        for note in result.get("notes") or []:
            print(f"warning: {note}")
        return 0 if ok else 1
    if a.action == "mutate":
        if a.accept:
            mutation.accept(repo, fid, a.accept, a.reason)
        else:
            result = mutation.run(repo, fid)
            if result.get("native"):
                print(f"native mutation score: {result['score']}")
            else:
                print(f"{len(result['results'])} of {result['candidates']} mutant(s) run, {result['killed']} killed")
                for s in result["survived"]:
                    print(f"  survived {s['id']}: {s['before']} → {s['after']}")
        ok, why = mutation.verdict(repo, fid)
        print(("met: " if ok else "not met: ") + why)
        return 0 if ok else 1
    if a.action == "properties":
        ok, why = properties.check(repo, fid)
        for ident, statement in properties.definitions(repo, fid).items():
            print(f"  {ident}: {statement}")
        print(("tested: " if ok else "not tested: ") + why)
        return 0 if ok else 1
    return _tests_check(repo, fid)


def _tests_check(repo, fid) -> int:
    """Every proof in order, cheapest first; mutation testing only once red/green is proven."""
    found = testaudit.open_findings(repo, fid)
    steps = [("audit", not found, f"{len(found)} open finding(s): ahk tests audit {fid}" if found else "nothing open")]
    redgreen.prove(repo, fid)
    steps.append(("red/green", *redgreen.verdict(repo, fid)))
    steps.append(("properties", *properties.check(repo, fid)))
    if steps[1][1]:
        mutation.run(repo, fid)
        steps.append(("mutation", *mutation.verdict(repo, fid)))
    else:
        steps.append(("mutation", False, "skipped until red/green is proven"))
    for name, ok, why in steps:
        print(f"{'✓' if ok else '✗'} {name}: {why}")
    return 0 if all(ok for _, ok, _ in steps) else 1


def cmd_skills(a, repo) -> int:
    if in_eval() and ((a.action == "search" and not a.offline) or (a.action == "verify" and a.upstream)):
        print("error: inside an eval replay `ahk skills` reads only what is cached: use --offline / no --upstream")
        return 1
    if a.action == "search":
        found = skills.search(repo, _need(a.arg, "ahk skills search <query> [--source S] [--offline]"), a.source,
                              a.offline)
        for r in found["results"]:
            mark = " (adopted)" if r["adopted"] else ""
            print(f"{r['source']}/{r['name']}{mark} — {r['description'][:110]} [{r['license']}]")
        for name, error in found["errors"].items():
            print(f"warning: source {name}: {error}")
        if not found["results"]:
            print("no matching skills")
    elif a.action == "add":
        p = skills.add(repo, _need(a.arg, "ahk skills add <source>/<skill> [--layer L]"), a.layer, a.offline)
        print(f"proposed {p['source']}/{p['path']} as {p['name']} @ {p['commit'][:12]} ({p['license']}); "
              f"files to read: {skills._proposals(repo) / p['name']}")
        for f in p["findings"]:
            print(f"  [{f['level']}] {f['id']}: {f['why']}" + (f" — {f['excerpt']}" if f.get("excerpt") else ""))
        fatal = any(f["level"] == "fatal" for f in p["findings"])
        print("cannot be adopted (fatal findings)" if fatal else
              f"read it, then: ahk skills adopt {p['name']}" + (" --accept <id|rule> …" if p["findings"] else "")
              + "\nmeasure it: ahk eval replay --baseline before adopting, ahk eval replay after")
    elif a.action == "adopt":
        print(f"adopted into {skills.adopt(repo, _need(a.arg, 'ahk skills adopt <skill> [--accept ID]'), a.accept)}"
              "; run: ahk render")
    elif a.action == "status":
        _print(skills.status(repo))
    elif a.action == "verify":
        problems = skills.verify(repo, a.upstream)
        for p in problems:
            print(f"{p['name']}: {p['problem']}")
        print("all adopted skills verified" if not problems else "")
        return 1 if problems else 0
    elif a.action == "update":
        staged = skills.update(repo, a.arg)
        for p in staged:
            print(f"{p['name']}: {p['error']}" if "error" in p else
                  f"staged {p['source']}/{p['name']} @ {p['commit'][:12]}: {len(p['findings'])} finding(s); "
                  f"ahk skills adopt {p['name']} to take it")
        print("" if staged else "no adopted skill changed upstream")
        return 1 if any("error" in p for p in staged) else 0
    elif a.action == "retire":
        skills.retire(repo, _need(a.arg, "ahk skills retire <skill> --reason …"), a.reason)
        print("retired; run: ahk render")
    return 0


def dispatch(a, repo) -> int:
    blocked = EVAL_BLOCKED.get(a.cmd, ())
    if in_eval() and (blocked is None or getattr(a, "action", None) in blocked):
        print(f"error: `ahk {a.cmd}` is disabled during an eval replay: it would change shared state")
        return 1
    simple = {"init": cmd_init, "render": cmd_render, "feature-init": cmd_feature_init, "intake": cmd_intake,
              "record": cmd_record, "check": cmd_check, "question": cmd_question, "context": cmd_context,
              "knowledge": cmd_knowledge, "memory": cmd_memory, "feedback": cmd_feedback, "verify": cmd_verify,
              "install": cmd_install, "jev": cmd_jev, "org": cmd_org}
    if a.cmd in simple:
        return simple[a.cmd](a, repo)
    if a.cmd == "doctor":
        report = doctor.run(repo, offline=a.offline)
        print(json.dumps(report, indent=2, ensure_ascii=False) if a.json else doctor.format_report(report))
        return 1 if report["summary"]["fail"] else 0
    elif a.cmd == "use":
        feature.load(repo, a.id)
        feature.set_active(repo, a.id)
    elif a.cmd in ("status", "resume"):
        goal = plan.progress(repo)
        if a.json:  # one object on stdout, exit 0 whenever there is a report; the state is in it
            fid = a.id or feature.active(repo)
            if not fid and (repo / ".harness" / "harness.toml").is_file():
                config.load(repo)  # a configuration that does not load is an error here, not "no feature"
            _print({**(feature.status(repo, fid) if fid else _orientation_report(repo)), **({"goal": goal} if goal else {})})
            return 0
        if not (a.id or feature.active(repo)) and goal:
            print(plan.progress_text(goal))
            return 0
        if not (a.id or feature.active(repo)):
            print(_orientation(repo))
            return 1
        print(feature.status_text(repo, _fid(repo, a.id)))
        if goal:
            print(plan.goal_line(goal))
    elif a.cmd == "stack" and a.action == "catalog":
        cat = stack.catalog(repo)
        _print(cat) if a.json else print(stack.catalog_text(cat))
    elif a.cmd == "stack":
        errors, warnings, _ = stack.check(repo)
        for line in [*(f"error: {e}" for e in errors), *(f"warning: {w}" for w in warnings)] or ["stack ok"]:
            print(line)
        return 1 if errors else 0
    elif a.cmd == "plan":
        if a.action == "status":
            goal = plan.progress(repo)
            print(plan.progress_text(goal) if goal else
                  "No goal to track yet: fill .harness/goal.toml (ahk init --mode indie creates it) and fix what "
                  "`ahk plan check` reports")
            return 0
        errors, warnings = plan.check(repo)
        for line in [*(f"error: {e}" for e in errors), *(f"warning: {w}" for w in warnings)] or ["plan ok"]:
            print(line)
        return 1 if errors else 0
    elif a.cmd == "artifact":
        print(feature.write_template(repo, a.id, a.stage))
    elif a.cmd == "notify":
        print(f"sent {notify.flush(repo)}" if a.action == "flush" else
              ("sent" if notify.send(config.load(repo), f"[harness] {repo.name} · test") else "not sent: check [notify] config"))
    elif a.cmd == "eval":
        if a.action == "report":
            _print(evals.metrics(repo))
        elif a.action == "capture":
            if not a.feature:
                raise replay.EvalError("usage: ahk eval capture <feature id> [--head REV]")
            print(f"golden case written to {replay.capture(repo, a.feature, a.head, a.expect)}")
        elif a.action == "replay":
            res = replay.replay(repo, a.case, a.trials, a.keep, a.save_baseline)
            print(replay.report(res))
            return 1 if (res.get("compare") or {}).get("regressions") or res["unexpected"] else 0
        elif a.action == "ab":
            print(replay.ab_report(replay.ab(repo, a.case, a.trials, a.keep, a.seed)))
        elif a.action == "retrieval":
            res = evals.retrieval(repo, a.save_baseline, a.runs)
            errors = [c for c in res["cases"] if c.get("error")]
            _print({"metrics": res["metrics"], "regressions": res["regressions"], "errors": errors})
            return 1 if res["regressions"] or errors else 0
        elif a.action == "mine":
            added = evals.mine(repo)
            print(f"{len(added)} retrieval case(s) added to .harness/evals/retrieval.toml" if added else
                  "no new cases: the context log has no expanded packs that are not already cases")
        else:
            res = evals.run(repo)
            if a.action == "baseline":
                evals.save_baseline(repo, res)
            _print(res)
            return 1 if res["regressions"] else 0
    elif a.cmd == "skills":
        return cmd_skills(a, repo)
    elif a.cmd == "tests":
        return cmd_tests(a, repo)
    elif a.cmd == "claims":
        fid = _fid(repo, a.id)
        fdir = feature.feature_dir(repo, fid)
        found = {f"review/{role}.json": problems for role, problems in claims.verdicts(repo, fid).items()}
        for doc in sorted(fdir.glob("*.md")):
            problems = claims.artifact_problems(repo, fdir, doc.read_text(errors="replace"))
            if problems:
                found[doc.name] = problems
        for name, problems in found.items():
            print(f"{name}:\n" + "\n".join(f"  - {p}" for p in problems))
        print("every citation resolves" if not found else "")
        return 1 if found else 0
    elif a.cmd == "judge":
        if a.action == "calibrate":
            print(calibrate.render(calibrate.report(repo, a.backend)))
            return 0
        if not a.args:
            raise ValueError("usage: ahk judge gate <action> <intent…> | ahk judge rank <task> <candidate…>")
        _print(mcp_server.call(f"judge_{a.action}", {"action": a.args[0], "intent": " ".join(a.args[1:])}
                               if a.action == "gate" else {"task": a.args[0], "candidates": a.args[1:]}, repo=repo))
    elif a.cmd == "board":
        from .tui import loop  # curses only for this command
        return loop.main(repo)
    elif a.cmd == "monitor":
        from . import monitor  # its HTTP server is a fifth of start-up; only this command needs it
        if a.support:
            print(json.dumps(monitor.support(repo), indent=2))
        elif a.html:
            print(f"written {monitor.snapshot(Path(a.html))}")
        else:
            monitor.serve(a.port, open_browser=not a.no_open)
    elif a.cmd == "update":
        if a.refresh_cache:  # the detached daily check started by the session-start hook
            update.refresh_cache()
            return 0
        if a.check:
            st = update.check()
            print(st["error"] if st.get("error") else
                  f"ahk {update.version()}: {st['behind']} new commit(s) on {st['upstream']}"
                  + ("; local changes present" if st["dirty"] else "") + (f"; {st['ahead']} local commit(s)" if st["ahead"] else ""))
            return 1 if st.get("error") else 0
        return _update(a)
    elif a.cmd == "versions":
        rows = components.check(min_age_days=a.min_age_days)
        print(components.report(rows, a.min_age_days))
        if a.write:
            for line in components.write(None, rows):
                print(f"bumped {line}")
        return 1 if any(r["status"].startswith("error") for r in rows) else 0
    elif a.cmd == "guardrail":
        if a.action in ("new", "adopt", "retire") and not a.id:
            raise ValueError(f"usage: ahk guardrail {a.action} <id>")
        if a.action == "new":
            print(f"draft: {guardrails.new(repo, a.id, a.source).relative_to(repo)} — fill pattern, paths and fixtures, "
                  f"then: ahk guardrail adopt {a.id}")
        elif a.action == "adopt":
            print(f"adopted: {guardrails.adopt(repo, a.id, baseline=a.baseline).relative_to(repo)}")
        elif a.action == "retire":
            print(f"retired: {guardrails.retire(repo, a.id, a.reason).relative_to(repo)}")
        elif a.action == "report":
            for r in guardrails.report(repo) or [{"id": "-", "runs": 0, "fires": 0, "suppressed": 0, "flag": "no active guardrails"}]:
                print(f"{r['id']}: {r['runs']} runs, {r['fires']} fires, {r['suppressed']} suppressed {('— ' + r['flag']) if r['flag'] else ''}")
        else:
            results = guardrails.check(repo, a.id)
            if not results and not guardrails.broken(repo):
                print("no active guardrails (drafts wait in .harness/guardrails/_proposed/: ahk guardrail adopt <id>)")
            for bad in guardrails.broken(repo):
                print(f"broken rule file: {bad}")
            for r in results:
                print(f"{r['id']}: {r['outcome']}")
                for line in r["fixtures"] + [f"  {v['path']}:{v['line']}: {v['excerpt']}" for v in r["violations"]]:
                    print(f"  {line.strip()}")
                if r["blocked"]:
                    print(f"  blocked: {r['blocked']}")
            return 1 if guardrails.broken(repo) or any(r["outcome"] != "pass" for r in results) else 0
    elif a.cmd == "review":
        fid = _fid(repo, a.id)
        if a.action == "decide":
            if not (a.role and a.choice):
                raise ValueError("usage: ahk review decide <ID> <role> accept|rework --reason <why>")
            review.decide(repo, fid, a.role, a.choice, a.reason)
            print(f"{a.role}: {a.choice} recorded")
            return 0
        st = review.status(repo, fid)
        marks = {"approve": "✔", "missing": "·"}
        print(f"Review {fid}:")
        for r in st["required"] + st["extra"]:
            rounds = f", {r['rounds']} round(s) of changes" if r.get("rounds") else ""
            print(f"  {marks.get(r['verdict'], '✖')} {r['role']} — {r.get('why', 'extra verdict')} — {r['verdict']}{rounds}")
        for d in st["drift"]:
            print(f"Possible doc drift: {d['doc']} mentions {', '.join(d['mentions'])} (changed); check it")
    elif a.cmd == "ledger":
        if a.action == "label":
            if not (a.entry and a.label):
                raise ValueError("usage: ahk ledger label <entry-id> good|bad|unknown --evidence <text> "
                                 "(ids starting with '-': ahk ledger label -- <entry-id> ...)")
            if not ledger.label_outcome(repo, a.entry, a.label, a.evidence, sensitive_fields(config.load(repo))):
                raise ValueError(f"no ledger entry {a.entry}")
            print(f"labelled {a.entry} {a.label}")
        elif a.action == "export":
            rows = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in ledger.export(repo))
            Path(a.out).write_text(rows) if a.out else print(rows, end="")
        else:
            print(f"indexed {len(ledger.index(repo))} labelled decisions")
    elif a.cmd == "hook":
        return hooks.main(a.event)
    elif a.cmd == "mcp":
        return mcp_server.serve()
    return 0


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "memory" and a.action in ("promote", "mark") and not a.name:
        print("error: --name is required")
        return 1
    try:
        try:
            repo = _repo()
        except RefusedRepository:
            if a.cmd == "hook":
                return hooks.main(a.event)  # answers for a refused repository itself: its gates must still ask
            raise
        try:
            for message in inplace.recover(repo):  # an `ahk tests` run that was killed leaves files swapped
                print(f"ahk: {message}", file=sys.stderr)
        except (inplace.SwapError, OSError) as exc:  # other commands go on; `ahk tests` refuses until it is fixed
            print(f"ahk: warning: {exc}", file=sys.stderr)
        return dispatch(a, repo)
    except KNOWN_ERRORS as exc:
        machine = a.cmd in ("status", "resume") and a.json  # stdout of the JSON form holds the report or nothing
        machine = machine or a.cmd == "hook"  # Claude Code reads a hook's stdout
        print(f"error: {exc}", file=sys.stderr if machine else sys.stdout)
        return 1
