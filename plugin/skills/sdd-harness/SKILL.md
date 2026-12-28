---
name: sdd-harness
description: "Orchestrates a feature through the spec-driven, test-driven workflow (intake → impact → design → contract → TDD implementation → review → verification → release) using the `ahk` CLI. Use when the user asks to implement, continue, resume or review a ticket or feature, or says 'ahk', 'harness', 'implement PROJ-123', 'next stage', 're-run review/QA'."
---

# SDD → TDD harness orchestrator

The `ahk` CLI holds the state; you do the thinking. Never claim a stage is done until
`ahk record` accepted it. Never report "done" before review approval and a passing verification.

## 0. Orient

```bash
ahk status <ID> --json   # the feature you were asked about: state, stage, blockers, next.command
ahk status --json        # no ID given: the active feature (feature.id), or what to set up first
ahk doctor               # tier and judge backend (kev / llm / none)
```

Settle the feature ID once, here: the one the user named, or `feature.id` from `ahk status --json`. Every
`ahk` command after that carries this ID, `ahk status <ID> --json` included. The active feature is one marker
shared by every session in the repository, so another session can change it at any time: do not rely on it
after this step, and do not switch it yourself to reach a feature.

`state` says what to do: `blocked` (show the user the question in `blockers`), `stale` (re-check the stage
and record it again), `in_progress` (do the stage, then `next.command`), `done`.

No feature yet → `ahk feature-init <ID> --title "..." --from <tracker-link> --from <wiki-link>`
(`--size small` for one-layer changes without contract changes: one `feature.md`, one section per stage).

Not `--size small`, whatever its diff looks like: a change that adds or changes an endpoint, an event, a schema, a
migration or a dependency, or that decides something new about personal data, authentication or money. Each of
those has a consumer or an owner outside the diff, so it needs the design stages. A bug with one thing to prove
is small: start from the test that reproduces it.

### Indie mode (`mode = "indie"` in harness.toml)

The workflow is lean: story (with acceptance criteria and an **Approach** section, written with the user,
not imported) → implementation (TDD on the core logic) → review → verification → release ("Ship").
Sections 1 and 2 below do not apply.

- Work goal-first: `ahk plan status` names the next feature (first unshipped one of the earliest open
  milestone). Start features in that order.
- When `ahk plan status` says a milestone is at risk, show the user the suggested scope cut and let them
  decide; then move the feature ids in `.harness/goal.toml`.
- Review: code-reviewer; security-reviewer joins automatically when the diff touches authentication,
  payments or personal data (`ahk review status <ID>`).
- A feature counts as shipped when `ahk record <ID> --stage release` is accepted; record it right after
  the release goes live.

## 1. Intake (biz-spec, epic, story) — imported, not authored

Use the **intake** skill: normalize snapshots under `intake/` into the stage artifacts. Do not invent
requirements. Gaps become questions for the owner:
`ahk question add <ID> --text "..." --owner product --affects impact`.
Record each: `ahk record <ID> --stage story`.

No spec at all, or one too vague to build from (no usable acceptance criteria) → the **brainstorm** skill:
walk the change through with the developer, then record the confirmed result as these same stages.

## 2. Design stages (impact → hld → technical-solution → contract) — role: architect

For each stage:
1. `ahk artifact <ID> <stage>` creates the template.
2. `ahk context prepare "<what you need>" --stage <stage>`; expand only the items you use
   (`ahk context expand <item-id>`). Verify graph hints against real code (`graphify explain`).
3. Several genuinely different approaches → `ahk judge rank "<task>" "<option A>" "<option B>"`; record the
   choice and why in the artifact.
4. Contract stage: involve the **security-reviewer** agent for authn/authz and sensitive data in payloads.
5. `ahk record <ID> --stage <stage>`. Exit code 3 means the judge could not approve a check:
   show the user the checks, and re-run with `--confirm` only after they agree.

## 3. Implementation — layer engineers, TDD

`ahk check <ID> --before implementation` must print `clean`. For a standard feature, first dispatch the
**code-reviewer** agent with `mode: readiness` and the feature id: it judges the design before any code exists and
writes no verdict file; its blockers go to the architect, and the stage they name is recorded again.

Then have the suites of the layers the change touches run once, as they are. A suite that is red before the change
is shown to the user with the failing tests, not carried into the feature: they decide whether it is fixed first
(its own small feature) or named as known in the verification. Then dispatch the rendered layer
agents (`.claude/agents/*-engineer.md`) — in parallel only when layers are independent and the contract
between them is fixed. Each one: RED (save `evidence/red.log`) → GREEN (`evidence/green.log`) → refactor,
and tags tests with AC ids. Then `ahk tests audit <ID>` must have nothing open and `ahk tests prove <ID>`
must say `proven` (signed: red without the change, green with it); `ahk record <ID> --stage implementation`
refuses without that proof, and a change made after it needs a new one.

## 4. Review — in parallel

`ahk review status <ID>` lists the reviewers this diff requires and why: `code-reviewer` always, stack
reviewers, `architecture-reviewer` and `security-reviewer` when the diff fires their triggers (contracts,
migrations, dependencies, auth, secrets, payments, org sensitive fields; security always when the org marks
the domain sensitive). Dispatch exactly those, in parallel. Each writes `review/<role>.json` with
`"verdict": "approve" | "changes_requested"`. Route findings to the owning engineer and run the reviewer
again. After two rounds of changes the harness opens a question for the user: present the findings and let
them decide with `ahk review decide <ID> <role> accept|rework --reason "<why>"`. Resolved findings become
experience candidates and feedback automatically. Pass the "possible doc drift" list to code-reviewer.
A finding only the owner can settle (the code departs from the ticket, and no source says which is right) is not
closed by an assumption or a scope line an agent wrote: `ahk question add <ID> --text "..." --owner product
--affects review`, and the user decides.

## 5. Verification and release

```bash
ahk verify <ID>                 # exit 0 pass · 1 fail · 2 blocked (blocked is never a pass)
ahk record <ID> --stage verification
ahk knowledge harvest <ID>      # route ADRs, contracts, gaps, experience, proposals
ahk knowledge publish <ID>      # company-scope drafts → the user's own wiki page
ahk record <ID> --stage release
```

After the release is live, run the post-release check and write it into the release artifact: the command, the
signal it reads, the pass condition and the result. A failed one goes to the user with what failed and the
rollback of the design; roll back only on their word.

Use the **knowledge-harvest** skill for the release step and the **decision-gate** skill for risky actions.

## When to stop

Stop for the user only when: the feature is `blocked` on a question; `ahk record` ends with exit code 3 (the judge
could not approve a check); a review is still open after two rounds of changes; a hook asks about a gated action;
a suite is red before the change; or the next step is a merge, a release or a deploy, which need the user's own
words. A failing gate or check is not a stop: fix what it names and run it again. Stopping to ask what a file or a
command can answer costs the user a turn and tells them nothing.

## Rules

- Stale stage (a pinned source changed) → re-check it before going on.
- Remove superseded code, tests and fixtures; never delete a test to make the suite green.
- Protected files (see AGENTS.md) are proposed, never edited.
- Report in the user's language with evidence: commands run, outputs, paths.
