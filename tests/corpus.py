"""Build the eval corpus (examples/eval-corpus) into temporary repositories, and break the kit on purpose.

A corpus case becomes a repository with two commits (the start, the shipped feature) and a captured golden
case. `broken_kit` gives the processes of a replay (the simulated agent's `ahk` calls and the check) a kit
with one defect, without any switch in the kit itself: a wrapper `ahk` first on their PATH applies the
defect and then runs the real CLI.
"""
from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from helpers import KIT
from aiharness import feature, replay

CORPUS = KIT / "examples" / "eval-corpus"
CASES = sorted(p.name for p in CORPUS.iterdir() if (p / "case.toml").is_file())


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def meta(case: str) -> dict:
    return tomllib.loads((CORPUS / case / "case.toml").read_text())


def build(case: str, repo: Path) -> dict:
    """The case as a git repository at `repo`, captured as a golden case. Returns the case's fields."""
    source, fields = CORPUS / case, meta(case)
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "corpus@example.com")
    _git(repo, "config", "user.name", "Corpus")
    shutil.copytree(source / "base", repo, dirs_exist_ok=True)
    (repo / ".harness").mkdir()
    quoted = lambda path: json.dumps(str(path))[1:-1]  # inside a TOML basic string
    (repo / ".harness" / "harness.toml").write_text(
        (source / "harness.toml").read_text().replace("{python_sh}", quoted(shlex.quote(sys.executable)))
        .replace("{python}", quoted(sys.executable)).replace("{agent}", quoted(CORPUS / "agent.py")))
    (repo / ".gitignore").write_text(".harness/features/\n.harness/evals/runs/\n.harness/verify/\n__pycache__/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "start")
    feature.init_feature(repo, fields["id"], title=fields["title"], size="small")
    (feature.feature_dir(repo, fields["id"]) / "feature.md").write_text("## Story\n" + (source / "spec.md").read_text())
    shutil.copytree(source / "solution", repo, dirs_exist_ok=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"{fields['id']} shipped")
    replay.capture(repo, fields["id"], expect=fields.get("expect"))
    return fields


# --- deliberate defects ---------------------------------------------------------------------------------------

def _blocked_is_a_pass() -> None:
    from aiharness import verify
    real = verify._classify
    verify._classify = lambda rc, output, vcfg: "pass" if real(rc, output, vcfg) == "blocked" else real(rc, output, vcfg)


def _stale_stops_at_the_stage() -> None:
    from aiharness import stages
    stages.downstream = lambda stage_list, sid: []


def _next_is_the_first_stage() -> None:
    from aiharness import feature as feature_mod
    real = feature_mod.status

    def status(repo, fid):
        report = real(repo, fid)
        if report["next"]["stage"]:
            first = report["stages"][0]["id"]
            report["next"].update(stage=first, command=f"ahk record {fid} --stage {first}",
                                  artifact=f".harness/features/{fid}/{first}.md")
        return report
    feature_mod.status = status


DEFECTS = {"blocked-is-a-pass": _blocked_is_a_pass, "stale-stops-at-the-stage": _stale_stops_at_the_stage,
           "next-is-the-first-stage": _next_is_the_first_stage}

WRAPPER = """#!/bin/sh
PYTHONPATH={path} exec {python} -c {code} "$@"
"""
CODE = "import sys, corpus; corpus.DEFECTS[{defect!r}](); from aiharness.cli import main; sys.exit(main())"


@contextmanager
def broken_kit(defect: str, folder: Path):
    """While this holds, the processes a replay starts find an `ahk` with the defect first on their PATH."""
    folder.mkdir(parents=True, exist_ok=True)
    wrapper = folder / "ahk"
    wrapper.write_text(WRAPPER.format(path=shlex.quote(f"{KIT}:{Path(__file__).resolve().parent}"),
                                      python=shlex.quote(sys.executable),
                                      code=shlex.quote(CODE.format(defect=defect))))
    wrapper.chmod(0o755)
    real = replay._env

    def env(run_id: str) -> dict:
        found = real(run_id)
        return {**found, "PATH": f"{folder}:{found['PATH']}"}
    with mock.patch.object(replay, "_env", side_effect=env):
        yield
