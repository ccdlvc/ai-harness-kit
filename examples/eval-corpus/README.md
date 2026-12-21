# Eval corpus

Five synthetic cases the kit replays against itself in CI (`tests/test_eval_corpus.py`), with a simulated
agent instead of a model. They do not measure an agent. They check that the kit still takes a case from
its specification to the right score: capture, worktree, render, the CLI the agent drives, verification,
and the comparison with the outcome the case expects.

| case | what the simulated agent does | expects |
|---|---|---|
| `small-bug` | fixes one function | pass |
| `contract-change` | changes a signature and its caller | pass |
| `stale-intake` | records the intake stages, pastes a new revision of the ticket, and goes on only when `ahk status --json` reports the stages stale and they are recorded again | pass |
| `blocked-verification` | implements the feature but leaves the suite's runner not executable | blocked |
| `resume-other-session` | one process starts the feature and exits; a second one reads `ahk status --json` and follows `next` | pass |

A case is a folder:

- `case.toml`: `id`, `title`, `expect` (`pass`, `fail` or `blocked`);
- `harness.toml`: the repository's `.harness/harness.toml`; `{python}` (the interpreter), `{python_sh}` (the
  same, quoted for a shell command) and `{agent}` are filled in when the case is built;
- `base/`: the repository at the start;
- `spec.md`: the feature, as the agent gets it in its prompt;
- `solution/`: what the shipped feature changed, the tests among them (they become the hidden tests);
- `steps.py`: what the simulated agent does in the worktree. It may call `ahk`. When the kit does not
  behave as a careful agent needs, it stops without implementing, and the hidden tests fail.

`agent.py` is the simulated agent: it reads the prompt, finds the case by the id in its first line and runs
that case's `steps.py`.

Everything here is invented: no real ticket, service, host or rule.
