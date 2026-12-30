# Proof over claims — design

Date: 2026-12-02 · Status: approved (autonomous mode) · Group E: test strength and anti-fabrication gates

## Why

Gates must not rest on what an agent says. Today several do:

- `red_before_green` accepts `evidence/red.log` and `green.log` that the layer engineer writes itself: any
  text containing "FAILED" passes, so a hallucinated or invented log proves TDD.
- `tests_added_for_each_ac` accepts an AC id anywhere under a test folder, a comment included.
- `verification_passed` reads `verify/<run>/result.json`, which any agent can write.
- Reviewer verdicts are trusted as written: an approval can be produced without reading the diff, and
  findings can cite files and lines that do not exist.
- Nothing measures whether the tests can catch a wrong implementation, or checks properties that should
  hold for all inputs rather than a few examples.
- `worktree_digest` ignores the content of untracked files, so evidence looks current after a new file
  changed.

## Principles

1. **The harness runs it and signs it.** Evidence is produced by `ahk` commands, signed with a key in the
   user's harness home, and bound to the exact working tree it saw. Hand-written files prove nothing.
2. **Claims must resolve.** Every file, line and quote an agent cites is checked against the repository.
3. **Tests must have teeth.** New tests must fail without the change, must assert something, must not be
   weakened or skipped silently, and must kill mutants of the changed code.
4. **Properties for mathematical structure.** Logic with invariants (amounts, ordering, round trips,
   idempotence, conservation) declares them as `PROP-n`/`INV-n` and tests them for all inputs, with a
   property-based framework or a formal tool.

## Components

### E1. Signed, fresh evidence (`evidence.py`)

- Key: `~/.ai-harness/keys/evidence.key` (random, created on first use, mode 0600).
- `write(repo, fid, kind, data)` stores `.harness/features/<id>/evidence/<kind>/<stamp>.json` with `kind`,
  `at`, `head`, `worktree` (digest) and an HMAC-SHA256 `mac` over the rest. `latest(repo, fid, kind)`
  returns the newest record with a valid signature and says whether it is fresh (same working tree).
- `ahk verify` signs `result.json`; `verification_passed` rejects unsigned or edited results, a result
  whose code changed while the suites ran (`inputs_changed`: a pass becomes blocked), and one whose
  `[verify]` / `[matrix]` configuration digest (`config`) is missing or differs from the current one.
- `worktree_digest` also covers the content of untracked, not ignored files.
- `[protected]` adds `.harness/features/*/evidence/**` and `.harness/features/*/verify/**`: agents cannot
  write there with their edit tools; the CLI can.
- Limit, stated: an agent running as the user could read the key and forge a signature on purpose. The
  signature stops invented and hand-edited evidence — fabrication, not a determined attacker.

### E2. Claims check (`claims.py`, `ahk claims [ID]`)

- **Reviewer verdicts** (`review/<role>.json`) gain `"evidence": [{"file", "line", "quote"}]`. Every
  finding's file must exist (or be deleted in the diff) and its line must be within the file. Every quote
  must appear (whitespace-normalised, at least 12 non-blank characters) within three lines of the cited
  line of a file the feature changed. An approval needs verified quotes from
  `min([tests] review_min_evidence, changed files)` distinct changed files. A verdict with a false
  citation is **unverified**: `all_active_reviewers_approve` treats it as not approved and says why.
- **Artifacts** (new exit check `citations_resolve`, on impact, hld, technical-solution, contract,
  implementation, review and verification): every backticked repository path, and every `path:line`,
  must exist and be within range — unless its line marks it `(new)` or `(external)`.

### E3. Proof of red and green (`ahk tests prove [ID]`, check `red_green_proven`)

The harness, not the agent, shows that the feature's tests specify the change:

1. GREEN: the configured suites (`[tests] suites`, default the first verify suite) pass on the current
   tree.
2. RED: the feature's production changes are swapped back to the base commit **in place** (test files
   keep their new content), the same suites run and must **fail** (blocked does not count), then every
   file is restored.
3. A signed `redgreen` record holds the base, the tests, the reverted files and both outcomes.
   `red_green_proven` needs a fresh record with red = fail and green = pass. It replaces
   `red_before_green`; the agent no longer writes logs.

In-place swaps keep each stack's dependencies and build caches working. Safety: a lock (one swap at a
time), a journal and backups written before any file changes, restore in `finally`, SIGTERM handled, and
every `ahk` command first restores an interrupted swap (power loss, kill -9). A file changed by someone
else during the swap is never overwritten: its original is kept beside it as `<file>.ahk-orig` and
reported.

Build and dependency files (`[tests] build_globs`: lockfiles, manifests, build scripts, wrappers) are the
environment, not the feature's code: the red run keeps them as they are now — swapping a lockfile back
broke a pilot's test compilation, so its red said nothing about the code — mutation testing never mutates
them, and a change to them alone is no "production code changed".

A change without a source file (2026-12-30): an agent definition, a template or a document is swapped back and
gets its red run like source code, as long as a test changed too. When that red fails, the change is proven;
when it is blocked, it is not. When it passes, the gate still opens, because a line in a README needs no test,
and the command says "accepted", not "proven", and names the files that no test specifies. Such a
file is left out, with a note, when it cannot be put back in place (now a folder, a link, or below one). A deleted
source file is not: left out, it would no longer count as code. The `no-tests` finding and mutation testing stay
about source files.

A link in place of a source file (2026-12-30), or one that leads or led to source files, changes what runs, and the
red run cannot put the old code back. It counts as code; unless a red run failed, the proof is refused until a
person accepts the audit's `linked-source` finding, which names the target. When a red run failed for other files,
the proof says that it did not cover the link, and the finding stays open. Submodules are left out with a note and
no finding: their code has its own repository.

### E4. Test integrity audit (`ahk tests audit [ID]`, check `tests_honest`)

On the feature's diff (base → working tree, untracked included), language-aware patterns for Python,
JS/TS, Java/Kotlin, Go, Rust, PHP, Ruby, Swift and C#:

| Rule | Finding |
|---|---|
| `test-deleted` | a test file deleted |
| `tests-removed` | fewer test functions in a changed test file |
| `assertions-removed` | fewer assertions in a changed test file |
| `skip-added` | a skip, ignore, focus (`.only`) or disabled marker added |
| `no-assertion` | a test file the feature touched holds tests but no assertion |
| `tautology` | an assertion that cannot fail (`assert True`, `expect(true).toBe(true)`, `assertEquals(x, x)`) |
| `test-detection` | production code that checks whether it runs under test |
| `expected-changed` | an existing assertion's expected value edited |
| `no-tests` | the feature changed production code and no test |
| `linked-source` | a link in place of source files, or that leads or led to some |

Each finding id is `rule@file#<hash of the line>` (stable when lines move). A person accepts one with
`ahk tests audit <ID> --accept <id> --reason …` (recorded and signed, ledger decision). `tests_honest`
runs the audit and passes when every finding is accepted. `tests_added_for_each_ac` now needs each AC id in
a test file the feature changed.

Tests, assertions, skips and tautologies are read without line comments (`//`, `#`), and Python
assertions also without strings and docstrings: a commented-out assertion checks nothing, commenting one out
is `assertions-removed`, and a commented-out test is no test. Block comments and other languages' strings
are left as they are — text blocks, raw strings and regex literals would fool a small lexer into swallowing
the rest of a file — so an assertion hidden there still counts, as it did before. Black-wrapped decorators
(`@given(` … `)`) belong to the test below them. Each test without an assertion is its own finding.
A trivially true property (`fc.property(…, (x) => true)`, `quick.Check(func(…) bool { return true }, …)`) is
a `tautology`; a generated skeleton still holding `PROP-n is not written yet` is a `skeleton` finding
and tags nothing, whatever is added around it.

### E5. Mutation testing (`ahk tests mutate [ID]`, check `mutation_score_met`)

- Mutants come only from the lines the feature added or changed in production files: relational
  (`==`/`!=`, `<`/`<=`, `>`/`>=`, `===`/`!==`), logical (`&&`/`||`, `and`/`or`), arithmetic (`+`/`-`,
  `*`/`/`), boolean literals, integer literals (n → n+1, 0 ↔ 1) and Python conditions (`if x:` →
  `if not (x):`). Operators need surrounding spaces (no generics, arrows or shifts); comments and string
  literals are skipped.
- At most `[tests] mutation_max_mutants` (default 15), sampled deterministically across files. The suites
  must pass first; each mutant is applied in place (E3's swap), the suites run with a timeout of
  `mutation_timeout_factor` × the clean run (at least 30 s): failing or timing out kills it.
- Score = killed / (killed + survived); blocked runs are excluded. Survivors are listed with file, line and
  the change. A person may accept an equivalent mutant (`--accept <id> --reason …`), which leaves the
  score.
- A native tool (mutmut, Stryker, PIT, cargo-mutants…) can replace the built-in mutator:
  `mutation_command` plus `mutation_score_pattern` (a regex with a `score` group, percent or fraction).
- `mutation_score_met` (verification stage) needs a fresh signed record with score ≥
  `mutation_min_score` (company 0.6, indie 0.5); no mutable line passes with a note.

### E6. Properties and formal checks (`ahk tests properties [ID]`, check `properties_tested`)

- Any feature artifact may declare `- PROP-n: <statement>` or `- INV-n: <statement>`: invariants,
  round trips (`decode(encode(x)) == x`), idempotence, commutativity, monotonicity, conservation (sum
  before = sum after), bounds, metamorphic relations, equivalence with a reference implementation.
- Each one must be referenced by a test file the feature changed that uses a property-based framework
  (Hypothesis, fast-check, jqwik, jqwik/Kotest, rapid/gopter/testing/quick, proptest/quickcheck,
  SwiftCheck, Eris, FsCheck, ScalaCheck, StreamData), or be marked `(formal)` and covered by a passing
  verify suite named `formal` (TLA+, Dafny, Kani, CBMC, an SMT script — whatever the stack configures) in a
  signed verification run.
- `[tests] require_properties = true` makes declaring at least one mandatory.
- Skeletons for the declared properties that no changed test names yet (formal ones excluded) are written
  when the feature enters implementation — see docs/superpowers/specs/2026-12-02-spec-first-tests-design.md,
  which also covers acceptance, edge and contract tests and removed the `ahk tests scaffold` command — in the
  stack's library — Hypothesis, fast-check (vitest or jest), jqwik (Java and Kotlin), testing/quick,
  proptest. The language comes from the feature's changed code, else `[stack] languages`; the file goes to
  the module of the changed code (the nearest folder with the stack's build manifest; Java and Kotlin in the
  code's package, Go in its folder and package, test names carrying the feature id). Generators are
  guessed from the statement (a list, a text, a number) with a hint for its kind (round trip, idempotence,
  conservation…). Each skeleton fails when run (`raise NotImplementedError`, `throw`, `TODO()`, `panic`) and
  holds no assertion, so `properties_tested`, `tests_honest` and the red/green proof all refuse it until the
  property is written. A later run adds only new ids, in a numbered file.

### E7. One command, prompts and stages

- `ahk tests check [ID]`: audit, prove, properties and mutate in order (mutation only once red/green is
  proven), a summary, exit 1 on any failure.
- Swapped and restored files get fresh, increasing modification times, so bytecode caches and mtime-based
  builds never run a stale mutant or keep a mutant's compiled output after the original is back. The new time is also
  later than the one of the version it replaces, because an earlier `ahk tests` process may have dated that one ahead
  of the clock.
- Stage exit checks: implementation `red_green_proven`, `tests_added_for_each_ac`, `tests_honest`,
  `properties_tested`, `citations_resolve`; review adds claims checking inside
  `all_active_reviewers_approve`; verification `verification_passed`, `mutation_score_met`; planning
  stages `citations_resolve`.
- Prompts: layer engineers stop writing evidence files and run `ahk tests prove`; reviewers quote what
  they read; the architect and analyst declare properties; qa-verifier runs `ahk tests check`. The plugin
  version is bumped.
- `[tests]` defaults: `suites`, `globs` (moved from `[evals] test_globs`), `review_min_evidence = 3`,
  mutation settings, `require_properties = false`. Project-configurable (harness.toml is protected from
  agent edits).

## Hardening after review

Two independent reviews looked for ways an agent could still pass a gate without proof, and for ways the
in-place swaps could lose a user's work. What changed:

- **A person's decisions stay a person's.** Accepting audit findings or mutants, deciding a review,
  confirming a judge's doubt, adopting a skill, labelling an outcome, adopting or retiring a guardrail: when an
  agent runs these, the Bash gate always asks the user (`always = "ask"`, never the judge). So do Python calls
  into `aiharness` and shell writes into `.harness/`. A user decision is signed (`ahk review decide`); a
  hand-written `"decided_by": "user"` counts for nothing.
- **Bound evidence.** Records name the feature and the repository; a record copied from another feature does
  not count. The feature's base is pinned in a signed record at `feature-init`; editing `state.json` cannot
  move it. Verification results are bound the same way, and every reader uses the signed result.
- **Content, not commits.** The working-tree digest is the git tree of the working tree built through a
  throwaway index: committing the same content keeps evidence current; untracked files (any size), repos
  without commits and submodules count; harness policy and invariants count; tool output (coverage, JUnit
  reports, Hypothesis data, caches) does not.
- **Tighter claims.** Approval quotes must cover lines the feature changed, and an approval is tied to the
  code it was written for (writing the verdict again re-approves). `(new)` and `(external)` cover only the
  path right before them, and a `(new)` path must not exist at the base; folder/file paths in prose are
  checked too.
- **Tags in real tests.** An AC or PROP id counts only in or just above a test whose own code the feature
  changed and that asserts something; a PROP's test must itself be property-based. A formal property needs a
  specification that names it and a formal suite command that does something.
- **Honest mutation scores.** Mutants that do not build are left out of the score; mutants the environment
  blocked leave the gate undecided; changed code with nothing to mutate needs a person's acceptance; the sample
  is seeded with the code's digest; Python returns are mutated too; declarations and string concatenation are
  not mutated; the default suite is one that runs tests.
- **Swaps that cannot lose work.** One lock covers a whole proof or mutation run and `ahk verify` refuses to
  run during it; journal and backups are fsynced first; a journal that cannot be trusted stops every later
  swap; restores are atomic with SIGINT/SIGTERM held back; a file whose backup is missing is never deleted;
  file modes from the base are restored; folders a swap made are removed; symlinks and submodules are left
  out with a note; conflict copies are `<file>.ahk-orig-<time>` and ignored by git.
- **Red's cause is recorded.** A red that comes only from build or import errors still counts (that is TDD's
  first red), says so, and leaves mutation testing to judge the tests.
- **A third review** found spellings that slipped past the decision gate. The CLI no longer accepts
  abbreviated options (`--acc` is not `--accept`), and the kit's own detector — code, not configuration —
  splits a shell command into simple commands, joins line continuations, and asks the person whenever an
  `ahk`/`aiharness` invocation carries `--accept`/`--confirm` (any abbreviation) or a decision pair (`review
  … decide`, `skills … adopt`…) in any order. Indirect writes into `.harness/` (`cd .harness`, `os.rename`,
  `shutil`, `sponge`, `git … checkout`) ask too; this part is best effort and the signatures stay the real
  control. A feature whose signed base is missing or does not verify fails closed instead of falling back
  to `state.json`. The digest writes its objects to a throwaway folder: nothing lands in the repository.
- The prompts happen only when an agent runs these commands inside Claude Code; a person in a terminal or a
  CI job is not asked.

## Out of scope

Signing against a determined local attacker (needs an external service), per-test red/green isolation
(suite level is the honest generic unit), automatic property generation, a SubagentStop hook that checks a
subagent's final message (gates already reject what it could claim).

## Testing

All with small Python fixture repositories and real `git`:
evidence signing, tampering and freshness (untracked edits included); verify signs; claims (false file,
line beyond the end, quote not found, approval without enough quotes, artifact paths, `(new)` marks);
red-green (proven, tests passing without the change, no tests, files restored, interrupted swap recovered
by the next command, a concurrent edit kept); audit rules one by one and acceptance; mutation (score,
survivors, timeout as killed, failing baseline refused, sampling cap, native command parsing); properties
(PBT and formal coverage, missing coverage); stage gates wired; prompts updated.
