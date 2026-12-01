# Greenfield projects: indie and company modes

`ahk init` assumes code exists: it detects stack profiles from build files. A new project has no code and no
stack yet. This spec adds a project `mode` and a greenfield path:

- **company** (default; every existing repo keeps today's behaviour, sizes small / standard and all stages):
  a business spec arrives from the tracker or wiki → the stack is chosen inside the org's tech radar.
- **indie**: one person shipping fast toward a goal → idea planning (lean canvas) → goal and milestones →
  a stack chosen for speed → a lean harness → ship features milestone by milestone.

Both modes share one stack-decision core. Decisions agreed in brainstorming (2026-12-02): skill-driven
(the CLI does only the deterministic parts), profiles plus concrete choices, org tech radar, harness + ADR +
bootstrap command (run only through the action gate), lean SDD for indie, goal + milestones, lean canvas.

## Mode

`.harness/harness.toml` gains `mode = "company" | "indie"` (default `company`; anything else is a
`ConfigError`). For `indie`, `config.load` inserts `core/modes/indie.toml` as a layer right after the kit
defaults, so profiles, org pack, project and user layers still override it.

`stage_overrides` are collected from every layer in order (today a later layer's list replaces an earlier
one), and `stages.load` deep-merges overrides that share an `id`, so a project can adjust a stage the preset
already changed without losing the preset's change.

`core/modes/indie.toml` (data only):

- `features.size = "small"` (one file per feature).
- Disabled stages: `biz-spec`, `epic`, `impact`, `hld`, `technical-solution`, `contract`.
- `story`: `intake = false` (written by the developer with Claude), title "Story, acceptance criteria and
  approach", required sections `Stories`, `Acceptance Criteria`, `Examples`, `Approach`, `Open Questions`.
- `release`: title "Ship", required section `Shipped`, no harvest exit check.
- `review.stack_reviewers = false`: render generates no stack reviewer agents and the AGENTS block lists
  code-reviewer only, with "run security-reviewer when the diff touches auth, payment or personal data"
  (automatic triggering belongs to the review-signals work, group B).

## Indie planning (phase 1)

- `ahk init --mode indie` on a repository where no profile is detected writes `.harness/harness.toml`
  (`version`, `mode = "indie"`), `.harness/idea.md` and `.harness/goal.toml` from templates, never
  overwriting existing files, and prints the next steps.
- `.harness/idea.md` (lean canvas, `##` sections): Problem, Target User, Alternatives, Unique Value,
  MVP Scope, Non-goals, Goal, Riskiest Assumptions, Revenue (optional). The `harness-init` skill fills it
  through a one-question-at-a-time brainstorm.
- `.harness/goal.toml`:

  ```toml
  [goal]
  outcome = "Freelancers send their first invoice in under two minutes"
  metric = "weekly active invoicers"
  target = 50
  deadline = 2027-02-28
  start = 2026-12-02

  [[milestones]]
  id = "M1"
  title = "MVP launch"
  due = 2027-01-15
  features = ["invoice-create", "client-list", "pdf-export"]   # feature ids, priority order
  ```

- `ahk plan check` validates both files and exits non-zero on errors:
  - idea: every required section present and non-empty; MVP Scope has 1–5 bullet items;
  - goal: outcome, metric, target, deadline and start present; dates are TOML dates; at least one
    milestone; milestone ids unique; feature ids safe; M1 has at most 5 features; a milestone due after the
    goal deadline is a warning.
- Progress (`ahk plan status`, also appended to `ahk status`, which no longer fails when no feature is
  active but a goal exists): days left; per milestone shipped / remaining features. A feature is shipped
  when its `release` stage is recorded. Velocity = shipped features ÷ days since `start` (unknown until
  one ships). When the projected finish of the earliest open milestone is after its `due`, print a
  scope-cut suggestion: keep the first `floor(velocity × days left)` remaining features, move the rest
  to the next milestone.
- The session-start digest (`l0`) pins the goal: outcome, metric ≥ target by deadline, days left, and
  the current milestone's progress.

## Stack decision (phase 2, both modes)

- Every profile gains `[choose]`: `platforms` (backend, web, mobile, desktop, cli, library, data),
  `good_for`, `avoid_when`, `bootstrap` (command, empty when the stack has no CLI generator).
- `ahk stack catalog` prints the mode, every profile's name, description, languages and `[choose]`, and the
  org radar when one is set — the input the skill reasons over.
- The skill asks what the spec or idea leaves open (platforms, team skills, scale, hosting, compliance,
  time to market) and writes `.harness/stack.toml` (the decision record; outside `_proposal` so it survives
  `ahk init --accept`):

  ```toml
  profiles = ["web-frontend", "node-ts"]     # kit or org-pack profiles; the first is primary
  [choices]                                  # concrete picks inside the profiles
  framework = "Next.js"
  database = "Postgres (managed)"
  deploy = "Vercel"
  [[options]]                                # alternatives considered
  name = "spring-gradle + React"
  verdict = "rejected"
  reason = "slower to ship alone"
  [rationale]
  drivers = ["Solo developer, MVP in six weeks", "Web first, mobile later"]
  # override_reason = "..."                  # required when anything is on the radar's hold list
  ```

  Criteria differ by mode: indie weighs time to ship, cost (free tiers), managed services and what one
  person can run; company weighs the radar, scale, compliance and the team's skills.
- `ahk stack check`: errors for no profiles, an unknown profile, missing `rationale.drivers`, and (phase 3)
  a radar `hold` item without `rationale.override_reason`; warnings for no rejected alternative and radar `trial` items.
- `ahk init --accept-stack`: runs the check; writes `docs/adr/NNNN-tech-stack.md` (next free number) from
  stack.toml; drafts `.harness/_proposal/` with the chosen profiles in greenfield form (every profile layer
  with its default paths, since no code exists yet) carrying the project's `mode`; records a ledger entry
  (`kind = "decision"`, stage `stack`, candidates = chosen and rejected options, human choice + drivers);
  prints each profile's bootstrap command and the next steps (`ahk init --accept`, then re-run
  `ahk init --profile …` after bootstrapping to fit real paths).
- New gate action `bootstrap` for project generators (`npm|pnpm|yarn|bun create`, `npx create-*`,
  `gradle init`, `spring init`, `composer create-project`, `rails new`, `django-admin startproject`,
  `flutter create`, `cargo new|init`, `dotnet new`, `uv init`, `go mod init`, React Native CLI init), so the
  agent always asks before running one.

## Company specifics (phase 3)

- `ahk init --mode company --spec <link|file>` on a greenfield repository fetches the spec through the
  intake adapters into `.harness/spec/biz-spec.md` (local only, like feature intake snapshots) with the usual
  provenance comment, writes the placeholder `.harness/harness.toml` with `mode = "company"`, and prints the
  next steps. The greenfield placeholder carries `greenfield = true`, which lets `ahk init --accept` replace it. Without `--spec` it explains
  that the company path starts from a business spec.
- Org packs may declare `[stack_radar]` with `adopt`, `trial` and `hold` lists (trusted-only key). Entries
  match profile names and `[choices]` values case-insensitively on word boundaries.

## Out of scope

- Judge-ranked stack candidates; generating the code skeleton; syncing milestones to an external tracker.
- Automatic security-reviewer triggering (group B).
- An org rule forcing `mode = "company"`.

## Tests

Phase 1: indie preset disables the six stages and keeps the rest ordered; preset and project overrides of
the same stage merge; an unknown mode is an error; company repos load unchanged; `init --mode indie` writes the
three files without overwriting; `plan check` catches a missing section, more than five MVP items, a goal
without metric or deadline and duplicate milestone ids; progress reports shipped / remaining, velocity and a
scope-cut suggestion when late; `l0` pins the goal; render skips stack reviewers in indie mode.
Phase 2: catalog lists every profile with `[choose]`; check rejects unknown profiles and missing drivers;
accept-stack writes the ADR, a greenfield proposal with the mode, a ledger decision, and prints bootstrap
commands; the bootstrap gate matches generator commands and not ordinary ones.
Phase 3: `--spec` stores the spec with provenance; radar hold without reason fails, trial warns; a project
cannot set `stack_radar`.
