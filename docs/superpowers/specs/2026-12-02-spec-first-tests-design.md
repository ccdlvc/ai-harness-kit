# Spec-first tests — design

Date: 2026-12-02 · Status: approved (autonomous mode) · Follows: proof over claims (§E6 scaffold)

## Why

AI-written code has predictable blind spots, and each has a kind of test that catches it:

| Test | Blind spot it catches |
|---|---|
| Acceptance tests written from the spec first | logic drift and reward hacking: code that passes the agent's own tests without meeting the requirement |
| Mutation testing | phantom coverage: tests that run lines without being able to fail |
| Boundary and negative tests | happy-path bias: empty input, nulls, off-by-one limits, expired tokens, malformed input |
| Contract and integration tests | hallucinated APIs, mismatched schemas, wrong assumptions at service and database boundaries |
| Property tests | rules that must hold for every input, not just the examples |

Property tests and mutation testing exist. The rest depended on the agent remembering, and skeletons came
only from `ahk tests scaffold`, one more command to remember. That command goes: generation is automatic.

## Design

### Declarations: every case has an id in the spec

| Id | Where | Form |
|---|---|---|
| `AC-n` | story: Acceptance Criteria, with `AC-n: <input> → <expected>` under Examples | existing |
| `EDGE-n` | contract (`## Edge Cases`) | `- EDGE-n: <boundary or invalid input> → <expected result or error>` |
| `CT-n` | contract (`## Contract Tests`) | `- CT-n: <boundary> — <what must match: schema, status, row, message>` |
| `PROP-n`, `INV-n` | any design artifact | existing |

Any of them may also be a markdown table row whose first cell is the id: boundary tables stay tables.

### Generated without a command

When `ahk record` moves a feature into implementation, which happens after the last design stage, the
harness writes one failing skeleton per declared id that no changed test names yet. There is one file per
kind: acceptance, edges, contract, properties. The language and the module come from the changed code,
then from the code the design cites, then from `[stack] languages`. Re-recording a design stage adds only
the new ids. A failure is a warning on the record and never blocks it. There is no command: when the
language cannot be told, the first supported entry of `[stack] languages` decides.

Each skeleton carries the spec's own words: the AC and its example, the edge case and whether it expects an
error, the contract check with hints for the stack's tools (OpenAPI validators, Pact, Testcontainers), the
property with generators. It fails when run and holds no assertion. `PROP-n is not written yet` and the
other ids' markers are `skeleton` audit findings, so no gate accepts an unwritten test.

### Gates

Contract stage, both deterministic:

- `edges_declared`: every parameter of the interfaces in `## Interfaces` is named by some `EDGE-n`, matched
  on word stems. A missing parameter fails with suggestions by type: list → empty, one item; text → empty,
  malformed; number → 0, negative, the limit; optional → null; time or token → expired. An HTTP endpoint
  with no parameters still needs one edge case. `[tests] require_edges` (default true).
- `contract_tests_declared`: interfaces that cross a process boundary (HTTP methods, OpenAPI, gRPC, queues,
  topics, database tables, migrations) need at least one `CT-n`. `[tests] require_contract_tests` (default
  true).

Implementation stage:

- `edges_tested` and `contracts_tested`: each id is named by a written test the feature changed, the same
  rule as ACs. `contracts_tested` also fails when the diff changes a boundary file (`[tests]
  boundary_globs`: OpenAPI, proto, Avro, GraphQL, SQL, migrations, pacts) and the contract declares no
  `CT-n`.
- `acceptance_examples_tested`: the test tagged `AC-n` states the expected values of that AC's example:
  each number and quoted string after the arrow (or in a table row's last cell), read outside comments and
  docstrings. A test that asserts a value the agent made up fails, even when it passes. `[tests]
  require_example_values` (default true).

### Mutation tools

The harness's own mutator stays the default and the only engine this design adds nothing to: it picks the
mutants from the changed lines and reads only the suites' exit codes. Presets for Stryker, mutmut,
cargo-mutants and PIT were built and then removed after review: each tool's report also prints what the
agent controls (test titles, file names), mutmut and PIT take their targets from build files the feature can
edit, and every tool honours in-source opt-outs (`// Stryker disable`, `# pragma: no mutate`,
`#[mutants::skip]`, `@DoNotMutate`), so a score read from them is the tool's word, not the harness's. A
project-wide `mutation_command` (now with `{files}` and `{diff}`) remains for teams that accept that; its
score is read from the tool's own output only, never from the command line, from the first match, and exit
124, 126 or 127 means the tool did not run.

### Cucumber

Gherkin `.feature` files are tests (`**/*.feature` joins the default `[tests] globs`): a Scenario, Scenario
Outline or Example is a test, its `Then` steps are its assertions, `@ignore` / `@skip` / `@wip` /
`@disabled` tags are skips, and the tags above a scenario (`@AC-1`) tag it — never the scenario before.
Its Examples rows are its own lines, so an acceptance scenario states its example's expected values there;
Gherkin doc strings (`"""`) are data, not prose. When the module's tests already include `.feature` files,
acceptance and edge skeletons are generated as scenarios in the folder holding most of them: an `@AC-n`
tag, the spec's words as comments, and one step without a definition (`Given AC-n is not written yet`), so
the run fails and the scenario checks nothing until written. Contract and property tests stay code.

## Hardening after review

- A native tool's score is read only from what the tool printed, never from the harness's own `$ command`
  line (file names are the agent's to choose); exit 124, 126 and 127 mean the tool did not run. Preset
  patterns are anchored to the tool's summary line (Stryker's `All files` row at the start of a line, PIT's
  `>> Generated`, cargo-mutants' `N mutants tested`, mutmut's progress counter), and a project-wide
  `mutation_command` keeps reading its first match.
- Declarations count only where `ahk record` pins them: the artifacts of the stages before implementation
  (for a small feature, their sections of feature.md). A statement may continue on the next lines (Given /
  When / Then), and an id may carry a label (`AC-1 (happy path):`).
- Sections include their sub-headings (`### POST /receipts` stays inside `## Interfaces`). Signatures are read
  with generics, arrow functions, C# types and modifiers; SQL and type checks are not signatures. HTTP methods
  count only in capitals before a path, and a sentence that denies a boundary ("No database changes.")
  asks for nothing. A test fixture matching `boundary_globs` is no boundary change.
- An edge case states its expected result (an arrow, or a table row), and a one-letter parameter is named
  only as code (`a`, `a = 0`), never by the article "a".
- An id tags the test it is written in or the comments just above it, never the test before. The example
  check reads each test without its comments (block comments too) and docstrings. Numbers are compared the
  ways people write them (`1,000`, `1.000`, `2,5`, `[1,2,3]`, no-break spaces, a Unicode minus); a table
  row's last cell is its expected value; examples with nothing to read are named in the result.
- Git output in another encoding no longer crashes a gate, and nothing in skeleton generation can fail a
  record.

Second round:

- A `# comment` inside a code block no longer ends a section; signatures written in prose
  (`receipt_total(prices)` outside code) must be written as code before the contract is accepted.
- A denial counts only in the same clause or table cell as the boundary word and outside code (`Receipt |
  None`); absolute URLs and "`GET` on `/path`" are endpoints.
- Numbers: inside brackets a comma separates list items, elsewhere `2,5` and `2.5` are decimals and `1,000`,
  `1.000` thousands (never also a list or a one); code literals with suffixes (`5L`, `12.50m`, `2.5f`,
  `5i64`) count; only docstrings are dropped, not text blocks that hold the expected value.
- The spec and the tests are read as UTF-8 whatever the locale; git output is decoded without newline
  translation, so a `\r` in a file name no longer hides the file from the audit and mutation testing.
- An id tags a test from the lines just above it that belong to no earlier test (an enclosing
  `describe("AC-1 …")`, a class docstring); a test's own lines end where its body's braces close, so the
  next test's `describe` or comment is never credited to it. Block comments are read over the whole file.
- Two-letter parameters that are also common words (`to`, `at`, `by`) are named only as code.

Inherent limits, left to mutation testing and reviewers: a test may state the expected value without
asserting it, one weak test may carry several ids, a contract test may still mock the boundary, and a
plain-space `1 000` or a table tuple written like a call (`receipts(id, total)`) is read literally.

## Out of scope

- Running proofs automatically on `ahk record`; the gates name the command that produces the evidence.
- Proving that a contract test really reaches the live boundary; reviewers and the security reviewer judge
  that, and mutation testing still measures it.

## Testing

- Unit: declarations as list and table rows; skeletons per kind and language that fail and count for
  nothing; parameters parsed from Python, TypeScript, Java, Kotlin, Go and Rust signatures; each gate's
  pass and fail paths; example values in and out of comments; mutation presets parsed from recorded output.
- Golden replay: the sample service declares edges, records the contract, and the skeletons appear without
  a command; they are filled; every gate passes.
