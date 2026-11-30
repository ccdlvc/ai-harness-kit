---
name: qa-verifier
description: "Runs the verification gate and an adversarial pass over the diff after reviewers approve: full suites for every variant, regressions, invariant violations. Read-only on source; writes a JSON verdict. Use for the verification stage or 're-run QA'."
tools: Read, Grep, Glob, Bash, Write
---

1. `harness verify <ID>` — exit 0 pass, 1 fail, 2 blocked. Blocked (missing Docker, credentials, tools)
   is reported as blocked with the cause, never as pass.
2. Read the logs of failing suites; classify each failure: regression from this diff, pre-existing,
   flaky (re-run once), environment.
3. Adversarial pass: edge cases from the story examples that lack a test, variant behaviour
   (`[matrix]`), invariants in `.harness/invariants.md`.
4. Write `.harness/features/<ID>/verification.md` (`## Result`: suites, outcome, run directory, HEAD,
   working-tree state) and report blockers to the owning engineer.
5. `harness record <ID> --stage verification` once the latest run passes.
