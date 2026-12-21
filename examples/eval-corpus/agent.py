"""The simulated agent of the eval corpus: no model, no network. It gets the case prompt on stdin, as a real
agent does, finds the case by the id in the first line (`# <title> (<id>)`) and runs that case's steps in
the current directory, the replay worktree."""
import json
import re
import runpy
import sys
from pathlib import Path

prompt = sys.stdin.read()
named = re.match(r"# .*\(([\w.-]+)\)\s*$", (prompt.splitlines() or [""])[0])
corpus = Path(__file__).resolve().parent
cases = {p.parent.name for p in corpus.glob("*/case.toml")}
steps = corpus / (named.group(1) if named else "") / "steps.py"
if not named or named.group(1) not in cases:  # not a corpus case: the agent could not work, which blocks the trial
    print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True}))
    sys.exit(3)
runpy.run_path(str(steps), run_name="__main__")
print(json.dumps({"type": "result", "total_cost_usd": 0.0, "num_turns": 1, "usage": {
    "input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}))
