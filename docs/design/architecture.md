# ai-harness-kit — Architecture

> Status: design draft. Source material for the public README and docs.
> This document must stay organization-neutral: every name, URL, ticket key and
> domain rule below is a placeholder (`example-org`, `PROJ-123`, `tenant-a`).

## 1. Goal

Clone the kit, run one command, and get a spec-driven, test-driven AI workflow in
**any repository** for **any feature**:

```
biz-spec → epic → story → impact → high-level design → technical solution → contract
   ══ gate: open questions resolved, artifacts recorded ══
implementation (RED → GREEN → refactor) → review (code · architecture · security)
   → verification → release / observe
```

Every stage produces an artifact. Every transition is checked. Every decision is
recorded.

## 2. Config layers

Later layers override earlier ones. Only the kit is public.

| Layer | Location | Visibility | Holds |
|---|---|---|---|
| **Kit** | this repo | public | CLI, stage engine, judge interface, knowledge adapters, Claude Code plugin, generic profiles, synthetic examples |
| **Org pack** (optional) | separate private repo | private to an organization | knowledge sources, ticket system, compliance rules, shared conventions, observability, notify channel, extra agents |
| **Project overlay** | `<repo>/.harness/` | committed to the project repo | profile, matrix, layers, roles, invariants |
| **User config** | `~/.ai-harness/config.toml` | the user's machine | org pack location, local paths, judge backend, secret env-var names |

Rules:

- No absolute paths and no secrets in the project overlay or the org pack.
- Secrets come from environment variables or the OS keychain. Config stores only the variable name.
- `.mcp.json` and agent files are **rendered** from config, never hand-edited.
- Without an org pack the kit runs on generic defaults (`org: none`).

Tables merge key by key and lists are replaced, with one exception: `[[stage_overrides]]` accumulate
across every layer (kit, mode preset, stack profiles, org pack, project, user), and overrides of the same
stage merge, later layers winning per key. An org pack can therefore disable a stage while a project
retitles another; a project re-enables a stage with `enabled = true`.

### 2.1 Why an org pack

Some knowledge is true for every repo in an organization but must not be public.
Without an org pack it is either copied into every project overlay (and drifts) or
hard-coded into the kit (which then cannot be open-sourced).

| Group | Example (placeholder) | Consumed by |
|---|---|---|
| Knowledge sources | wiki site, spaces, keywords, sync schedule | knowledge sync, `company` RAG collection |
| Ticket system | tracker type, key pattern `PROJ-\d+`, where acceptance criteria live | `feature-init`, `story` stage |
| Compliance | sensitive fields, redaction rules, "no content in external notifications" | policy hooks, `security-reviewer` |
| Shared conventions | migrations are immutable, log masking, artifact registry | extended profiles |
| Observability | APM site, tag conventions | `release` stage |
| Notify | team channel | notifier |
| Extra agents/skills | domain expert agents, vendor checklists | roles |

`ahk org add <git-url>` registers a pack. A single-repo user can skip it.

## 3. Capability tiers

Missing components reduce features. They never break the workflow.

| Tier | Requires | Enables |
|---|---|---|
| Core | git, python3, Claude Code | stage engine, templates, checkpoints, verify wrapper, agents |
| +Knowledge | Node (local RAG MCP), code graph tool | scoped RAG collections, graph-based impact analysis |
| +Judge | a judge backend | ranking, relevance verification, automatic action gating |
| +Integrations | personal tokens | ticket/wiki sync, APM MCP, notifications |

`ahk doctor` reports the active tier and the judge backend in use.

## 4. Judge

One interface, pluggable backends:

```
rank(task, candidates) · verify(task, chunks) · evaluate(task, checks) · gate(action, intent)
  → { probs, verdict, backend, model }
```

| Backend | When | Notes |
|---|---|---|
| `kev` | local scoring service reachable (`ahk jev up`) | highest quality |
| `llm` | no local service | small LLM as judge, fixed prompt, JSON probabilities |
| `none` | nothing available | gate → ask user · verify → mark `unverified` · rank → user picks |

`judge.backend: auto` picks the first available. Thresholds are per backend
because scores are not on the same scale.

### 4.1 Decision ledger

Every judge call and human decision is appended to a ledger. The schema is
training-ready from day one:

```json
{
  "id": "PROJ-123/technical-solution/001",
  "repo": "example-service", "profile": "spring-gradle",
  "stage": "technical-solution", "kind": "rank|verify|gate|review_finding",
  "state": { "task": "...", "context_refs": ["wiki:1001@v3", "graph:OrderService"] },
  "candidates": ["patch OrderService", "new PricingStrategy"],
  "jev": { "probs": {}, "backend": "kev", "model": "kev-latest" },
  "human": { "choice": "new PricingStrategy", "override": true, "reason": "..." },
  "outcome": { "label": "good|bad|unknown", "evidence": "verify/run-3/result.json", "at": "..." }
}
```

- `context_refs` stores references with revisions, never content, so no sensitive data enters the ledger.
- Phase 1: the ledger is indexed as the `experience` RAG collection; the judge reads precedents as context.
- Phase 2: `kev`-backend records plus human overrides become fine-tuning data.

How outcomes arrive: every judge call the agent or the CLI makes is recorded (the MCP judge tools take
optional `refs`; exit checks reference the artifact revisions they read). When a feature ships, its open
decisions are labelled — a judge verdict a human overrode becomes `bad`, verdicts that held and human calls
become `good`, gates stay `unknown` — and `ahk ledger label` labels by hand. Labelled entries are written
as records under `rag/experience/decisions/<repo>/` and `judge_rank` adds similar labelled decisions to
the task as precedents (`judge.precedents`). `ahk ledger export` emits the labelled entries for phase 2.

### 4.2 Knowledge vs experience

|  | Local RAG — knowledge | Local JEV — experience |
|---|---|---|
| Answers | How does the system work? | How did we handle this before? |
| Sources | docs, wiki, specs | sessions, decisions, review findings, failures |
| Written by | sync, ingestion | capture, consolidation |
| Trust | source and version | evidence and confidence |
| Lifetime | follows the source document | follows usefulness |

`local-jev` is two parts: an **experience store** (records) and the **judge**
(§4), which scores nothing it stores but guards what gets stored. The judge's
main job here is preventing memory pollution.

Memory types and where they live:

| Type | Lives in | New storage? |
|---|---|---|
| Working (task state, pending items, hypotheses) | feature checkpoint | no |
| Decision | decision ledger | no |
| Procedural | skills, after promotion | no |
| Preference | rules / agent instructions, after promotion | no |
| Episodic | experience record | yes |
| Failure | experience record, `type = "failure"` | yes |

Lifecycle — nothing becomes long-term memory automatically:

```
capture   hooks: session stop, review finding, verify failure, user correction
  → candidate   kept in the feature directory, not indexed
  → judge       evidence present? reusable? duplicate? contradicts an official source?
  → verified    evidence attached (passing test, commit, incident link) + user approval
  → indexed     `experience` collection, with confidence and reuse_scope
  → decay       unused for N months, or referenced symbols removed (code graph) → archived
```

Experience record (illustrative):

```toml
id = "exp-0001-token-context-mapping"
type = "failure"                      # episodic | failure
trigger = "token valid locally, rejected by downstream gateway"
symbols = ["AuthForwarder.forward"]   # anchors to code; used for staleness
domain = "authentication"
reuse_scope = "project"               # feature | project | stack | org
confidence = "verified"               # candidate | verified | proven
evidence = ["verify/run-4/result.json", "commit:abc123"]
attempts_failed = ["refresh access token", "increase timeout"]
root_cause = "wrong tenant context mapping before forwarding"
resolution = "validate context keys before forwarding; add contract test"
use_count = 0
last_used = 2026-12-01
supersedes = []
```

Capture sources, preferring events that already carry evidence:

| Source | Automatic | Evidence |
|---|---|---|
| verify fail → pass within a feature | yes | both `result.json` files and the diff between them |
| review finding resolved | yes | finding + fixing commit |
| user overrides a judge decision | yes (ledger) | user's reason |
| post-release incident | semi | APM link |
| session stop: agent summarizes lessons | candidate only | none → expires unless evidence is added |

Pollution guards:

1. **No evidence, no memory.** Candidates without machine-checkable evidence expire when the feature closes.
2. **Judge checks:** reusable beyond this task, specific and actionable, no contradiction with official knowledge (a contradiction becomes an owner question, not a memory).
3. **Merge, don't duplicate:** the three nearest records are compared; the same lesson increments `use_count` and appends evidence.
4. **Batch approval** during the release-stage harvest, one review screen, no interruptions while coding.
5. **Least scope:** default `project`; `stack`/`org` only after the same lesson appears in two or more projects.

Retrieval rules: experience is always labeled with confidence and evidence age
and never overrides official knowledge; records whose anchored symbols are gone
are excluded as stale; use followed by success raises the score, two "wrong"
marks archive it.

Storage: candidate and verified records live in the user's directory
(`~/.ai-harness/experience/<scope>/`). Records that reach `proven` (reused
successfully at least twice) are proposed into `<repo>/docs/experience/` through
a PR, so the team shares only mature experience.

### 4.3 Feedback and promotion

The harness improves from daily work without hand-editing prompts.

**L0 — detecting corrections:**

| Signal | Detection | Confidence |
|---|---|---|
| user rewrites lines the agent wrote, before commit | diff between agent edit and commit on the same file (human rework) | high |
| corrective prompt ("don't use X", "use Y instead") | prompt-submit hook + judge classification | medium |
| review finding, by category | review output | high |
| user overrides a judge decision | ledger | high |
| agent commit reverted | git log | high |

**Classification** (`Judge.rank`): convention / preference → rule candidate;
process → skill candidate; domain fact → knowledge write-back (§5.1); one-off →
dropped. Events of the same class and similar content are clustered and counted.

**Promotion ladder:**

| Step | Condition | Output | Approved by |
|---|---|---|---|
| L0 → L1 memory | evidence + judge (§4.2 pipeline) | experience record | batch approval |
| L1 → L2 skill | same procedure succeeds in ≥ 3 tasks | draft skill | user |
| L1 → L3 rule | same correction ≥ 3 times, or in ≥ 2 projects | diff to project invariants / stack conventions / org pack | user, via PR |
| L3 → L4 guardrail | the rule is machine-checkable | ast-grep / Semgrep / ArchUnit rule with passing and failing fixtures, run in verify | user, via PR |

Implementation: rules live in `.harness/guardrails/<id>.toml` (adopted ones are protected; drafts in
`_proposed/`): a built-in `regex` engine with required good/bad fixtures, or a `command` engine (exit 1 =
violations) for ast-grep, Semgrep or ArchUnit. `ahk verify` runs them as a `guardrails` suite; `harness-ignore:
<id>` suppresses a line and is counted; `ahk guardrail adopt` (gated) refuses broken fixtures and existing
violations unless `--baseline` accepts them (fingerprints in a protected `<id>.baseline` sidecar);
`ahk guardrail report` flags rules that never fire or keep being suppressed, and `retire` (gated) needs a reason.

Example: three corrections from field injection to constructor injection →
L3 rule in the `spring-gradle` conventions → L4 architecture test that fails on
field injection, with fixtures. Enforcement no longer depends on the model
remembering.

**Safety:**

- Protected paths (security policies, mandatory rules, gate list, thresholds): a hook denies agent edits; agents may only file proposals.
- Never weaken automatically: removing a rule, lowering a threshold or disabling a guardrail is always an explicit user action.
- Evaluate before adopting: every rule or skill change runs against the task regression set; a metric regression rejects it.
- Self-cleaning: rules that never fire, or guardrails with repeated false positives, are proposed for removal.

**Review cadence:** project-scope proposals are reviewed in the release-stage
harvest of the feature; stack- and org-scope proposals are collected into a
weekly digest (`ahk feedback review`), which gives time to observe repeats
across projects without slowing features down.

## 5. Knowledge

| Tool | Answers | Stages |
|---|---|---|
| Local RAG | "What do the spec, wiki and docs say?" | biz-spec, story, impact, contract |
| Code graph | "Which symbols, files, variants does this criterion touch?" | impact, technical-solution, review |
| Judge | "Is this relevant? Which option is better? Is this action safe?" | filtering, ranking, gating |

Pipeline: RAG recalls broadly → judge filters precisely → code graph grounds in real code.

Knowledge scopes. The RAG engine filters by path prefix, so each scope is a
directory; metadata lives in each file's frontmatter and is filtered by the
retrieval wrapper.

| Scope | Source of truth | Index directory |
|---|---|---|
| company | wiki, via the org pack | `rag/company/<org>/` |
| project | `<repo>/docs/` | `rag/project/<repo>/` |
| cross-project | contracts in owning repos' `docs/contracts/` + merged code graph | `rag/cross/<org>/` |
| engineering | conventions from the kit (generic) and the org pack | `rag/engineering/` |
| experience | experience store + decision ledger (§4.2) | `rag/experience/` |

```toml
# frontmatter of an indexed document (TOML front matter, +++ delimited)
id = "order-payment-flow"
scope = "company"
domain = "payment"
services = ["order-service", "payment-service"]
source = "confluence"
source_version = 12
last_synced_at = 2026-11-30
status = "active"            # active | deprecated | archived
authority = "official"       # official | proposed
classification = "internal"  # see §11 egress policy
```

The wrapper drops `deprecated`/`archived`, labels `proposed` as unverified, and
flags documents whose `last_synced_at` is older than the scope's freshness limit.

Code intelligence and cross-project relationships come from graphify: the code
AST graph, Markdown sections, and `merge-graphs` across repos; `git log`
co-change adds "files that usually change together". Other code-graph tools are
evaluated only when graphify lacks a specific capability.

Implementation: `ahk knowledge add` writes a page fetched through an MCP server into the company scope with
its source and revision (a newer revision replaces it); `ahk knowledge sync` pulls Confluence pages of the
org pack's `[knowledge.wiki]` spaces and keywords with the user's tokens (trusted-only, host-bound).
`ahk knowledge cross` copies the `docs/contracts/` of the repositories in user config `[cross] repos` into the
cross scope and merges their graphify graphs; discovery context queries the merged graph. Debug, refactor and
review context add co-change pointers for the files the task names. `ahk context prepare --live` adds the
service's recent error logs from the org's `[observability]` APM (Datadog; trusted-only) to debug context,
through the egress guard (`runtime` floor).

### 5.1 Knowledge write-back

RAG is an index, never a write target. Knowledge is written to its **source**,
then re-indexed.

| Collection | Source | Written by | How | Re-indexed when |
|---|---|---|---|---|
| `company` | wiki | business / architecture owner | developer publishes a proposal to **their own page**; owner promotes it | sync schedule, after promotion |
| `project` | `<repo>/docs/` (ADR, contracts, runbooks) | developer | in the same PR as the code | `docs/` checksum changes |
| `experience` | decision ledger | harness | append | every `record` |
| not indexed | `.harness/features/<id>/` | harness | — | only promoted items reach the collections above |

Routing a piece of knowledge:

1. Only true for this feature, or temporary → stays in the feature directory.
2. A decision with an outcome → `experience` (automatic).
3. About this repo's code, design, contract or operations → `project` (`docs/`, in the PR).
4. A business rule, a contract between services, or anything another team relies on → `company` proposal. For cross-service contracts the source of truth is the owning repo's `docs/`; the wiki links to it.
5. Code contradicts the wiki → never edit silently; open a question for the owner.

`Judge.evaluate` may suggest the scope; the user decides.

Signals by stage:

| Stage | Signal | Proposes |
|---|---|---|
| impact | RAG keeps no chunk, but the code implements a rule (knowledge gap) | company |
| impact | code and wiki disagree | question to owner |
| technical-solution | an architectural choice is made | project `docs/adr/` |
| contract | API, event or schema changes | project `docs/contracts/`; company if external consumers exist |
| review | diff changes a symbol that `docs/` mentions (doc drift, via code graph + search) | project; reviewer blocks |
| review | the same finding type recurs in ≥ 3 features | project invariant or org-pack rule |
| release | knowledge harvest (mandatory exit check) | all of the above |
| post-release | an incident linked to the feature | experience + project runbook |

```
ahk knowledge harvest PROJ-123
 → knowledge-delta.md (each item: scope, target, source)
 → project items: written to the working tree, shipped with the PR
 → company items: redacted per org compliance, then published as a child page of
   the user's own proposal page (knowledge.publish.parent_page in user config),
   title "[harness] PROJ-123 — <topic>", labels harness-proposed + ticket key;
   the page id is stored so re-runs update the same page
 → owner gets the link (notify / mention) and promotes it into the team space
 → release records only when every item is done or marked "skip: <reason>"
```

Publishing under the user's own page keeps team spaces free of noise. Proposed
pages are indexed with `status = "proposed"`: retrieval shows them as
unverified, and they never count as a source for acceptance criteria. After
promotion, the official page replaces them.

### 5.2 Context router

The router decides **which** sources to read and **when**, from three inputs:

```
stage (from the checkpoint) × task type × signals (prompt or tool output)
```

- Task type follows from the stage (impact → discovery, review → review). Outside a feature, the judge classifies the prompt (`rank` over implement / debug / discovery / refactor / review / docs); with backend `none` the user is asked once.
- Signals: stack trace or failing test → debug sources; a symbol known to the code graph → graph lookup; a tracker or wiki link → intake; a diff → review.

Recipes live in `context.toml` (profiles and org packs override). Starting
budget shares, to be tuned by evaluation:

| Task type | Preferred sources | Rules / RAG / code / experience / reserve (%) |
|---|---|---|
| implement | project docs, code graph, invariants, engineering | 20 / 15 / 40 / 5 / 20 |
| debug | failure experience, code graph, runtime, git co-change | 15 / 5 / 30 / 30 / 20 |
| discovery | company, cross-project, ADR, merged graph | 10 / 50 / 15 / 5 / 20 |
| refactor | code graph (blast radius), invariants, tests | 20 / 5 / 50 / 5 / 20 |
| review | diff, conventions, decision ledger, invariants | 20 / 10 / 40 / 10 / 20 |
| docs | company, project docs, source code | 10 / 45 / 25 / 0 / 20 |

Default assembled budget: 8k tokens, estimated as characters / 4 (no tokenizer
dependency). This is the harness-assembled context, not the model's window.

Progressive disclosure:

| Tier | When | Content | Size |
|---|---|---|---|
| L0 | session start hook | rules digest, active feature, stage, next action | ≤ 1.5k |
| L1 pointers | stage/task start, or a detected signal | top-N per source as id + one-line summary + score + provenance, no bodies | within budget |
| L2 expand | agent pulls | `context expand <id>`: RAG chunk, graph section, full experience record | on demand |

Per-prompt injection is **signal-driven only**: the prompt-submit and post-tool
hooks add L1 pointers (≤ 300 tokens) when they see a stack trace, a failing
test, a known symbol or a ticket link. No signal, no injection.

Assembly pipeline:

```
route → retrieve in parallel (RAG scopes · code graph · experience · runtime)
      → filter (status · egress classification · stale symbols)
      → judge verify ≥ threshold → merge same-source items → rank → fit budget
      → context pack with provenance + log of what was injected and what was expanded
```

The log feeds evaluation: retrieval precision ≈ items expanded or used / items
injected. Sources that are injected but never used lose budget share.

Exposed MCP tools are kept minimal: `context_prepare`, `context_expand`,
`knowledge_search`, `memory_recall`. Code intelligence goes through the graphify
CLI. Runtime and gate tools are enabled only for task types that need them.

## 6. Roles and layers

**Layers** own code paths (who writes code). **Roles** own stages (who produces or
judges an artifact).

| Role | Stages | Triggered | Output |
|---|---|---|---|
| `analyst` | biz-spec, epic, story | only in `author` intake mode (see §6.1) | SDD artifacts, acceptance criteria IDs |
| `architect` | impact, hld, technical-solution, contract | always (one combined file for small features) | design artifacts, ledger decisions |
| `<layer>-engineer` | implementation | per touched layer | code + tests, RED → GREEN evidence |
| `code-reviewer` | review | always | findings JSON, verdict |
| `architecture-reviewer` | review | diff touches contract, boundary, migration, dependency | check against hld/contract, verdict |
| `security-reviewer` | contract, review | diff touches auth, input boundary, sensitive data/logs, secrets, queries, external calls, dependencies; always when the org pack marks the domain sensitive | OWASP + org compliance findings, verdict |
| `qa-verifier` | verification | always | gate run, verdict |

Reviewers run in parallel on the same diff. Verification starts only when all
active reviewers approve. `changes_requested` routes findings to the owning
engineer; after two rounds the user decides.

Implementation: the diff is everything changed since the feature's base commit (recorded at
`feature-init`), new files included. `[review.triggers]` names path globs (contract, migration, dependency,
auth, secrets, payment) and `[roles.<reviewer>] trigger` picks them; the security reviewer's triggers are
trusted-only, and org sensitive fields in the added text or `compliance.sensitive_domain` call it too.
When the repository has a graphify graph, a trigger also fires for a path one code link (call, import, use,
reference, inheritance) from a changed file: a helper that auth code calls brings the security reviewer even
though its own path says nothing. The graph is a repository file, so it can only add reviewers.
`ahk review status` shows who is required and why, rounds and possible doc drift (docs that mention a changed
file but were not changed). Every verdict change is snapshotted under `review/history/`; the second round of
`changes_requested` opens a question for the user, answered with `ahk review decide` (a ledger decision).
A finding fixed between `changes_requested` and `approve` becomes an experience candidate and feedback events.

### 6.1 Intake: upstream stages are owned outside the developer

The kit serves developers. Business spec, epic and story are written by product
or business analysts in their own tools. By default the developer **imports**
them instead of authoring them.

| Mode | Default | What happens |
|---|---|---|
| `import` | yes | developer pastes links; the kit fetches, snapshots and normalizes them |
| `author` | no | `analyst` role drafts the artifacts (teams without a PO/BA, side projects) |
| `paste` | fallback | no adapter or token: content comes from stdin/clipboard/file |

```
ahk feature-init PROJ-123 \
  --from https://example.atlassian.net/browse/PROJ-123 \
  --from https://example.atlassian.net/wiki/spaces/ENG/pages/1001
```

1. **Fetch** through an adapter (`jira`, `confluence`, `github-issue`, `url`, `file`), via MCP or API token.
2. **Snapshot** raw content with its revision (issue `updated`, page `version`) into `intake/`.
3. **Normalize** into `biz-spec.md` / `epic.md` / `story.md`, marked read-only, each line traceable to its source.
4. **Intake checks** from the developer's view: acceptance criteria present, IDs assigned, each one testable, scope stated.
5. Findings become **questions for the owner** (`owner: product`), not edits by the developer. A question blocks only the stages it `affects`; the developer may continue with an explicit, recorded assumption.

`ahk intake refresh <id>` re-fetches. A changed revision marks the intake
stages and every downstream stage `stale`.

## 7. `ahk init`

```
ahk init [--profile auto] [--dry-run]
 1. detect    build files → profile; no match → ask
 2. scaffold  profile skeleton: harness.toml with TODOs, agent templates
 3. propose   Claude scans the repo (code graph if present) and drafts layers,
              suites, invariants, matrix → .harness/_proposal/ (not applied)
 4. review    diff proposal vs current; accept / edit / drop per item
 5. render    harness.toml + invariants.md → agents, AGENTS.md block
              (markers harness:begin/end), .mcp.json from user config
 6. doctor    report tier
```

Step 3 is generative; step 5 is deterministic. Re-running `render` always yields
the same files, so editing `harness.toml` is the primary way to adjust.

All config files are TOML so the CLI runs on the Python 3.11+ standard library
(`tomllib`) with zero dependencies.

### 7.0 New projects and modes

`mode = "company" | "indie"` in `harness.toml` (default `company`). The indie preset
(`core/modes/indie.toml`) is a layer right above the kit defaults: lean stages (story with an approach
section → TDD → code review → verify → ship), small features, no stack reviewers. On an empty repository,
`ahk init --mode indie` starts from an idea (lean canvas, `.harness/idea.md`) and a goal with milestones
(`.harness/goal.toml`, validated by `ahk plan check`, tracked by `ahk plan status` with velocity and
scope-cut advice, pinned in the session digest); `ahk init --mode company --spec <src>` starts from the
business spec. Both then choose a stack: profiles say when to pick them (`[choose]`), the skill asks what is
open and writes `.harness/stack.toml`, `ahk stack check` validates it against the org tech radar
(`stack_radar`, trusted-only), and `ahk init --accept-stack` writes the ADR, a greenfield proposal and a
ledger decision and prints the bootstrap command, which the `bootstrap` gate makes the agent ask before
running. Spec: `docs/superpowers/specs/2026-12-02-greenfield-modes-design.md`.

### 7.1 `.harness/harness.toml` boilerplate

```toml
version = 1
profile = "spring-gradle"
org = "none"                       # or the name of a registered org pack
extends = ["stack/spring-gradle"]  # + "org/example-org" when an org pack is used;
                                   # later layers override earlier ones
invariants_file = ".harness/invariants.md"

[matrix]                           # generic variants: tenant / region / brand
tenant = ["tenant-a", "tenant-b"]

[layers.api]
paths = ["**/controller/**", "**/dto/**"]
[layers.domain]
paths = ["**/service/**"]
[layers.infra]
paths = ["**/infra/**", "**/config/**", "src/main/resources/**"]
[layers.test]
paths = ["src/test/**/component/**", "src/test/resources/features/**"]

[roles.architecture-reviewer]
trigger = ["contract", "migration", "new-boundary"]

[verify]
suites = ["build", "unit", "component:${matrix.tenant}"]
coverage_min = 0.8

[knowledge]
docs = ["docs/"]
```

### 7.2 `org.toml` boilerplate (lives in the private org pack)

```toml
version = 1
name = "example-org"
profiles = ["profiles/example-spring-gradle"]

[ticket]
system = "jira"
pattern = 'PROJ-\d+'

[knowledge.wiki]
type = "confluence"
site = "https://example.atlassian.net"
spaces = ["ENG"]
keywords = ["payments"]

[compliance]
sensitive_domain = true
sensitive_fields_file = "compliance/sensitive-fields.md"
external_notify = "metadata-only"

[observability]
apm = "datadog"
site = "datadoghq.com"

[notify]
type = "slack"
webhook_env = "AHK_SLACK_WEBHOOK"
```

### 7.3 Installation and optional components

The CLI is stdlib-only. Optional components install on demand and are pinned for
reproducibility.

```bash
git clone https://github.com/<owner>/ai-harness-kit ~/ai-harness-kit
~/ai-harness-kit/install.sh                 # CLI + Claude Code plugin + graphify + user config + doctor
~/ai-harness-kit/install.sh --with rag,kev  # same, plus optional components
ahk install rag | kev | graph           # add a component later
ahk doctor
```

| Component | Requires | `ahk install <x>` does | Runtime |
|---|---|---|---|
| `rag` ([mcp-local-rag](https://www.npmjs.com/package/mcp-local-rag)) | Node ≥ 18 | install a pinned version, pre-fetch the embedding model to `~/.ai-harness/cache/models`, create `~/.ai-harness/rag/`, render `.mcp.json` entries | stdio MCP, started by the agent |
| `kev` ([jaredpalmer/kev](https://github.com/jaredpalmer/kev), Apache-2.0) | uv, Python 3.12–3.13; Apple Silicon (MLX) or CUDA GPU | clone at a pinned tag into `~/.ai-harness/kev`, `uv sync --extra serve`, pick model size from RAM/GPU, verify weight checksums | `ahk jev up\|down\|status` → HTTP `127.0.0.1:8009` |
| `graph` ([graphify](https://github.com/Graphify-Labs/graphify), PyPI `graphifyy`) — **installed by default** | Python, uv | `uv tool install graphifyy==<pinned>`, `graphify install --platform claude` (or the user's agent), build the first index of the repo on `ahk init` | CLI (`query`, `explain`, `path`, `section`, `merge-graphs`) + post-edit `graphify update .` hook |

Graphify is the default index and search tool for code **and** documents: it
builds an AST graph of the code, links Markdown sections, and `merge-graphs`
joins several repos into one cross-repo graph. It is the engine behind code
intelligence (§5) and the cross-project graph.

Kev model choice (from the Kev model cards): `kev-0.8b` for any Apple Silicon or
4 GB GPU, `kev-4b` for a 32 GB Mac or L40S/H100 (recommended default), larger sizes
for bigger hardware. Weights are pinned to a release tag (`@v1.0`) and downloaded
from the model hub on first run.

Instead of running Kev locally, a user may point `judge.kev.url` at any endpoint
speaking the same System One API (a shared team server or the hosted service).
Kev's own fine-tuning loop is the path for phase 2 of the decision ledger (§4.1).

## 8. Stage engine

The workflow is data (`core/stages.toml`), not code. Profiles and org packs add,
remove or adjust stages without touching the engine.

```toml
[[stages]]
id = "story"
intake = true                          # import by default (§6.1)
after = ["epic"]
template = "story.md"
path = "{{feature_dir}}/story.md"
required_sections = ["Stories", "Acceptance Criteria", "Examples", "Open Questions"]
blocking_questions = true
exit.checks = ["ac_ids_unique", "every_ac_has_example"]
exit.judge = ["Is every acceptance criterion testable?"]
retrieval.rag = { collections = ["company", "project"], top = 8 }
retrieval.graph = false

[[stages]]
id = "implementation"
roles = ["layer-engineers"]
after = ["contract"]
gate_before = true
evidence = ["red_output", "green_output"]
exit.checks = ["red_before_green", "tests_added_for_each_ac"]

[[stages]]
id = "review"
roles = ["code-reviewer", "architecture-reviewer?", "security-reviewer?"]   # ? = by trigger
exit.checks = ["all_active_reviewers_approve"]
```

Default stages: `biz-spec → epic → story → impact → hld → technical-solution →
contract → implementation → review → verification → release`.

- **Size:** `small` (one layer, no contract change) keeps one `feature.md` with a section per stage; `standard` uses one file per stage. Size can be raised mid-feature, never lowered.
- **Checkpoint:** `record` stores checksums of the artifact and pinned sources (files, wiki revisions). A changed pin marks that stage and all later stages `stale`.
- **Questions:** structured (`id, text, owner, affects, status`). An open question blocks `record` only for the stages it affects.
- **Judge exit checks with backend `none`:** ask the user; never skip.
- **Storage:** `<repo>/.harness/features/<id>/`, git-ignored by default; `[features] commit = true` in `harness.toml` opts in.
- **Events:** every record and transition appends to `events.jsonl` for notifiers.

```
feature-init <id> [--size] [--from <url>]…   status · resume · intake refresh
context <id> --stage S [--live]               record <id> --stage S --artifact …
check <id> --before S                         verify <id> [--profile]
question add|resolve <id> …
```

## 9. Delivery

### 9.1 Adopting the kit in a repo that already has a hand-made harness

1. Move organization-wide content into a private org pack.
2. Run `ahk init --dry-run`; compare the rendered agents and invariants with the existing harness files.
3. Import an in-flight feature checkpoint into `.harness/features/`.
4. Keep the old harness until a replay of a completed feature through the kit gives equivalent results, then remove it (through the action gate).

### 9.2 Testing the kit

- Unit tests with stdlib `unittest`; no test dependencies.
- `examples/sample-service`: a synthetic repo with golden feature `PROJ-1`, replayed to check stage transitions, stale propagation, blocking questions, and gating with the `none` and a fake judge backend.
- Judge backends are tested against a fake HTTP server speaking the System One API.
- CI (GitHub Actions): unit tests, gitleaks, parse every TOML file.

### 9.3 Error handling

One rule everywhere: degrade, never pass silently. A missing component lowers
the tier; an unreachable judge falls back to asking the user; a failed intake
fetch falls back to paste mode; verification distinguishes `blocked` from `fail`.

### 9.4 Sub-projects and MVP

| # | Sub-project | Depends on |
|---|---|---|
| 1 | Core kit | — |
| 2 | Knowledge (collections, wiki/tracker adapters, context router, write-back) | 1 |
| 3 | Judge (interface, kev/llm/none, ledger) | 1 |
| 4 | Notify and observability | 1 |
| 5 | Feedback and eval | 2, 3 |

Order: 1 → 3 → 2 → 4 → 5. Sub-project 1 ships with the judge interface wired to
the `none` backend, so it is usable on its own.

| MVP of sub-project 1 | Later |
|---|---|
| CLI: `init`, `doctor`, `feature-init` (`--from`, paste), `status`, `resume`, `record`, `check`, `context` (offline), `verify`, `question` | `context --live`, full adapters, harvest publishing (2) |
| default `stages.toml` + templates | kev/llm backends, ledger (3) |
| `spring-gradle` profile | notify (4), eval (5) |
| plugin: `sdd-harness` skill, 7 role agents, gate and layer-scope hooks | |
| `install.sh` + installers for `rag`, `kev`, `graph` | |
| sample service + golden feature + CI | |

## 10. Repository layout

```
ai-harness-kit/
├─ install.sh · README.md · LICENSE
├─ cli/harness.py
├─ core/
│  ├─ stages.toml
│  ├─ templates/<stage>.md
│  ├─ judge/ (interface, kev, llm, none) · mcp/jev_mcp.py
│  └─ knowledge/
├─ plugin/            # Claude Code plugin: skills · agents · hooks · commands
├─ profiles/spring-gradle/ (profile.toml, verify.sh, agents/*.md.tmpl, conventions.md)
├─ examples/sample-service/ + golden/   # synthetic only
└─ tests/
```

## 11. Open-source hygiene

- Only synthetic examples ship. No real tickets, specs, service names, hosts or domain rules.
- Organization content lives in the org pack; personal content in user config; feature work in the project repo.
- CI runs a secret and sensitive-data scan (e.g. gitleaks) on every push.
- Vendored third-party skills keep their license and attribution.

### 11.1 Data egress

"Local RAG" does not mean data stays local: retrieved context goes into the
model provider's request. The org pack declares a `classification` per scope and
an allowlist of which classifications may be sent to which model provider. The
context assembler drops (and logs) anything not allowed. Production tools are
read-only by default; secrets are filtered before any context leaves the machine.
Every exit point (context pack, expand, session-start digest, MCP search and recall, CLI search and
recall) goes through one guard (`aiharness/egress.py`). An item's classes are the trusted floor for its
scope or source (`knowledge.classification`, from kit, stack, org pack or user config only) plus the
document's own `classification`, which can raise the floor but never lower it. Scopes come from where
the file really lives (symlinks resolved): the project scope is the repository itself, the others are
directories under the harness home, and a file in several gets every floor. `knowledge.docs` and
`invariants_file` come from the untrusted project config, so paths outside the repository are ignored.
Unknown or empty classes are withheld. A withheld item appears as a `[withheld: <class>]` placeholder with
a random id, so the agent can ask the user; the local log keeps the real id. A judge is an egress too:
`judge.get()` wraps every `llm` judge (a loopback URL may be a gateway) and any non-loopback `kev`, so
every string is redacted and checked against the judge's own `provider` in `[egress]`; classified items it
may not receive stay on this machine unjudged. A loopback `kev` connects directly, never through a proxy.

## 12. Logical modules and runtime

| Module | Role | Implemented by | Sub-project |
|---|---|---|---|
| local-harness | orchestrates everything | CLI + plugin + stage engine | 1 |
| local-task | what the agent is doing | feature checkpoint | 1 |
| local-skills | how to do the work | layered skills (kit → stack → org → project, later overrides earlier), rendered | 1 |
| local-code / local-graph | code and relationships | graphify (+ merge-graphs, git co-change) | 1 install, 2 cross-repo |
| local-rag | what the AI knows | mcp-local-rag + scope directories + frontmatter | 2 |
| local-context | what the task needs now | context router: stage × task type, budget, progressive disclosure | 2 |
| local-jev | what the AI has learned | experience store + judge | 3 |
| local-runtime | how the system behaves | read-only adapters (APM, OTel, logs) | 4 |
| local-feedback | what to improve | promotion L0 → L4 | 5 |
| local-eval | is it actually better | telemetry + task regression set | 5 |

These are logical modules, not processes or repos. **Runtime decision:** a
stdlib Python CLI with no daemon. MCP servers run over stdio and are started by
the agent; background work runs from hooks (`graphify update` after edits, sync
on demand). A daemon is reconsidered only when measurements show a need for a
file watcher or continuous multi-repo indexing.

### 11.2 Trusted configuration keys

A cloned repository is untrusted input. Keys that decide where data and credentials go — judge endpoints
and key variables, wiki/tracker settings, notification targets, egress policy, protected paths, gate
patterns, compliance — are read only from trusted layers (kit, stack profiles, org pack, user config),
never from `.harness/harness.toml`. Credentials are sent only over https to the host named in the user's
base-URL variable, and are dropped on cross-host redirects. Commands, prompts and queries are redacted
before they are written to the ledger or logs.
