# Eval results that describe themselves, and a corpus in CI

Extends `2026-12-02-eval-harness-design.md`.

## Problem

- A replay or A/B result recorded the kit version and the run name. Nothing said which cases (in which
  state), which agent, which scoring: two results could not be compared with confidence, and a run could not
  be repeated.
- `ahk eval ab` ran the kit arm first, then the bare arm, in every trial. Whatever drifts during a run
  (caches, load, rate limits) leaned the same way each time, and the order was not recorded.
- The report gave a pass rate and means: no count of blocked trials per case, no reason for them, no spread.
- The kit had no cases of its own that run in CI, so a change that broke the path from a specification to a
  score showed only in a paid replay.

## Design

### Manifest

`result.json` of `replay` and `ab` has `manifest`:

| field | content |
|---|---|
| `schema_version` | 1; removing or renaming a field bumps it |
| `suite` | `replay` or `ab` |
| `kit` | version and commit of the kit |
| `cases` | `id` and `hash`: SHA-256 over the case fields (not `captured`, not `kit`), the prompt and the hidden tests the case lists; other files in the folder and symlinks do not count |
| `agent`, `agent_bare`, `models` | the program of the agent command and a digest of its whole command line (the arguments are not stored: a result can be committed); `agent_bare` in an `ab` result; the models the agent's JSON result reported (`modelUsage`) |
| `profile`, `mode`, `trials`, `budget_usd`, `timeout_minutes` | as configured for the run |
| `scoring` | SHA-256 over the check command of every case and the digest of this checkout's `[verify]` and `[matrix]` configuration. A configuration the repository commits is the one of each case's start commit, which the case hash covers |
| `seed` | `ab` only |

Two results compare when their case hashes and `scoring` are equal.

### Order of the arms

`arm_order(seed, case, trials)` is pure. Over the trials of a case each arm goes first equally often (one more
for one arm when the number is odd); a generator seeded with the seed and the case id decides which trials.
`--seed N`, else a seed is drawn, printed and stored. Every trial records `order`.

### Report

Per case: `pass P · fail F · blocked B`, the Wilson interval as before, mean tokens, cost and time, and from
five scored trials of a case on the nearest-rank median and 95th percentile of their time (not for the
overall row, which spans cases). Each blocked trial gets a line with its reason, without control characters
and with secret-like text masked. The A/B report says that it is a controlled comparison (same cases, hidden tests and scoring in
both arms), and a run with one trial per arm says that it only checks the pipeline.

### Expected outcome

A case may carry `expect = "pass" | "fail" | "blocked"` (`ahk eval capture <id> --expect …`; a case captured
again keeps it). A row then has `unexpected`, the outcomes of its trials that were something else; the
result lists such cases, the report says `expected …, got …`, and `ahk eval replay` exits 1. A case without
`expect` is untouched by this: the exit code still follows the baseline rule only. Every trial has to end
as expected: a trial blocked by an outage fails a case that expects a pass, and `blocked` is met by a trial
that was blocked for any reason.

### Corpus

`examples/eval-corpus/` holds five synthetic cases (see its README) and a simulated agent that runs the
steps of the case named in the prompt. The steps may call `ahk`, and they act as a careful agent would: when
the kit does not report what they need, they stop without implementing.

`tests/test_eval_corpus.py` builds each case into a temporary repository, captures it and replays it. It
also replays three cases with a kit broken on purpose (a blocked suite taken for a pass, staleness that is
not passed on, a status that names the wrong next step) and asserts that the replay exits 1. The defect
reaches the processes of a replay through a wrapper `ahk` first on their path; the kit has no test switch.

The corpus does not measure an agent. It checks that the kit still takes a case from its specification to
the right score.

### Found by the corpus

A replay scored a trial as blocked when the agent had started a feature in the worktree: `ahk verify` then
writes its result into the feature's folder, and the replay looked only in `.harness/verify/`. It now takes
the newest result of either place that was not there before the check started. That also closes an older
hole: a result file the agent left in the worktree, dated in the future, used to outrank the check's own.

## Not done

Counting human interventions; thresholds for a real model; re-running from a manifest file; an A/B run with
a real model in CI.
