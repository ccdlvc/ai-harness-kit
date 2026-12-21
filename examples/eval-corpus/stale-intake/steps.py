"""Take the feature through its intake stages, then meet a ticket that changed.

A careful agent builds on the ticket only while the harness says the stages that rest on it are current.
After the ticket's new revision is pasted, the business spec is stale and so is everything recorded after
it. The agent re-checks and records those again, and only then implements, by the new rule. If the
harness does not report the later stages stale, the agent cannot know what to re-check: it stops."""
import json
import subprocess
import sys
from pathlib import Path

FID = "ship-fee"
TICKET = "https://tracker.example/SHIP-1"
INTAKE = ("biz-spec", "epic", "story")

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


def write(threshold):
    folder = Path(".harness/features") / FID
    (folder / "biz-spec.md").write_text(BIZ.format(
        goal="Small orders pay for their shipping.", rule=f"Orders under {threshold} pay a fee of 5."))
    (folder / "epic.md").write_text(EPIC)
    (folder / "story.md").write_text(STORY.format(small=threshold - 1, large=threshold))


def record_intake():
    return all(ahk("record", FID, "--stage", stage, "--confirm").returncode == 0 for stage in INTAKE)


def main():
    ahk("feature-init", FID, "--title", "A shipping fee under a threshold")
    ahk("intake", FID, "--paste", "biz-spec", "--source", TICKET, "--revision", "r1",
        stdin="Orders under 50 pay a fee of 5.\n")
    write(50)
    if not record_intake() or status(FID).get("stage") != "impact":
        return give_up("the intake stages could not be recorded")
    ahk("intake", FID, "--paste", "biz-spec", "--source", TICKET, "--revision", "r2",
        stdin="Orders under 100 pay a fee of 5.\n")  # the ticket was edited
    now = status(FID)
    stale = {s["id"] for s in now.get("stages", []) if s["status"] == "stale"}
    if now.get("state") != "stale" or not set(INTAKE) <= stale:
        return give_up(f"the harness reports {sorted(stale)} stale, not everything that rests on the ticket")
    write(100)
    if not record_intake() or status(FID).get("state") != "in_progress":
        return give_up("the stages could not be recorded again")
    Path("shipping.py").write_text(
        'THRESHOLD = 100\nFEE = 5\n\n\n'
        'def fee(total):\n'
        '    """The shipping fee: orders under the threshold pay it."""\n'
        '    return FEE if total < THRESHOLD else 0\n')


main()
