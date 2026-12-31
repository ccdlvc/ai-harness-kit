# ai-harness-kit

A clone-and-run harness that makes coding agents follow **spec-driven, test-driven** delivery in any
repository, for any feature:

```
biz-spec → epic → story → impact → hld → technical-solution → contract
   ══ gate: upstream recorded, nothing stale, no blocking question ══
implementation (RED → GREEN → refactor) → review (code · architecture · security) → verification → release
```

Every stage produces an artifact, every transition is checked, every decision is recorded. The CLI holds
the state; the agent (Claude Code, or any agent that reads `AGENTS.md`) does the thinking.

- **Zero runtime dependencies** — Python ≥ 3.11 standard library, git.
- **Degrades, never breaks** — missing components lower the tier; an unavailable judge means "ask the human".
- **Organization-neutral** — company specifics live in a private *org pack*, not in this repository.

## How it works

The agent writes the code; the harness decides what it sees, what it may run, and what counts as done.

```mermaid
flowchart LR
  subgraph In["What you already have"]
    T["Tracker and wiki<br/>Jira · Confluence · GitHub"]
    C["Your repository<br/>code graph · tests"]
    K["Knowledge and experience<br/>company · project · lessons"]
  end
  subgraph Kit["ai-harness-kit (local CLI: ahk)"]
    I["Intake<br/>snapshots + revisions"]
    S["Stage engine<br/>artifacts · exit checks · checkpoints"]
    R["Context router<br/>primer · pointers · bodies"]
    G["Hooks + decision gate<br/>policy · judge"]
    V["Proof<br/>verify · red/green · mutation · claims"]
    L[("Ledger + events")]
  end
  A["Coding agent<br/>Claude Code or any AGENTS.md agent"]
  H(("You"))
  M["ahk monitor"]
  T --> I --> S
  C --> R
  K --> R
  S -- "next action" --> A
  R -- "budgeted context" --> A
  A -- "every command" --> G
  G -- "ask / block" --> H
  A -- "artifacts + code" --> V --> S
  G --> L
  V --> L
  H -- "decisions" --> L
  L -- "lessons, rule proposals" --> K
  L --> M
```

**One feature, end to end.** Specs are imported, never invented; nothing is built on a stale or open
question; nothing ships on an agent's word.

```mermaid
flowchart LR
  subgraph Spec["Spec (imported)"]
    direction TB
    bs[biz-spec] --> ep[epic] --> st[story]
  end
  subgraph Design
    direction TB
    im[impact] --> hl[hld] --> ts[technical-solution] --> ct[contract]
  end
  gate{{"gate<br/>upstream recorded<br/>nothing stale<br/>no blocking question"}}
  subgraph Build
    direction TB
    impl["implementation<br/>spec-first tests: RED → GREEN"] --> rv["review<br/>code · architecture · security"] --> vf["verification<br/>signed evidence"] --> rl[release]
  end
  Spec --> Design --> gate --> Build
  src(["source revision changed"]) -.->|"stage + everything after it goes stale"| Design
  rl -.->|"harvest lessons"| K[("knowledge")]
```

**Every risky command passes a gate**, and every decision lands in a training-ready ledger:

```mermaid
sequenceDiagram
  participant A as Agent
  participant H as ahk hook
  participant J as Judge (policy · kev · llm · none)
  participant P as You
  participant L as Ledger
  A->>H: git push --force …
  H->>J: gate(command, intent)
  J-->>H: allow · ask_user · block
  H->>L: record the decision
  alt allow
    H-->>A: proceeds (normal permissions still apply)
  else ask_user
    H-->>P: asks you
  else block
    H-->>A: denied, with the reason
  end
```

**Context costs tokens, so it comes in tiers.** The agent gets pointers, not documents, and opens only what
it needs; what it opens teaches the router which sources to favour.

```mermaid
flowchart LR
  q["task · stage · signals<br/>(stack trace, failing test, symbol, ticket)"] --> r[context router]
  r --> L0["L0 primer<br/>session start, ≤ 1.5K tokens"]
  r --> L1["L1 pointers<br/>~60 tokens each, within a budget"]
  L1 -- "agent expands one" --> L2["L2 body<br/>ahk context expand &lt;id&gt;"]
  L2 -.->|"expansions tune source shares"| r
```

`ahk monitor` shows what this saves: tokens kept out of context, how often the gate stopped for a person,
and harness projects against projects without the kit.

## Quick start

```bash
git clone https://github.com/<owner>/ai-harness-kit ~/ai-harness-kit
~/ai-harness-kit/install.sh                  # CLI, Claude Code plugin, graphify, user config, doctor
~/ai-harness-kit/install.sh --with rag,kev   # optional: local RAG and the local Kev judge

cd ~/code/my-service
ahk init            # detect stack → draft .harness/_proposal/ → review → ahk init --accept
ahk feature-init PROJ-123 --title "Receipt total" \
  --from https://example.atlassian.net/browse/PROJ-123 \
  --from https://example.atlassian.net/wiki/spaces/ENG/pages/1001
ahk status          # stage table, open questions, next action (--json: the same as one object)
```

Minimal core path, with nothing optional (no graphify, RAG, kev, tokens or network), in a copy of
`examples/sample-service`; CI runs the same commands on Linux and macOS (`tests/smoke.sh`):

```bash
~/ai-harness-kit/install.sh --no-graph   # the CLI, the user config, the plugin when Claude Code is installed
ahk --version
cp -R ~/ai-harness-kit/examples/sample-service /tmp/sample && cd /tmp/sample
git init -q . && git add -A && git commit -qm sample
ahk init --profile python --yes          # set the harness up without questions
ahk doctor --offline                     # ✔ ok · ✖ broken · ! needs attention · ○ optional, off · – not checked
ahk render --dry-run                     # what a render would write; writes nothing
```

`ahk doctor` names what to run on every line that is not ok and exits 1 only when a requirement is broken
(git, Python, a configuration that does not load). `ahk doctor --json` prints the same report as one JSON
object (`schema_version`, `tier`, `judge_backend`, `offline`, `summary`, `checks` with `status`, `detail`,
`action`); `--offline` skips the one network call, the probe of the local kev server.

In Claude Code: `/feature PROJ-123 <links>` runs the whole flow with the `sdd-harness` skill.

No spec, or one too vague to build from: `/ai-harness:brainstorm [ID] <the change>` walks the change request
through with you, one question at a time and grounded in the code. Nothing is implemented until you confirm
the change; then it is recorded as the feature's biz-spec, epic and story (rules you decided are marked as
yours, rules that belong to product become open questions) and the same flow continues from the impact stage.

New project, no code yet:

```bash
ahk init --mode indie                          # idea (lean canvas) → goal + milestones → stack → lean harness
ahk init --mode company --org <pack> --spec <link|file>   # business spec → stack inside the org tech radar
ahk plan check · ahk plan status                # indie: plan validation, progress toward the goal
ahk stack catalog · ahk stack check · ahk init --accept-stack   # choose the stack, ADR, proposal, bootstrap
```

The `harness-init` skill runs this as a conversation: it brainstorms the idea one question at a time, asks
what the spec leaves open, recommends a stack with alternatives, and lets you decide.

## Concepts

| Concept | What it is |
|---|---|
| **Modes** | `company` (default): full SDD, all stages, sizes small or standard. `indie`: one person shipping toward a goal — lean stages (story with approach → TDD → code review → verify → ship), goal and milestones in `.harness/goal.toml`, progress with a Monte Carlo forecast over real throughput (on-time probability, 85% date) and scope-cut advice. |
| **Stages** | The workflow as data (`core/stages.toml`): artifact, required sections, exit checks, judge checks, retrieval scopes. Override per project with `[[stage_overrides]]`. |
| **Intake** | Business spec, epic and story are *imported* from tracker/wiki links (Jira, Confluence, GitHub, URL, file, paste), snapshotted with their revision. Inside Claude Code the agent fetches through an MCP server already connected (Atlassian, GitHub) and hands the text over with `--paste STAGE --source URL --revision R`; the CLI adapters and their `AHK_TRACKER_*` / `AHK_WIKI_*` tokens are only needed outside Claude or for unattended `--refresh`. A changed revision makes the stage and everything after it stale. |
| **Checkpoint** | `ahk record` stores checksums of artifacts and pinned sources; changed pins mark the stage and its downstream stages stale. Open questions block only the stages they affect. |
| **Roles** | analyst (author mode only), architect, layer engineers (rendered per repo), code-, architecture-, security-reviewer, qa-verifier. |
| **Judge** | One interface (`rank`, `verify`, `evaluate`, `gate`) with backends `kev` (local calibrated model), `llm` (small model as judge) and `none` (the user decides). Every call goes to a training-ready decision ledger. |
| **Knowledge** | Scopes `company`, `project`, `cross`, `engineering`, `experience` as directories; metadata in front matter; search via mcp-local-rag or a built-in keyword engine; status, egress and freshness filters. |
| **Context router** | Stage × task type × signals → a budgeted pack of pointers (L1); bodies on demand (L2); a short session primer (L0). Sources are interleaved by rank and near-duplicates dropped; each source's share drifts toward what the agent actually expands (`ahk eval report`). Hooks inject pointers only when a signal appears (stack trace, failing test, known symbol, ticket link). |
| **Experience** | Evidence-backed lessons (failures, fixes) with pollution guards: no evidence → no memory, judge checks, dedupe, least scope, decay. Proven lessons are proposed to the team via PR. |
| **Feedback** | Corrections (including human rework of agent code) are clustered into rule, skill and guardrail proposals. Agents propose; people decide. |
| **Hooks** | Gate risky commands, protect policy files, keep engineers inside their layer, refresh the code graph, notify. |

## Configuration layers

| Layer | Where | Holds |
|---|---|---|
| Kit | this repository | engine, defaults, generic profiles (`generic`, `python`, `node-ts`, `spring-gradle`), plugin |
| Org pack (optional, private) | its own repository, `ahk org add <git-url> --name <org>` | wiki/tracker, compliance, egress policy, notification, extra profiles — see `examples/org-pack/` |
| Project | `<repo>/.harness/harness.toml` (committed) | profile, `extends`, layers, matrix, verify suites, stage overrides |
| User | `~/.ai-harness/config.toml` | org packs, `[override.*]` (judge backend, proposal page, notify) — env var *names* only, never secrets |

```toml
# .harness/harness.toml
version = 1
profile = "spring-gradle"
org = "none"
extends = ["stack/spring-gradle"]

[matrix]
tenant = ["tenant-a", "tenant-b"]

[layers.api]
paths = ["**/controller/**", "**/dto/**"]

[verify]
suites = ["build", "check", "component:${matrix.tenant}"]
[verify.commands]
component = "./gradlew cucumber -Ptenant=${tenant}"
```

Generated files (`.claude/agents/*-engineer.md`, the `AGENTS.md` block, `.mcp.json`, `.gitignore` entries)
are rendered from config: edit `harness.toml`, then `ahk render`.
An existing agent file without the "generated by ai-harness-kit" marker is kept, never overwritten.
To keep the whole harness out of the team's history, set `[render] local_only = true`: ignore
entries then go to `.git/info/exclude` instead of `.gitignore`.

## Commands

```
ahk init [--profile P] [--mode indie|company] [--org N] [--spec SRC] [--yes] | --accept [--force] | --accept-stack
ahk render [--dry-run]     ahk doctor [--json] [--offline]     ahk plan check|status     ahk stack catalog [--json] | check
ahk feature-init <ID> [--size small] [--from URL]…    ahk status|resume [ID] [--json]    ahk use <ID>
ahk intake [ID] --from URL | --paste STAGE [--source URL --revision R] | --refresh
ahk artifact <ID> <stage>    ahk record [ID] [--stage S] [--confirm]    ahk check [ID] --before S
ahk question add|resolve|assume [ID] --text … [--owner …] [--affects a,b] [--qid Q1]
ahk context prepare "<task>" [--stage S] [--task-type T] [--live] | expand <item> [--pack P] | l0   # each pack has an id
ahk knowledge search "<q>" [--scope …] | link | harvest [ID] | publish [ID]
ahk knowledge index                      # local RAG only: (re)index every scope now; searches keep the index current on their own
                                         # within [knowledge] query_budget_seconds (10), else the keyword engine answers and says why
ahk knowledge add --source URL --revision R [--title T] < page.md | sync | cross   # company wiki, sibling repos
ahk memory capture|promote|recall|mark|decay|propose …     # promote: several --name at once
ahk ledger label <entry> good|bad --evidence … | export [--out F] | index
ahk review status [ID] | decide <ID> <role> accept|rework --reason …   # required reviewers, rounds, doc drift
ahk guardrail check [ID] | new <id> [--from PID] | adopt <id> [--baseline] | retire <id> --reason … | report
ahk feedback review [--scope …] | decide <pid> accept|reject | scan-rework
ahk verify [ID] [--suite …]      # exit 0 pass · 1 fail · 2 blocked
ahk install rag|kev|graph [--dry-run]    ahk jev up|down|status    ahk org add <src> --name N
ahk notify flush|test    ahk judge gate|rank … | calibrate [--backend kev|llm]   # thresholds vs labelled outcomes
ahk tests audit | prove | properties | mutate | check [ID] [--accept ID --reason …]   ahk claims [ID]
ahk eval report | run | baseline | capture <ID> [--head REV] | replay [--case ID] [--trials N] [--keep] [--baseline]
ahk eval ab [--case ID] [--trials N] [--keep]   # the same cases with the kit and without it
ahk eval retrieval [--baseline] [--runs N] | mine   # measure kit changes: see “Evaluating kit changes”
ahk hook <event>    ahk mcp    ahk monitor [--port N] [--no-open] [--html FILE] [--support]
ahk board                        # this repository in one terminal screen, for a person: needs a terminal, exit 2 without one
ahk skills search <q> | add <source>/<skill> [--layer L] | adopt <skill> [--accept ID] | status | verify [--upstream] | update | retire
```

## Updating

```bash
ahk update --check      # how far the kit's checkout is behind its remote (remembered for `ahk doctor`)
ahk update              # fast-forward, refresh the Claude Code plugin, then `ahk render` in your repos
ahk update --plugin     # only the plugin step: no fetch, no Git change
ahk --version
```

`ahk update` reports the checkout and the plugin on separate lines. When the checkout was updated but the
plugin step failed (`plugin: failed (...)`, exit 1), the outcome is remembered: the next `ahk update` runs the
plugin step again, `ahk doctor` shows it, and `ahk update --plugin` retries it alone. Restart Claude Code
after `plugin: refreshed`.

The session-start hook checks in the background at most once a day and the session digest says when an
update is available. User config (`~/.ai-harness/config.toml`):

```toml
[update]
check = true    # false: never contact the remote
auto = false    # true: apply fast-forward updates in the background
```

Maintainers: Dependabot proposes GitHub Actions updates; the weekly `components` workflow proposes bumps
of the pinned optional components (`ahk versions check`, releases at least 7 days old); CI fails when
`plugin/` changes without a new version in `plugin/.claude-plugin/plugin.json`.

## Proof over claims

Gates rest on what the harness ran and saw, never on what an agent wrote:

```bash
ahk tests check PROJ-123     # audit, red/green proof, properties, mutation testing — signed evidence
ahk claims PROJ-123          # every file, line and quote that verdicts and artifacts cite must exist
```

**Spec-first tests, generated.** Each kind of test catches a blind spot of AI-written code, and each case has
an id in the spec: `AC-n` in the story (with `AC-n: <input> → <expected>` under Examples), `EDGE-n`
(boundary and negative cases) and `CT-n` (contract and integration checks) in the contract, `PROP-n` /
`INV-n` anywhere in the design — as list items or as rows of a markdown table. When `ahk record` moves a
feature into implementation, the harness writes a failing skeleton for every id no test names yet, without
any command: one file per kind (acceptance, edges, contract, properties) in the stack's frameworks (Python,
TypeScript/JavaScript, Java, Kotlin, Go, Rust), in the module of the code the feature changes or cites. Each
carries the spec's words (the AC and its example, whether an edge case expects an error, the contract's
tools: OpenAPI validators, Pact, Testcontainers) and fails until someone writes it, so no gate accepts a
skeleton. In a repository whose tests are Cucumber `.feature` files, acceptance and edge cases become
scenarios next to the existing features (`@AC-1` / `@EDGE-1` tags, a `Then` step is the assertion). The sample service shows the filled result in `examples/sample-service/tests/`.

| Test | Blind spot | Gate |
|---|---|---|
| Acceptance, from the spec first | logic drift, reward hacking | `tests_added_for_each_ac`, `acceptance_examples_tested`: the test states the example's expected values |
| Mutation | phantom coverage: tests that cannot fail | `mutation_score_met` (the harness's mutator; a native tool through `mutation_command`) |
| Boundary and negative | happy-path bias | `edges_declared` at the contract (every interface parameter has an `EDGE-n`), `edges_tested` |
| Contract and integration | hallucinated APIs, mismatched schemas | `contract_tests_declared` (service or database boundaries need `CT-n`), `contracts_tested` (also when the diff changes a schema, migration or pact) |
| Property | rules that must hold for every input | `properties_tested` |

- **Red/green proof** (`ahk tests prove`): the suites pass with the change, and fail with the production
  files swapped back to the base commit and the new tests kept. Agent definitions, templates and documents are
  swapped back too; when nothing else changed and the tests pass without them, the change is accepted and the files
  no test specifies are named. A link in place of source files cannot be swapped: a person accepts it
  (`linked-source` in the audit). Build and dependency files (lockfiles,
  manifests, build scripts: `[tests] build_globs`) stay as they are, so the red run fails for the missing
  code, not for a build the old lockfile cannot resolve; they are never mutated nor counted as production
  code. Swaps happen in place (dependencies and build caches keep working), journaled and undone even after
  a crash.
- **Test audit** (`ahk tests audit`): deleted or fewer tests and assertions, skips and `.only`, tests
  without assertions (a commented-out one does not count), assertions that cannot fail, edited expected
  values, production code that detects tests, production changes without tests. Each finding is fixed or
  accepted by id with a reason.
- **Mutation testing** (`ahk tests mutate`): small wrong changes to the lines the feature changed — flipped
  comparisons, swapped operators, off-by-one literals, negated conditions — must make the tests fail
  (company score ≥ 0.6, indie ≥ 0.5). The harness's own mutator works for every stack and is the default
  on purpose: it picks the mutants itself and reads only exit codes. `[tests] mutation_command` runs a native
  tool instead (Stryker, mutmut, cargo-mutants, PIT; `{files}` and `{diff}` scope it to the feature), but its
  report also prints what an agent controls — test names, opt-out comments — so the score is the tool's word.
- **Properties** (`ahk tests properties`): `- PROP-n:` / `- INV-n:` statements in the feature's artifacts
  are tested with generated inputs (Hypothesis, fast-check, jqwik…), or marked `(formal)` and proved by a
  verify suite named `formal` (TLA+, Dafny, Kani, an SMT script).
- **Claims**: reviewers quote the code they read; findings and artifacts cite paths that exist.

Evidence is HMAC-signed with a key in `~/.ai-harness/keys/`, bound to the feature, the repository and the
exact content of the working tree (committing the same code keeps it current), and agents cannot write the
evidence folders. Decisions only you should make — accepting findings or mutants, deciding a review,
confirming a judge's doubt, adopting a skill — always ask you when an agent tries them, as do Python calls
into the harness and shell writes into `.harness/`. This stops invented, copied and hand-edited proof; it is
not a defence against someone deliberately forging a signature with your key.

## Evaluating kit changes

Changing a skill, an agent, a hook, a context recipe or a retrieval algorithm changes what the agent does;
`ahk eval` measures it before you adopt it.

```bash
ahk eval capture PROJ-123          # a shipped feature becomes a golden case in .harness/evals/cases/
ahk eval replay --trials 3 --baseline   # replay with the current kit and keep it as the reference
# ...change or update the kit...
ahk eval replay --trials 3         # pass rate, tokens, cost and time per case, compared with the baseline
ahk eval mine && ahk eval retrieval --baseline   # retrieval cases from real use, then hit rate / recall / MRR
ahk eval retrieval --runs 3       # plus p50 / p95 of prepare and expand, engines and fallback reasons
ahk eval ab --trials 3             # is the kit worth it here: every case with the kit and without it
ahk eval capture PROJ-9 --expect blocked   # a case that must end this way: a replay that ends otherwise exits 1
```

A replay checks out the commit the feature started from in a throwaway worktree, renders it with the kit
under test, gives the agent the feature's pre-implementation artifacts, then puts the feature's own tests
back and runs `ahk verify`. The default agent is `claude -p` with only the project's settings and this
kit's plugin, edits allowed, the shell only through `ahk`, and a dollar cap per trial (`[evals]` in
`core/defaults.toml`). Pass rates come with a 95% interval and a sign test across cases, because a few
agent runs are noisy; a case that always passed and now passes none exits 1. An agent that cannot work
(no credentials, API down) makes the trial *blocked*, not failed. Replays spend real tokens: start with one
case and one trial. A replay runs the repository's own commands, so only replay repositories you trust.

Every result (`.harness/evals/runs/<run>/result.json`) has a `manifest`: the kit version, the cases with a
hash of their prompt and hidden tests, the agent program with a digest of its command line (the arguments
are not stored) and the models it reported, profile, mode, trials,
and a digest of the scoring conditions (the check commands and this checkout's `[verify]` configuration). Two
results compare when their case hashes and scoring digests are equal. The report counts passed, failed and
blocked trials per case, says why a trial was blocked, and adds the median and the 95th percentile of the
time from five trials on.

A case captured with `--expect` must end that way in every trial, blocked ones included: one trial that
could not run (no credentials, an outage) also makes `ahk eval replay` exit 1. The case keeps its expectation
when it is captured again; delete the `expect` line in its `case.toml` to drop it.

`ahk eval ab` runs every case twice per trial: once as a replay, and once without the kit — no plugin, no
rendered agents, skills, instructions or MCP servers (also when the repository commits them; the team's own
`AGENTS.md` text, agents and skills stay), and an instruction that only says to work test first and run
`ahk verify`. Both arms get the same tools and are scored by the same hidden tests in the same rendered
worktree. Which arm goes first changes from trial to trial: each arm goes first equally often, and
`--seed N` decides in which trials (without it a seed is drawn, printed and kept in the manifest, so the run
can be repeated). It costs twice a replay, and one case with one trial proves nothing: read the interval and the
sign test. The latest result is kept in `.harness/evals/ab.json`.

## Skills from public sources

Layer agents work better with good engineering skills, and many are public — but a skill is instructions an
agent follows with your permissions, plus scripts it may run. `ahk skills` brings them in the careful way:

```bash
ahk skills search "test driven development"        # anthropic, superpowers and ecc sources by default
ahk skills add superpowers/test-driven-development --layer backend   # pinned to the source's commit, scanned
ahk skills adopt test-driven-development           # the gate: fatal findings refuse, the rest need --accept
ahk render                                          # copies it to .claude/skills/ and names it in the layer agent
ahk skills verify --upstream                        # still what the source published at the pinned commit?
```

The scan flags hidden Unicode (fatal), downloads piped into a shell, decode-and-run, permission bypasses,
Claude settings or hook changes, credential reads, data sent out, "ignore previous instructions"-style
text, scripts and binaries, oversized skills, and licenses outside `[skills] licenses`. Each finding is
accepted by its id or rule, and the decision goes to the ledger. Adopted skills live in `.harness/skills/`
with a lock (`.harness/skills.lock`); `ahk skills update` stages a changed upstream version as a new
proposal, never in place. Sources are trusted-only: add one in an org pack (`[skills.sources.<name>]`) or in
`~/.ai-harness/config.toml` under `[override.skills.sources.<name>]` with `repo`, `ref` and `paths`; a
project cannot. `ahk skills status` shows which skills your stack profile suggests and where to get them.

## Monitor

```bash
ahk monitor                 # http://127.0.0.1:8765 — every project, its flow, and Claude Code token usage
ahk monitor --html out.html # static snapshot, no server
ahk monitor --support       # JSON for someone who helps: tool timings, token totals, feature stages; no content
```

One page for all your repositories: harness mode and features in flight, the current stage, the goal, the
last week's verify failures, escalations and blocked gates, ledger outcomes, tokens per day, per
project and per feature stage, and per tool the calls, the failed calls and the time they took. Projects come from `ahk init` / `ahk feature-init` and from the working
directories in Claude Code transcripts (`~/.claude/projects`), so repos without the harness show up too.

| Chart | Answers |
|---|---|
| Tokens per day, by project | where tokens go, harness projects against Claude Code only |
| Context the kit kept out | tokens the bodies would have cost against the pointers injected plus bodies expanded; the difference is saved. A lower bound: a body is a chunk or a graph answer, not the whole file an agent would open. Measured for packs logged since this version (`full_tokens` in `.harness/context/log.jsonl`) |
| Decision gate | share of gated commands allowed, sent to a person, or blocked, per day, and which actions stopped most |
| With the kit and without | tokens and output per session, tokens per message, cache hit rate: harness projects against the rest. Different projects and work, so a signal, not a controlled experiment |
| Token mix | input, output, cache writes and cache reads, overall and per group |

Every chart has a table view, and the date range and token type filters apply to the whole page.
The server listens on loopback only, answers only requests addressed to `127.0.0.1` or `localhost`, and
changes nothing. Token counts include cache reads, which dominate long sessions; pick a token type in the
page to see only output or input. Cost appears only when you set prices (USD per million tokens, longest
model-name prefix wins) in `~/.ai-harness/config.toml`:

```toml
[monitor.prices.claude-opus]
input = 5
output = 25
cache_write = 6.25
cache_read = 0.5
```

## Optional components

| Component | Needs | Gives |
|---|---|---|
| `graph` — [graphify](https://github.com/Graphify-Labs/graphify) (installed by default) | uv | code and document graph: `graphify query / explain / path`, cross-repo `merge-graphs` |
| `rag` — [mcp-local-rag](https://www.npmjs.com/package/mcp-local-rag) | Node ≥ 18 | semantic + keyword search over the knowledge scopes |
| `kev` — [Kev](https://github.com/jaredpalmer/kev) (Apache-2.0) | uv, Apple Silicon or CUDA GPU | local calibrated judge on `127.0.0.1:8009`; model size picked from RAM (`0.8b` / `4b`) |

Versions are pinned in `core/versions.toml`. Without `kev`, set `ANTHROPIC_API_KEY` for the `llm` judge, or
work with `none` (every judged decision is asked).

## Security and data egress

"Local RAG" does not mean data stays local: retrieved context goes to the model provider. Each knowledge
file can carry a `classification`; the org pack's `[egress]` table lists which classifications may reach
which provider, and anything else is dropped from context. Wiki proposals and notifications are redacted
(secrets, tokens, e-mail addresses, org-defined sensitive fields); notifications carry metadata only.
Production tools are read-only by default.

## Development

```bash
PYTHONPATH=.:tests python3 -m unittest discover -s tests     # unit, integration and golden replay
PROPTEST_RUNS=20 PYTHONPATH=.:tests python3 -m unittest tests.test_kit_properties   # a longer property run
```

`tests/test_kit_properties.py` checks what must hold for every input — TOML round trips, statistics bounds,
monotone calibration, forecasts, mutants that change exactly one token and never text, swaps that put every
byte back even when killed mid-way, a digest that follows content rather than commits — with a small
stdlib property-testing helper (`tests/proptest.py`: seeded, reproducible, shrinking failures). The golden
replay runs the sample service's Hypothesis tests on a small stand-in built on it (`tests/shims/hypothesis`),
so the kit's tests still need nothing installed.

Needs Python ≥ 3.11 (`tomllib`). If `python3` is older (macOS ships 3.9), call a newer one
explicitly, e.g. `python3.12`. `bin/ahk` already picks the newest suitable interpreter.

`examples/sample-service` is a synthetic repository; `tests/test_golden.py` drives it through every stage
with the real CLI. Design notes: `docs/design/architecture.md`.

## License

Apache-2.0. Kev, graphify and mcp-local-rag are separate projects under their own licenses; this kit
installs them on request and does not vendor them.
