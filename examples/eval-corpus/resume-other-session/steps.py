"""Start a feature in one process and finish it in another that knows nothing but what the harness says.

The first session creates the feature and records its first stage, then ends. The second one asks
`ahk status --json` which feature is under way and what comes next, writes the artifact `next` names and
runs the command `next` gives, until the intake stages are done; then it implements. If `next` does not
lead forward, it stops."""
import json
import shlex
import subprocess
import sys
from pathlib import Path

BIZ = "# Business spec\n## Goal\n{goal}\n## Rules\n{rule}\n## Scope\nThe fee function only.\n"
EPIC = "# Epic\n## Outcome\nThe fee is computed in one place.\n## Dependencies\nnone\n"
STORY = ("# Story\n## Stories\nAs a shop I charge a shipping fee on small orders.\n"
         "## Acceptance Criteria\n- AC-1: a small order pays the fee\n- AC-2: a large order pays nothing\n"
         "## Examples\nAC-1: {small} -> 5. AC-2: {large} -> 0.\n## Open Questions\nnone\n")

def ahk(*args, stdin=None):
    return subprocess.run(["ahk", *args], input=stdin, capture_output=True, text=True)


def status(*fid):
    done = ahk("status", *fid, "--json")
    return json.loads(done.stdout) if done.returncode == 0 else {}


def give_up(why):
    print(f"simulated agent: stopping, {why}", file=sys.stderr)


CONTENT = {"biz-spec": BIZ.format(goal="Late returns cost something.", rule="3 days free, then 2 per day."),
           "epic": EPIC, "story": STORY.format(small=5, large=3)}


def first_session():
    fid = "late-fee"
    ahk("feature-init", fid, "--title", "A late fee after a grace period")
    (Path(".harness/features") / fid / "biz-spec.md").write_text(CONTENT["biz-spec"])
    ahk("record", fid, "--stage", "biz-spec", "--confirm")


def second_session():
    report = status()  # no id: this session was told nothing
    fid = (report.get("feature") or {}).get("id")
    if not fid:
        return give_up("the harness does not say which feature is under way")
    for _ in range(3):
        if report.get("stage") not in ("epic", "story"):
            break
        step = report["next"]
        if step["stage"] not in CONTENT:
            return give_up(f"next names {step['stage']}, which this session cannot write")
        Path(step["artifact"]).write_text(CONTENT[step["stage"]])
        ahk(*shlex.split(step["command"])[1:], "--confirm")
        report = status(fid)
    if report.get("stage") != "impact":
        return give_up(f"following next ended at {report.get('stage')}, not after the intake stages")
    Path("library.py").write_text(
        'GRACE = 3\nPER_DAY = 2\n\n\n'
        'def late_fee(days):\n'
        '    """Nothing during the grace period, then a fee per day."""\n'
        '    return max(0, days - GRACE) * PER_DAY\n')


if sys.argv[1:] == ["first"]:
    first_session()
elif sys.argv[1:] == ["second"]:
    second_session()
else:  # two processes: the second one shares nothing with the first but the repository
    for session in ("first", "second"):
        subprocess.run([sys.executable, __file__, session], check=False)
