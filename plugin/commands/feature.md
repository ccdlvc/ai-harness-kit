---
description: Start or resume a feature through the SDD → TDD harness
argument-hint: <ID> [tracker or wiki links...]
---

Use the `sdd-harness` skill for feature `$ARGUMENTS`.

If the feature does not exist yet, create it with `ahk feature-init` using the first argument as the id
and every link as `--from`; then run the intake. If it exists, run `ahk status <ID> --json` and continue
from `next.command`, unless `state` is `blocked`: then show the user the question in `blockers`. Name that ID in every `ahk` command: the active feature can be changed by another session.
Stop and ask the user whenever the judge cannot approve a check or a question blocks the stage.
