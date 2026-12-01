# Greenfield Modes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** `mode = company | indie`, indie planning (idea → goal → milestones → progress), a shared stack-decision
core (catalog → stack.toml → check → ADR + greenfield proposal + ledger + bootstrap gate), company spec intake and
org tech radar.

**Architecture:** data-first. The indie mode is a config layer (`core/modes/indie.toml`); planning lives in a new
`aiharness/plan.py`; the stack decision in a new `aiharness/stack.py`; `init`, `cli`, `config`, `stages`,
`context.l0` gain small hooks. Skills carry the conversational parts.

**Spec:** `docs/superpowers/specs/2026-12-02-greenfield-modes-design.md`.
Run tests: `PYTHONPATH=.:tests python3.12 -m unittest discover -s tests`.

## Phase 1 — modes and indie planning

- [x] **T1 mode layer** — `config.load`: validate `mode`, insert `core/modes/indie.toml` after defaults, collect
  `stage_overrides` from all layers; `stages.load`: deep-merge overrides sharing an id. Tests (`tests/test_modes.py`):
  indie disables the six stages, remaining order intact; preset + project override of `story` merge; unknown mode
  raises `ConfigError`; company stage ids equal the base.
- [x] **T2 lean review** — `review.stack_reviewers = false` → `init.render` skips stack reviewer agents and
  `agents_block` lists code-reviewer + the security-reviewer reminder. Test: indie + spring-gradle renders no
  `java-reviewer.md`.
- [x] **T3 greenfield indie init** — templates `core/templates/idea.md`, `core/templates/goal.toml.tmpl`;
  `ahk init --mode indie` with no detected profile writes `.harness/harness.toml`, `idea.md`, `goal.toml` without
  overwriting. Test.
- [x] **T4 plan module** — `aiharness/plan.py`: `check(repo) -> (errors, warnings)`, `progress(repo, today)`,
  `progress_text`, `goal_line`; CLI `ahk plan check|status`; `ahk status` falls back to goal progress; `l0` pins
  the goal. Tests: check failures (missing section, > 5 MVP items, goal without metric/deadline, duplicate
  milestone ids), progress (shipped/remaining, velocity, scope cut when late), l0 line.

## Phase 2 — stack decision

- [x] **T5 profile `[choose]` + catalog** — add `[choose]` to all profiles; `aiharness/stack.py::catalog(repo)`;
  `ahk stack catalog`. Test: every profile has `[choose]` with known platforms; catalog lists all profiles.
- [x] **T6 stack check + accept** — `stack.check(repo)`, `stack.accept(repo)` (ADR, greenfield proposal with
  mode, ledger decision, bootstrap list); `init.propose(..., greenfield=True, mode=...)`; CLI `ahk stack check`,
  `ahk init --accept-stack`. Tests.
- [x] **T7 bootstrap gate** — new `[[gate_actions]] name = "bootstrap"`. Test: generator commands match,
  ordinary commands do not.

## Phase 3 — company

- [x] **T8 company spec intake** — `ahk init --mode company [--org NAME] --spec <src>` → `.harness/spec/biz-spec.md` with
  provenance; without `--spec`, an explanation. Test with a file spec.
- [x] **T9 tech radar** — `stack_radar` trusted-only; `stack.check` hold without `override_reason` → error, trial →
  warning; catalog shows the radar; example org pack. Tests incl. project cannot set it.

## Docs and skills

- [x] **T10** — `harness-init` skill greenfield branch (indie brainstorm, company spec, stack Q&A per mode,
  stack.toml, commands); `sdd-harness` indie notes (milestone-first, scope cuts, security reminder);
  `profiles/README.md` `[choose]` schema; README; design §7.4.
