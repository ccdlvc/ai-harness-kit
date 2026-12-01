# Decision ledger and experience loop (group A)

Design §4.1–4.2 promise a training-ready decision ledger whose outcomes feed an `experience` collection that
the judge reads as precedents, and an experience store that learns from use. Today the ledger has no
outcomes (`label_outcome` is never called), `context_refs` are always empty, only gate and exit-check
evaluations are recorded, nothing reaches `rag/experience`, merges do not count reuse, and candidates never
expire. Decisions below were taken without a brainstorm round at the user's request (2026-12-02); they follow
the design document.

## 1. Ledger completeness

- MCP judge tools (`judge_rank`, `judge_verify`, `judge_evaluate`, `judge_gate`) and CLI `ahk judge rank|gate`
  append a ledger entry: feature = the active feature, stage = its current stage, kind = the method, text
  redacted with the org's sensitive fields. The MCP tools accept an optional `refs` list stored as
  `context_refs` (references with revisions, never content).
- Exit-check evaluations store `context_refs`: each recorded artifact as `path@<sha256[:12]>` plus the
  stage's intake snapshots.

## 2. Outcomes

- When a feature finishes (its last stage is recorded, i.e. it shipped), its entries still `unknown` are
  labelled, evidence `shipped:<id>@<date>` (+ the latest passing verify result when there is one):
  - an exit-check evaluation with a failing verdict on a stage the user then confirmed → `bad` (the judge
    blocked work that shipped);
  - other evaluations, `rank` and `decision` entries, and human confirmations → `good`;
  - `gate` and `verify` entries stay `unknown` (shipping says nothing about them).
- `ahk ledger label <entry-id> good|bad --evidence <text>` labels by hand.
- `ahk ledger export [--out FILE]` writes labelled entries as JSONL: the phase-2 training data.

## 3. Experience collection and precedents

- Every labelled entry is written as a Markdown record under `rag/experience/decisions/<repo>/` (TOML front
  matter: `id`, `scope = "experience"`, `status = "active"`, `classification = "internal"`, `kind`, `stage`,
  `outcome`; body: task, candidates, choice, reason, outcome evidence). Labelling writes it; `ahk ledger
  index` rebuilds the directory. Retrieval of the `experience` scope finds these records like any other
  document, and the egress floor of the `experience` source applies.
- Precedents: MCP `judge_rank` looks up at most `judge.precedents` (default 3) labelled decisions of kind
  `rank`/`decision` whose task is similar (word overlap ≥ `judge.precedent_similarity`, default 0.2), appends
  them to the task text sent to the judge (`Precedents: [good] chose "X" for "<task>"`), and returns them in
  the result under `precedents`.

## 4. Experience loop

- Merging a promoted candidate into an existing record increments `use_count` and refreshes `last_used`.
- Recall score = similarity × (1 + 0.1 × min(use_count, 10)); the summary shows confidence, the number of
  evidence items and days since last use.
- verify fail → pass: the passing run saves `fix.patch` (diff from the failing run's commit to the working
  tree, capped at 200 KB) and the experience candidate lists it as evidence.
- When a feature finishes, its candidates without valid evidence get `status = "expired"`; harvest no longer
  lists them.
- `ahk memory promote --name a --name b` promotes several candidates in one call (batch approval at harvest).
- When the judge says a candidate contradicts official documentation, promotion adds an owner question to the
  feature ("experience <name> contradicts official knowledge — which one is right?") instead of only refusing.

## Out of scope

Review-finding capture and review signals (group B), incident capture (group E), opening pull requests for
proven experience, fine-tuning itself.

## Tests

Ledger entries from MCP/CLI judge calls with feature, stage, refs and redaction; exit-check refs; labels on
feature finish (overridden → bad, held → good, gate unknown); manual label; export; decision records written
and found by experience-scope search; precedents in `judge_rank`; merge use_count; recall ranking and
summary; fix.patch evidence; candidate expiry; batch promote; contradiction question.
