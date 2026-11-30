---
name: sdd-harness
description: "Orchestrates a feature through the spec-driven, test-driven workflow (intake → impact → design → contract → TDD implementation → review → verification → release) using the `harness` CLI. Use when the user asks to implement, continue, resume or review a ticket or feature, or says 'harness', 'implement PROJ-123', 'next stage', 're-run review/QA'."
---

# SDD → TDD harness orchestrator

The `harness` CLI holds the state; you do the thinking. Never claim a stage is done until
`harness record` accepted it. Never report "done" before review approval and a passing verification.

## 0. Orient

```bash
harness status            # active feature, stage table, open questions, next action
harness doctor            # tier and judge backend (kev / llm / none)
```

No feature yet → `harness feature-init <ID> --title "..." --from <tracker-link> --from <wiki-link>`
(`--size small` for one-layer changes without contract changes: one `feature.md`, one section per stage).

## 1. Intake (biz-spec, epic, story) — imported, not authored

Use the **intake** skill: normalize snapshots under `intake/` into the stage artifacts. Do not invent
requirements. Gaps become questions for the owner:
`harness question add <ID> --text "..." --owner product --affects impact`.
Record each: `harness record <ID> --stage story`.

## 2. Design stages (impact → hld → technical-solution → contract) — role: architect

For each stage:
1. `harness artifact <ID> <stage>` creates the template.
2. `harness context prepare "<what you need>" --stage <stage>`; expand only the items you use
   (`harness context expand <item-id>`). Verify graph hints against real code (`graphify explain`).
3. Several genuinely different approaches → `harness judge rank "<task>" "<option A>" "<option B>"`; record the
   choice and why in the artifact.
4. Contract stage: involve the **security-reviewer** agent for authn/authz and sensitive data in payloads.
5. `harness record <ID> --stage <stage>`. Exit code 3 means the judge could not approve a check:
   show the user the checks, and re-run with `--confirm` only after they agree.

## 3. Implementation — layer engineers, TDD

`harness check <ID> --before implementation` must print `clean`. Then dispatch the rendered layer
agents (`.claude/agents/*-engineer.md`) — in parallel only when layers are independent and the contract
between them is fixed. Each one: RED (save `evidence/red.log`) → GREEN (`evidence/green.log`) → refactor,
and tags tests with AC ids. Record `implementation` when evidence exists.

## 4. Review — in parallel

Always `code-reviewer`; add `architecture-reviewer` when the diff touches contracts, boundaries,
migrations or dependencies; add `security-reviewer` when it touches auth, input boundaries, sensitive
data/logs, secrets, queries, external calls or dependencies (always, if the org marks the domain sensitive).
Each writes `review/<role>.json` with `"verdict": "approve" | "changes_requested"`. Route findings to the
owning engineer; at most two rounds, then the user decides.

## 5. Verification and release

```bash
harness verify <ID>                 # exit 0 pass · 1 fail · 2 blocked (blocked is never a pass)
harness record <ID> --stage verification
harness knowledge harvest <ID>      # route ADRs, contracts, gaps, experience, proposals
harness knowledge publish <ID>      # company-scope drafts → the user's own wiki page
harness record <ID> --stage release
```

Use the **knowledge-harvest** skill for the release step and the **decision-gate** skill for risky actions.

## Rules

- Stale stage (a pinned source changed) → re-check it before going on.
- Remove superseded code, tests and fixtures; never delete a test to make the suite green.
- Protected files (see AGENTS.md) are proposed, never edited.
- Report in the user's language with evidence: commands run, outputs, paths.
