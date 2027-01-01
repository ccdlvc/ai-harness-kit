# Changelog

Releases are git tags (`vX.Y.Z`) that match the plugin version in `plugin/.claude-plugin/plugin.json`.
Earlier history: `git log`.

## Unreleased

- `ahk board`: this repository in one terminal screen. It shows what was shipped and sent back in seven days,
  the features by stage, the evidence of a feature and what waits for you, and takes your decision on a
  refused stage or an escalated review there, after you typed it once more. It opens only in a terminal, and
  an agent that runs it is stopped by the hook until you say yes.
- A stage the judge does not approve now leaves the event `confirmation_needed`.
- `ahk review decide` counts a verdict nobody looked at yet before it decides, so a decision made right after the
  reviewer wrote closes the question of that round and no longer leaves one open behind it.
- A `/**/` inside a path pattern also matches zero folders: `src/**/services/**` covers `src/services/a.ts`. Before,
  `ahk init` missed the usual layouts of the Node, Flutter, Go, React Native and web profiles. It holds
  for every path glob: a guardrail on `src/main/**/*.java` now also reads the files right under `src/main`.
- `ahk init` proposes a layer `code` for source files no layer of the stack profile covers, such as
  `src/receipts/`. Before, they were left out without a word, and no layer engineer was allowed to edit them.
- Files whose names are not ASCII (`đơn/tính.py`) or hold a quote or a backslash are no longer missed. git quotes such
  names in its lists, so `ahk init`, guardrails, review triggers and the fix patch looked for a file that does not
  exist, and the diff for a mutation tool held such a file twice.

## 0.8.3 — 2026-12-31

- `ahk tests prove` runs the red for a change that holds no source file too (agent definitions, templates, documents)
  when a test changed with it. Before, it said "nothing to turn red". Tests that pass without such a change are named
  in the verdict and do not refuse it; a blocked red run does. A document that
  cannot be put back in place (a link or file that became a folder, or the reverse) is left out with a note.
- A link in place of a source file, or one that leads or led to source files, counts as a change to source files. Before,
  `ahk tests prove` said "no production code changed" and a test that checks nothing let it through. Now it is refused
  unless the red run failed, or a person accepts the new audit finding `linked-source`.
- A rendered stack reviewer (`python-reviewer`, `java-reviewer`, …) is told to write `evidence` in its verdict.
  Before, its approval was refused by `ahk record --stage review` ("the approval quotes 0 changed file(s)") and
  the review had to run again. Run `ahk render` to get the new text.
- Every reviewer is told the two conditions the evidence check puts on a quote: at least 12 characters that are
  not blanks, on a line the feature added or changed. Plugin 0.8.3.
- The code reviewer and the knowledge harvest name the recall command the CLI accepts:
  `ahk memory recall --query "<area>"`. Without `--query` it stopped with exit code 2.
- `ahk tests prove` and `mutate` run several times in a row no longer run Python's bytecode of the version before. A
  change of the same length could be refused ("the new tests pass without the change"), or a mutant survive wrongly.

## 0.8.2 — 2026-12-28

- `ahk monitor` counts, per tool, the calls, the failed calls and the time from a call to its result, and shows
  them on the page. `ahk monitor --support` prints those numbers with the token totals and the feature stages of
  this repository as JSON for someone who helps: no prompt, file content, title or path. One-word tool names and published `claude-` model ids are printed; MCP
  tools are summed as `mcp` and any other tool or model name as `other`. A feature id or stage outside the harness's safe id
  pattern is left out.
  The usage cache is rebuilt once. A transcript line stamped in year 1 or 9999 with an offset no longer stops the
  monitor.
- The code reviewer has a readiness mode (`mode: readiness`): for a standard feature it judges the design before
  any code exists, and writes no verdict file.
- The orchestrator skill says what is never `--size small` (an endpoint, event, schema, migration or dependency,
  or a new decision about personal data, authentication or money), and has the suites run before the first
  failing test: a suite that is red before the change goes to the user.
- Intake and brainstorm list every interface with the place of its contract; intake marks a line no snapshot
  holds with `(added)` and shows those, the assumptions and the interfaces without a source before the story is
  recorded. Brainstorm asks for the confirmation as a question of its own.
- The architect orders the changes as steps that each prove one behaviour and leave the suites green.
- A reviewer keeps a finding that only an agent's own assumption, `(added)` line or scope line would clear; a
  finding only the owner can settle becomes a question.
- The security reviewer checks session rotation, idempotency of retried changes, failing closed and single-use
  tokens. A promoted experience is worded for the next, unrelated feature. A layer engineer that cannot go on
  reports the question with two to four options.
- The orchestrator skill lists the only reasons to stop for the user (a failing gate is not one) and has the
  post-release check run and written down. Brainstorm and intake ask now what each later stage would have to ask.
  The architect marks risky steps with `Risk:`. A layer engineer keeps code that was written before its test and
  never asserts only that a mock was called. The code reviewer flags leftovers of an earlier attempt and a shim
  beside wrong code, and writes at most five minor findings.

## 0.8.1 — 2026-12-23

- Context packs written by hooks no longer push out a pack made with `ahk context prepare`: the newest 50 of each
  kind are kept.
- `ahk` reads and prints UTF-8 in every locale. 0.8.0 ignored `PYTHONUTF8` and failed in a Latin-1 terminal.
- `ahk review decide <id> <role> accept` closes the question of an escalated review also after the reviewer
  approved; before, the question could not be closed that way and blocked the stage. `ahk status` names this command.
- `ahk question resolve` and `assume` refuse that question: they closed it without the hook asking the user.
  `ahk question add` refuses a text that looks like one: it kept the real question from being asked.
- A stage id and a question id are quoted in the commands `ahk` suggests.
- Stopping `ahk` with SIGTERM during a knowledge search or index stops the RAG's processes too.
- `ahk doctor` reports failed syncs of this repository's own directories only.
- Evidence and approvals no longer count as current after a change git was not told about: one to the same size
  within the same second as `git add`, or one hidden by a sparse checkout, by `assume-unchanged` or `skip-worktree`,
  by `core.fsmonitor`, or by another file that cannot be read. In a sparse checkout, or with a submodule that is not
  checked out, run `ahk verify` again: what 0.8.0 recorded there no longer counts as current. While git itself fails
  (a missing filter program such as git-lfs, a broken configuration), no evidence counts as current, and `ahk` prints
  git's error.

## 0.8.0 — 2026-12-23

- Knowledge search answers within `[knowledge] query_budget_seconds` (default 10): the RAG's inline sync and
  query share it, and over it the keyword engine answers. It says which engine answered and why
  (`engine: keyword (fallback: sync_timeout)` in `ahk knowledge search`, `retrieval` in a prepare, the pack
  header and the context log). A timeout now stops the whole RAG process group, `node` included.
- The inline sync takes a lock and does not wait for it: another session syncing means the existing index is
  queried (a directory never indexed goes to the keyword engine). `indexed.json` no longer loses a record when
  two syncs run at once; `ahk knowledge index` waits for the lock. A sync stopped at the budget shows in
  `ahk doctor`.
- Context packs have ids: every prepare (hooks too) writes its own pack under `.harness/context/packs/`, and
  `ahk context expand <item> [--pack <id>]` finds items of earlier packs; packs expire after 24 hours, at most
  50 are kept. `expand` checks a cached body against the current `[egress]` rules and masking again. Packs of
  earlier versions are still read; their RAG items are withheld, since they carry no scope.
- A directory whose first sync failed or was stopped is answered by the keyword engine until a sync finishes
  (`sync_timeout`, `sync_error`), instead of by an index that does not hold it. Ctrl-C stops the RAG's whole
  process group too. `query_budget_seconds` is capped at 120.
- Security: `[knowledge] rag_version` from a repository's own `harness.toml` is ignored (it names the package
  `npx` runs); set it in the user config or an org pack. A stack
  profile in `extends` or `profile` must be a plain name: a path could load a profile shipped in the repository
  as a trusted layer. A `.harness/context/packs` that points outside the
  repository is refused, and pruning deletes pack files only. `expand` also checks the classification the
  document has now.
- Security: hooks and read commands no longer run code an opened repository brings along. (`ahk verify`,
  guardrail checks, `ahk tests` and evals still run the commands it configures: that is their purpose.) The launcher starts Python isolated (`-I`), so an
  `aiharness/` folder or a `json.py` there is not imported (every command and hook was affected). `npx` starts
  mcp-local-rag with `--prefix <harness home>/rag`, so the repository's `node_modules` and `.npmrc` are ignored;
  run `ahk render` to refresh the `local-rag` entry of an existing `.mcp.json`. graphify starts without
  `PYTHONPATH` and the current directory on its import path. A subfolder laid out as a bare git repository is
  not used as one (git 2.38 or later). `ahk install` and the plugin refresh run outside the repository.
- Security: the journal of an interrupted `ahk tests` run is restored only when this machine wrote it for this
  checkout, and never into a `.git` folder: a committed journal could install git hooks. A journal left by an
  earlier version is not restored either; the message says where the original files are.
- Security: a repository whose `.harness` holds a symlink that leads out of it, into a git folder or to another
  folder is refused by every command, hook and MCP call, and the message names the link: ahk's logs could be
  written into a shell startup file. If you link `.harness` or a folder in it on purpose, use a real folder.
  The pre-tool hook asks before every shell command and edit there, and also where the harness configuration cannot be read
  (before, a broken `harness.toml` switched them off). A linked `graphify-out` is still read, but no longer refreshed in the background.
- Security: `ahk render` and `ahk init` skip a file, such as `AGENTS.md`, that is a symlink out of the repository
  or into `.git`, and say so. `ahk knowledge harvest`, `ahk memory propose` and `ahk init --accept-stack` stop
  there with a message. Links inside the repository are followed as before.
- Security: the `artifact` of a stage in `[[stage_overrides]]` must stay inside the feature's folder and its `id`
  must be a name, not a path: a repository's own `harness.toml` could make `ahk artifact` and `ahk intake` create
  a file of its choice anywhere. The same holds for the stage of a stored intake entry (`ahk intake --refresh`)
  and the `id` of an eval case.
- Security: `ahk knowledge publish` updates a wiki page only when it has this feature's title and sits under the
  configured parent page; a `pages.json` from a clone could name any other page.
- `ahk update` refreshes the plugin from the kit's folder, so an install made only for one project is updated
  with `claude plugin update` there.
- `ahk eval retrieval --runs N`: p50 / p95 of prepare and expand time, how often each engine answered and the
  fallbacks by reason. `examples/retrieval-corpus/`: a fixed synthetic corpus to measure on.

- `ahk eval replay` and `ahk eval ab` results carry a `manifest` (kit, case hashes, the agent program with a
  digest of its command line, the models it reported,
  profile, mode, trials, scoring digest; the seed for `ab`), so two results can be compared and a run repeated.
- `ahk eval ab` no longer runs the kit arm first in every trial: each arm goes first equally often, in
  trials chosen by `--seed N` (drawn and printed when not given); every trial records its order.
- The eval reports count passed, failed and blocked trials per case, give the reason of each blocked trial,
  and add p50 / p95 of the time from five trials on. Line format changed: `pass 1 · fail 1 · blocked 1`.
- A golden case can state the outcome it must have (`ahk eval capture <id> --expect pass|fail|blocked`); a
  replay that ends otherwise says `expected ..., got ...` and exits 1. Cases without it behave as before.
- Fixed: a replay scored a trial as blocked ("the check could not run") when the agent had started a feature
  in the worktree, as an agent following the harness does: `ahk verify` then writes its result into the
  feature's folder, where the replay did not look. It hit the kit arm of `ahk eval ab` in particular.
- Fixed: a replay took the verify result with the newest date in the worktree, so a result file left there
  by the agent and dated in the future outranked the check's own. Only a result that was not there before
  the check started counts now.
- `examples/eval-corpus/`: five synthetic cases the kit replays against itself in CI with a simulated agent
  (no model, no network); a kit change that makes a case end differently fails the test suite.

- Two `ahk` processes on one feature no longer lose each other's updates. Every change of a feature's state
  is applied under a per-feature file lock to the state as it is at that moment: questions added at the same
  time are all kept, two pastes get two snapshots, a status that marks stages stale does not overwrite a
  question added meanwhile, and a new review verdict is one round however many processes see it.
- `ahk record` checks again, when it writes, that nothing it relied on changed while it waited for the judge
  (upstream stages, blocking questions, its artifact, the stage's intake). If something did, it writes nothing
  and prints `error: conflict: <stage> changed while it was being recorded (...); run the command again`
  (exit 1). Before, it recorded the stage with content the judge had not seen.
- The active-feature marker is replaced atomically. `ahk render` ignores the new `state.lock` files and the
  ledger's lock file.

- `ahk status [ID] --json` (and `ahk resume [ID] --json`) prints where a repository or a feature stands as
  one JSON object: `schema_version` 1, `state` (`not_initialized`, `proposal`, `no_feature`, `blocked`,
  `stale`, `in_progress`, `done`), `feature`, `stage`, `stages`, `blockers` (with a `code`, an `owner` and
  the command to run), `questions`, `next`. It exits 0 whenever there is a report; an error goes to stderr
  with exit 1. The text form and its exit codes are unchanged.
- Plugin 0.7.1: the feature command and the `sdd-harness` skill settle the feature ID once and name it in
  every `ahk` command (`ahk status <ID> --json` included), so a session stays on its feature when another
  session changes the active one; the implementation step names `ahk tests audit` and `ahk tests prove`.

- `ahk update` reports the checkout and the plugin separately and no longer calls a failed plugin refresh
  `ok`: a `claude plugin` command that exits non-zero (even with no output) is `plugin: failed (...)` and the
  command exits 1. The outcome is remembered, so the next `ahk update` retries the plugin step although the
  checkout is current; `ahk update --plugin` runs that step alone. Output lines changed: `checkout: ...`,
  `plugin: ...`.
- `ahk doctor`: every check has a status (`ok`, `fail`, `warn`, `optional`, `skipped`) and the command to
  run; `--json` prints the report as one object (`schema_version` 1); `--offline` skips the kev probe. A new
  `plugin` check shows a plugin refresh that failed. **Exit code:** `ahk doctor` now exits 1 when a
  requirement is broken (git, Python, a configuration that does not load); it was always 0. A harness
  configuration that does not parse is reported as a failed check instead of stopping the command.
- `ahk update --check` remembers its result, so the `kit up to date` line of `ahk doctor` and the session
  digest follow it (before, only the daily background check did). `--check` and `--plugin` do not combine.

- The Stop hook no longer fails in a repository where no agent edit was recorded yet: the rework scan tried
  to rewrite its log in `.harness/context/`, which did not exist, so the hook stopped there and pending
  notifications were never sent. The failure was silent (hooks never break a session); the new hook
  protocol tests read `.harness/hooks.log` and found it.

- CI also runs on macOS (Python 3.12), and every job runs `sh tests/smoke.sh`: a real install into a
  temporary home with a fake `claude`, the launcher through its symlink, and `ahk init` / `ahk render
  --dry-run` in the sample service. The hook commands in `plugin/hooks/hooks.json` are tested through the
  CLI process (stdin, stdout, exit code).

- A verification result counts only for the inputs it ran on. `ahk verify` fingerprints the code before and
  after the suites: when it changed in between, a passing run becomes `blocked` and the files that changed
  are named (a suite writing a file that is not ignored counts; add it to `.gitignore`).
- The result also stores a digest of the effective `[verify]` and `[matrix]` configuration, whichever layer
  it comes from (kit, profile, org pack, project, user). The verification gate refuses a result whose
  digest differs from the current configuration, and one recorded before this release: run `ahk verify` again.

- `ahk verify` no longer passes when a declared suite was skipped. A matrix suite (`component:${matrix.tenant}`)
  whose variable is missing, empty, not a list of non-empty strings, or holds a duplicate now shows as one
  `blocked` row whose log names the variable to fix; before, the suite disappeared and the run could pass.
  The same holds when its instance clashes with another declared suite.
- `ahk verify --suite <name>` refuses a name that is not declared (exit 2, nothing recorded) instead of
  ignoring it.
- `ahk tests` stops when a suite named in `[tests] suites` cannot run, instead of proving over the others.

## 0.7.0 — 2026-12-15

- The local RAG index is kept current: a search first syncs the scope directories whose files changed
  since their last sync. Nothing filled the index before, so a search could run against an empty one.
  `ahk knowledge index` does the same on demand, and `ahk doctor` reports an empty index.
- Faster start-up: the network stack (`urllib.request`, `http.client`) and the monitor load on first use, so
  hooks and most commands no longer pay for them.
- Knowledge search asks `npx` for the installed `mcp-local-rag` with `--prefer-offline`: no registry
  round-trip on every query.
- The kev liveness probe asks `GET /v1/models` instead of `GET /v1/systemone`, so the kev log no longer
  fills with `405 Method Not Allowed`; `ahk doctor` probes once for its check instead of twice.

## 0.6.0 — 2026-12-15

- `brainstorm` skill (`/ai-harness:brainstorm`): walks a change request without a usable business spec
  through with the developer, then records the confirmed change as the feature's intake stages.

## 0.5.0 — 2026-12-14

- `ahk eval ab`: replays every golden case with the kit and without it (no plugin, no rendered files, a plain
  instruction) and reports pass rate, tokens, cost and time for both.
- Review triggers follow the code graph: when a graphify graph exists, a reviewer is also required if code
  on a trigger path calls, or is called by, a changed file.
- `ahk record` defaults to the feature's current stage; `ahk status` without a feature says where the
  repository stands.
- Cucumber scenarios count as tests and are generated for Cucumber repositories.
- Build and dependency files stay as they are in the red run.
- Monitor: tokens saved by context packs, decision gate share, kit vs no-kit comparison.
- First tagged release; `CHANGELOG.md`, `CONTRIBUTING.md` and `SECURITY.md` added.
