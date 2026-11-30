---
description: Start or resume a feature through the SDD → TDD harness
argument-hint: <ID> [tracker or wiki links...]
---

Use the `sdd-harness` skill for feature `$ARGUMENTS`.

If the feature does not exist yet, create it with `harness feature-init` using the first argument as the id
and every link as `--from`; then run the intake. If it exists, run `harness status` and continue from the
next action. Stop and ask the user whenever the judge cannot approve a check or a question blocks the stage.
