# Review signals (group B)

Design §6 says which reviewers run (code-reviewer always; architecture-reviewer when the diff touches a
contract, boundary, migration or dependency; security-reviewer when it touches auth, input boundaries,
sensitive data, secrets, queries, external calls or dependencies, and always when the org marks the domain
sensitive), that `changes_requested` goes back to the owning engineer, and that after two rounds the user
decides. §4.2–4.3 and §5.1 add that resolved review findings are experience, recurring findings become rule
proposals, and doc drift is caught at review. Today the review exit check approves whatever verdict files
exist, nothing reads triggers or `compliance.sensitive_domain`, no history is kept and nothing is learned.
Decisions taken without a brainstorm round at the user's request (2026-12-02), following the design.

## Required reviewers

- The diff of a feature = `git diff --name-only <base>` plus untracked files; `base` is recorded at
  `feature-init` (`git rev-parse HEAD`); older features fall back to the merge-base with `main`/`master`,
  else `HEAD`.
- `[review.triggers]` (kit defaults, extendable by profiles and org packs) names path-glob sets: `contract`,
  `migration`, `dependency`, `auth`, `secrets`, `payment`. `[roles.<reviewer>] trigger = [...]` picks them:
  architecture-reviewer = contract, migration, dependency; security-reviewer = auth, secrets, payment,
  dependency, contract. Security-reviewer also fires when the diff text mentions an org sensitive field, and
  always when `compliance.sensitive_domain = true`.
- Required = code-reviewer + stack reviewers (unless `review.stack_reviewers = false`) + triggered roles, each
  with a reason ("migration: db/migration/V2__add.sql").
- `all_active_reviewers_approve` requires an `approve` verdict from every required reviewer (missing ones are
  listed with their reason) and from any extra verdict file present.
- `ahk review status [ID]` prints required reviewers, why, their verdict and round, and doc-drift warnings. The
  AGENTS block and the sdd-harness skill point to it; indie mode loses the manual security reminder because
  the trigger is automatic now.

## Rounds, escalation and decisions

- `review.sync` (run by `ahk review status` and the exit check) snapshots a verdict file into
  `review/history/<role>-<n>.json` whenever its content changes, and emits `review_changes_requested` for
  a new `changes_requested`.
- From the second `changes_requested` round of a reviewer, the review is escalated: one open question for
  the user ("<role> requested changes twice: decide") and a notification.
- `ahk review decide <ID> <role> accept|rework --reason <text>` (the only command that closes the question; when the
  reviewer approved meanwhile, `accept` just closes it): `accept` writes an `approve` verdict marked
  `decided_by = "user"` with the reason; both choices are ledger `decision` entries (labelled when the
  feature ships) and resolve the escalation question.

## Learning from review

- When a reviewer goes `changes_requested` → `approve`, its earlier findings become one experience candidate
  (trigger = the first blocker/major problem, resolution = "fixed before review approval", evidence = both
  history snapshots) and each blocker/major finding becomes a feedback event (`kind = "review_finding"`), so
  recurring findings cluster into rule proposals through the existing feedback thresholds.

## Doc drift

- For each changed source file, its stem (`OrderService`) is searched in the project docs (`knowledge.docs`,
  whole word). Docs that mention a changed stem but are not part of the diff are listed by `ahk review status`
  as "possible doc drift"; the code-reviewer agent checks them and blocks when a doc is now wrong.

## Addendum after code review

- A project can add trigger globs and roles but never remove the trusted ones (lists are unioned);
  `review.stack_reviewers` is trusted-only, so only the mode preset can turn stack reviewers off.
- The feature base must be a commit that is an ancestor of HEAD; otherwise the merge-base with the main branch
  is used when it differs from HEAD; otherwise the base is unknown and every role is required ("diff base
  unknown: review everything"). Repositories without commits use staged and new files. Renames count as
  delete + add. State, review history and ledger files are protected from agent edits.
- A new round needs a new verdict or new findings (timestamps and rewording do not count); snapshots use
  exclusive creation; roles must be safe ids; `decide` needs a pending `changes_requested`.
- Doc drift skips generic file names (util, main, index…) and scans each doc once; sensitive fields also match
  inside camelCase identifiers.

## Out of scope

Raising a feature's size mid-way; blocking edits before `check --before implementation` (stays a reminder).

Added 2026-12-14: triggers also fire through the code graph — a path one code link (call, import, use,
reference, inheritance; either direction) from a changed file, when `graphify-out/graph.json` exists
(`graph.linked_files`). One hop only; no graph, or an unreadable one, means paths only. The graph is an
untrusted repository file, so it only ever adds a reviewer.

## Tests

Triggers per role (migration file → architecture; auth path → security; sensitive field in diff → security;
sensitive domain → security always; indie without stack reviewers); exit check lists missing reviewers;
untracked files count; base fallback; history snapshots and `review_changes_requested`; escalation after two
rounds; `review decide` accept/rework → verdict, ledger, question resolved; finding → experience candidate +
feedback events; doc drift listing.
