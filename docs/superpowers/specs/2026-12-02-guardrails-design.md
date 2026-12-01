# Guardrails: L4 of the promotion ladder (group D)

Design §4.3: a rule that is machine-checkable becomes a guardrail — an ast-grep / Semgrep / ArchUnit-style
rule with passing and failing fixtures, run in verify — so enforcement no longer depends on the model
remembering. Agents propose, people adopt; nothing weakens automatically; rules that never fire or keep
being suppressed are proposed for removal. Today feedback proposals only say "guardrail candidate" in prose
and verify has no guardrail step. Decisions taken without a brainstorm round at the user's request
(2026-12-02).

## Rule files

`.harness/guardrails/<id>.toml` are active (protected: agents cannot edit them); `_proposed/` holds drafts the
agent may write; `_retired/` keeps retired rules with their reason.

```toml
id = "no-field-injection"
description = "Constructor injection only; no field @Autowired"
source = "fb-1a2b3c4d"                  # feedback proposal it came from (optional)
engine = "regex"                        # regex (built in, no dependency) | command
paths = ["src/main/**/*.java"]          # globs relative to the repo
pattern = '@Autowired\s+(private|protected|public)'   # every match is a violation
baseline = []                           # fingerprints of violations accepted at adoption (legacy code)

[fixtures]                              # regex rules must prove themselves
bad = ["@Autowired private OrderRepository repo;"]                         # must match
good = ["public OrderService(OrderRepository repo) { this.repo = repo; }"] # must not match

# engine = "command": command = "./gradlew test --tests '*ArchitectureTest'"
#   exit 0 = clean, 1 = violations, anything else = blocked (tool missing, environment)
```

A line containing `harness-ignore: <id>` (in any comment syntax) is skipped and counted as a suppression.
A violation's fingerprint is `<path>:<sha256 of the stripped line>[:12]`, so moving code does not revive a
baselined violation.

## Commands

- `ahk guardrail check [ID]` — validates fixtures (bad must match, good must not), scans, prints
  `path:line: excerpt`, exits 1 on violations or broken fixtures.
- `ahk guardrail new <id> [--from <proposal-id>]` — a draft in `_proposed/` (description from the feedback
  proposal); the agent fills pattern, paths and fixtures.
- `ahk guardrail adopt <id> [--baseline]` — gated (the agent asks first): validates the draft, scans the repo,
  refuses broken fixtures, refuses current violations unless `--baseline` records them, then moves the rule
  to active.
- `ahk guardrail retire <id> --reason <why>` — gated: moves the rule to `_retired/` with the reason.
- `ahk guardrail report` — per active rule: fires and suppressions across verify runs, runs since adoption;
  flags rules that never fired in ten or more runs and rules suppressed three or more times as retirement
  candidates.

## Verify

When active rules exist, `ahk verify` runs a `guardrails` suite after the configured ones: fail on new
violations or broken fixtures, blocked when a command engine cannot run. The suite log lists violations; the
result keeps per-rule counts (fires, suppressed) that `report` reads.

## Wiring

- Protected paths gain `.harness/guardrails/[!_]*.toml`; gate actions gain `guardrail` for
  `ahk guardrail adopt|retire`.
- The feedback digest points guardrail candidates at `ahk guardrail new <id> --from <pid>`.

## Addendum after code review

- Only `<id>.toml` files whose name does not start with `_` and whose `id` matches the file name are active;
  others are reported as broken. A broken file fails the suite without hiding the other rules' results.
- Baselines live in a sidecar `<id>.baseline` (one fingerprint per line); fingerprints carry an occurrence
  index, so baselining one line never accepts later copies of it. `adopt` refuses to replace an active rule or
  adopt a draft whose id differs.
- Suppression needs the exact id (`harness-ignore: <id>` not followed by more id characters).
- The gate also covers `python -m aiharness guardrail adopt|retire` and any Bash command touching
  `.harness/guardrails/` outside `_proposed/`; protected paths cover rules and baselines. Bash remains the
  weakest boundary: a determined agent can still script around a regex gate.
- Lines are split on `\n` only; each line given to the regex is capped at 4000 characters; files larger than
  5 MB are scanned up to that point and logged. Python's `re` has no timeout: a catastrophic pattern can
  still hang verify (rules are human-adopted; known limit).
- `report` uses the latest run's suppression count; command rules are killed as a process group on timeout;
  text values are written as escaped TOML strings; `new --from` an unknown proposal fails; `check` exits 1 on
  blocked rules too.

## Out of scope

Built-in ast-grep / Semgrep engines (use `engine = "command"`), generating rules automatically, the task
regression set for rule changes.

## Tests

Fixture validation; scan with paths, suppressions and baseline; command engine exit codes; verify suite
fail/pass/blocked with per-rule counts; adopt (broken fixtures, existing violations, baseline); retire;
report flags; protected path and gate pattern.
