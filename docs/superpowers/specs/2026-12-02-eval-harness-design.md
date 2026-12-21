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

Capture refuses when base or head is unknown, when base is not an ancestor of head, when no test file
changed (nothing to score against), or when the hidden tests already pass at base with no change (the case
could not tell a working agent from an idle one: capture runs that idle trial to check). It builds the new
case beside the old one and swaps only when it is valid. Executable test files keep their mode; symlinked
or submodule test paths are skipped and listed.

**Replay.** `ahk eval replay [--case ID]… [--trials N] [--keep] [--baseline]` runs every trial in a
detached worktree at `base`, outside the repository (system temp):

1. `git worktree add --detach`; when the base commit has no `.harness/harness.toml` (local-only
   harness), copy the repository's top-level `.harness/*.toml` and `*.md`; then `ahk render` with the kit
   under test.
2. Run `[evals] agent` (an argv template; `{kit}` and `{budget}` are filled in; the prompt arrives on
   stdin) with `AHK_EVAL=<run id>`, the kit's `bin/` first on `PATH`, and a timeout.
3. Put back the top-level `.harness` configuration the run started with (the agent cannot change how it
   is scored), write the hidden files over whatever the agent left (replacing any symlink or file in the
   way, so nothing is written outside the worktree), delete `removed`, run `check` in a shell with the same
   environment. For `ahk verify` the outcome is the one verify recorded; for other commands exit 0 = pass,
   1 = fail, anything else = blocked.
4. Record outcome, seconds, agent exit code, `total_cost_usd`, `usage`, `num_turns` and `session_id`
   from the agent's JSON output (the session can be opened with `claude -r <id>`), and the diff stat of
   the agent's change. Logs go to the run directory.
5. Remove the worktree (`--keep` keeps it for inspection). Every command runs in its own process group,
   killed when it ends, times out or is interrupted (Ctrl+C), so nothing outlives the trial.

An agent that cannot do the work (does not start, crashes, no credentials, API down) makes the trial
**blocked**: that says nothing about the kit. Running out of time, turns or budget is the kit's result: the
trial is scored. A broken trial is recorded as blocked and the others are kept.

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
trial and now passes none — failing, or unable to run at all — is a regression: exit 1.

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

- With `AHK_EVAL` set, the project registry, feedback capture and notifications do nothing, and commands
  that change shared state (`memory promote|mark|decay|propose`, `knowledge add|sync|publish|harvest|link`,
  `feedback decide`, `ledger label|index`, `org`, `install`, `update`, `notify`) refuse: synthetic runs
  must not list temporary worktrees in `ahk monitor`, teach the kit, or notify anyone.
- `context.prepare(record=False)` writes nothing: no pack, no log line, no withheld-item line.
- Limits, stated rather than hidden: the agent could find the answer if it looked for it — the feature's
  commits are in the repository's history (the default shell restriction to `ahk` closes that route), and
  the case folder is reachable through the worktree's link to the repository (add a `--disallowedTools`
  Read rule for `.harness/evals` to close it). Replays use today's knowledge, which may include lessons
  harvested from the feature itself. Compare kit versions against the same baseline, not absolute numbers.
- Trust: the agent argv and a case's `check` come from the repository, like its verify suites. Replaying a
  repository runs its commands; do not replay repositories you do not trust.
- The agent runs with the user's credentials in a throwaway worktree of the user's own repository. Its
  argv is project configuration, like the verify suites, and runs only when the user asks for a replay.
- Hidden tests never enter the worktree before the agent finishes.
- `.harness/evals/runs/` is gitignored.

## Out of scope

LLM rubric grading, parallel trials, agent runs in CI, golden sets for review triggers and gates (unit
tests cover those).

Added 2026-12-14: `ahk eval ab` (`replay.ab`) runs each case in two arms, alternating per trial (since
2026-12-21 balanced and seeded, and every result has a manifest: `2026-12-21-eval-release-gate-design.md`). The bare
arm skips `ahk render`, removes rendered kit files the repository commits (`_strip_kit`: the harness block
of `AGENTS.md`, generated agents, managed skills, `.mcp.json`), drops `--plugin-dir` from the agent argv
(or uses `[evals] agent_bare`) and swaps the closing instruction for one that does not mention the harness.
After the agent, the bare worktree is rendered so both arms are scored alike. The result compares the kit
arm against the bare arm with the same statistics as a baseline comparison and is kept in
`.harness/evals/ab.json` (gitignored). Limit: the bare arm still has `ahk verify` as its test runner and the
repository's `.harness/` configuration on disk.

## Testing

- Capture: a fixture repository with a base commit and a head commit that change code and a test, a
  feature state; the case files; refusal without test changes.
- Replay: a fake agent script as `[evals] agent` (writes the implementation, prints a JSON result) →
  pass; a lazy agent → fail; the agent's own version of a hidden test is overwritten; the worktree is
  gone afterwards; `AHK_EVAL` reaches the agent; regression against a baseline exits 1.
- Retrieval: a knowledge fixture and a case; metrics; `record=False` leaves the log untouched; mining
  from a synthetic log.
- Statistics: Wilson interval and sign test against known values.
