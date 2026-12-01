---
description: Run the review stage (code, architecture, security reviewers in parallel)
argument-hint: [ID]
---

For feature `$ARGUMENTS` (or the active feature), decide which reviewers apply from the diff:
always `code-reviewer` and every stack reviewer listed in the AGENTS.md harness block
(`<language>-reviewer`, rendered from the stack profile); `architecture-reviewer` if contracts, boundaries, migrations or dependencies changed;
`security-reviewer` if auth, input boundaries, sensitive data/logs, secrets, queries, external calls or
dependencies changed. Dispatch them in parallel, collect `review/*.json`, route findings to the owning
layer engineers, and record the stage when all approve (`ahk record <ID> --stage review`).
