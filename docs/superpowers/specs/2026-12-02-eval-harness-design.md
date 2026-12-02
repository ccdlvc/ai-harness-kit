# Eval harness — design

Date: 2026-12-02 · Status: approved (autonomous mode) · Group C of the post-gap roadmap

## Why

The design promises "evaluate before adopting", and the next work (Group D: retrieval fusion, bandit
context budgets, judge calibration) changes behaviour that unit tests cannot judge. Today `ahk eval` has
productivity metrics from local logs and a shell-task regression set; nothing replays real work and
nothing measures retrieval. Without that, every kit change is a guess.

## What

Two suites join `ahk eval`, each with a way to build its cases from real history.

### 1. Replay — real features, re-implemented by the agent with the kit under test

**Capture.** `ahk eval capture <ID> [--head REV]` turns a shipped feature into a golden case in
`.harness/evals/cases/<ID>/` (committed with the repository):

- `case.toml`: `id`, `title`, `base` (the commit the feature started from, from its state), `head`
  (`--head`, else the state's `head`, else `HEAD`), `hidden` (test files changed between base and head,
  matched by `[evals] test_globs`), `removed` (test files deleted), `check` (default `ahk verify`),
  `captured`, `kit` (version).
- `prompt.md`: the feature title and its artifacts written before implementation (biz-spec … contract;
  a small feature's `feature.md`), each capped at `[evals] artifact_chars`, passed through the egress
  redaction, followed by one instruction: implement it here and finish when `ahk verify` passes.
- `hidden/<path>`: each hidden test file as it was at head.

Capture refuses when base or head is unknown, when base is not an ancestor of head, or when no test file
changed (nothing to score against).

**Replay.** `ahk eval replay [--case ID]… [--trials N] [--keep] [--baseline]` runs every trial in a
detached worktree at `base`, outside the repository (system temp):

1. `git worktree add --detach`; when the base commit has no `.harness/harness.toml` (local-only
   harness), copy the repository's top-level `.harness/*.toml` and `*.md`; then `ahk render` with the kit
   under test.
2. Run `[evals] agent` (an argv template; `{kit}` and `{budget}` are filled in; the prompt arrives on
   stdin) with `AHK_EVAL=<run id>`, the kit's `bin/` first on `PATH`, and a timeout.
3. Write the hidden files over whatever the agent left, delete `removed`, run `check` in a shell with the
   same environment. Exit 0 = pass, 1 = fail, anything else = blocked.
4. Record outcome, seconds, agent exit code, `total_cost_usd`, `usage`, `num_turns` and `session_id`
   from the agent's JSON output (the session can be opened with `claude -r <id>`), and the diff stat of
   the agent's change. Logs go to the run directory.
5. Remove the worktree (`--keep` keeps it for inspection).

Default agent:

```
claude -p --output-format json --setting-sources project,local --plugin-dir {kit}/plugin
       --permission-mode acceptEdits --allowedTools "Bash(ahk:*)" --max-budget-usd {budget}
```

Only the project's settings and the kit's plugin load (not the user's personal plugins, hooks or
settings, so runs are comparable), edits are allowed, the shell only through `ahk` (`ahk verify` runs the
suites), and each trial has a dollar cap (`[evals] budget_usd`). Never `--dangerously-skip-permissions`
by default.

**Results.** `.harness/evals/runs/<stamp>-replay/result.json` (gitignored): per case passes/trials, pass
rate with a Wilson 95% interval, mean tokens, cost and seconds; overall the same. `--baseline` stores the
summary in `.harness/evals/baseline-replay.json` (committed: the reference for kit changes). Every run
compares with it: per case Δ pass rate, Δ tokens, Δ cost; across cases a two-sided sign test (cases
better vs worse) says whether the difference is more than noise. A case that passed every baseline
trial and fails every trial now is a regression: exit 1.

Measuring a kit change: replay with the current kit and `--baseline`, change or update the kit, replay
again.

### 2. Retrieval — offline, deterministic, cheap

- `.harness/evals/retrieval.toml`: `[[case]]` with `id`, `query`, optional `stage` and `task_type`,
  and `expect` (item ids, or substrings of an item's `ref`).
- `ahk eval mine` appends cases from `.harness/context/log.jsonl`: a context pack followed by expansions
  of its items (an expansion is the agent saying "this was useful") becomes a case whose `expect` lists
  the expanded ids. Packs without expansions are skipped; cases are deduplicated by query. Logged
  queries are already redacted.
- `ahk eval retrieval [--baseline]` runs `context.prepare(..., record=False)` per case — no pack file,
  no log line, so the eval never moves the precision metric — and reports hit rate (an expected item is
  in the pack), recall, MRR and mean tokens. It compares with `.harness/evals/baseline-retrieval.json`;
  a metric down by more than `[evals] retrieval_tolerance` (default 0.02) is a regression: exit 1.

### Side effects and safety

- With `AHK_EVAL` set, the project registry and feedback capture do nothing: synthetic runs must not
  list temporary worktrees in `ahk monitor` or teach the kit from their prompts and reviews.
- The agent runs with the user's credentials in a throwaway worktree of the user's own repository. Its
  argv is project configuration, like the verify suites, and runs only when the user asks for a replay.
- Hidden tests never enter the worktree before the agent finishes.
- `.harness/evals/runs/` is gitignored.

## Out of scope

LLM rubric grading, parallel trials, agent runs in CI, a one-command kit A/B (the baseline covers it),
golden sets for review triggers and gates (unit tests cover those).

## Testing

- Capture: a fixture repository with a base commit and a head commit that change code and a test, a
  feature state; the case files; refusal without test changes.
- Replay: a fake agent script as `[evals] agent` (writes the implementation, prints a JSON result) →
  pass; a lazy agent → fail; the agent's own version of a hidden test is overwritten; the worktree is
  gone afterwards; `AHK_EVAL` reaches the agent; regression against a baseline exits 1.
- Retrieval: a knowledge fixture and a case; metrics; `record=False` leaves the log untouched; mining
  from a synthetic log.
- Statistics: Wilson interval and sign test against known values.
