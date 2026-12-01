---
name: harness-init
description: "Sets up the harness in a repository: runs `ahk init`, then refines the drafted .harness/_proposal (layers, verify suites, matrix, invariants) by reading the code, and asks the user to accept. For a new project with no code yet it plans first: indie (idea → goal → milestones) or company (business spec), then chooses the tech stack with the user. Use when the user says 'set up the harness', 'ahk init', 'onboard this repo', 'start a new project', 'I have an app idea', or a repo has no .harness/harness.toml."
---

# Initialize the harness in a repository

## New project (no code yet)

`ahk init` says "No stack detected" on an empty repository. Ask which kind of project this is:

- **indie** — one person shipping fast toward a goal: `ahk init --mode indie`.
- **company** — a team building from a business spec:
  `ahk init --mode company --org <org-pack> --spec <tracker-or-wiki-link|file>` (`--org` makes the org's
  tech radar, gates and stages apply from the start; register it first with `ahk org add`).

**Indie: plan the idea.** Brainstorm `.harness/idea.md` with the user, one question at a time, in this
order: Problem → Target User → Alternatives → Unique Value → MVP Scope (at most 5 must-have features) →
Non-goals → Goal → Riskiest Assumptions → Revenue (optional). Push back on scope: anything not needed to
reach the goal goes to Non-goals or a later milestone. Then fill `.harness/goal.toml`: `outcome`, `metric`,
`target`, `deadline`, `start`, and milestones — M1 is the MVP, its `features` are short feature ids
(`invoice-create`) in priority order. Run `ahk plan check` until it is clean.

**Both: choose the stack.** Read the idea or `.harness/spec/biz-spec.md`, run `ahk stack catalog`, then ask
what is still open (at most four questions per round, multiple choice): target platforms, the skills of
whoever builds it, expected scale and latency, hosting and budget, compliance or sensitive data, time to
market. Weigh by mode:

- indie: time to first release, cost (free tiers), managed services over self-hosting, what one person can run;
- company: the org tech radar shown by the catalog (adopt first; trial needs a reason; hold needs
  `rationale.override_reason`), scale, compliance, the team's skills.

Recommend one option and one or two alternatives with trade-offs; let the user decide. Write
`.harness/stack.toml` (`profiles`, `[choices]` for framework / database / messaging / deploy, `[[options]]`
for the alternatives with `verdict` and `reason`, `[rationale] drivers`), run `ahk stack check`, and on
approval `ahk init --accept-stack`: it writes the ADR, a greenfield proposal and the ledger decision, and
prints the bootstrap command. Run that command only after the user approves it (the bootstrap gate asks).
Then `ahk init --accept`, `ahk render`, and continue with step 4 below.

First features: indie → `ahk feature-init <id> --title "..."` for each M1 feature, in order; company →
`ahk feature-init <TICKET> --from .harness/spec/biz-spec.md`.

## Existing code

1. `ahk init` — detects every matching stack profile (`profiles/README.md`; a monorepo gets one primary
   stack plus `stacks = [...]`, secondary layers and suites prefixed with the stack name) and writes a draft to `.harness/_proposal/`
   (`harness.toml`, `invariants.md`, `PROPOSAL.md`). Nothing is applied yet.
2. Refine the draft by reading the repo (use `graphify query` / `explain` if `graphify-out/` exists):
   - **Layers:** each layer's `paths` must cover the code it owns; add missing layers; remove empty ones.
     Keep layer ownership disjoint where possible.
   - **Verify:** suites and the exact commands the team runs in CI; add a `[matrix]` for variants
     (tenants, regions, brands) and use `"suite:${matrix.<name>}"` entries.
   - **Invariants:** rules a reviewer would block on — migration immutability, masking of sensitive
     fields, contract compatibility, variant-specific behaviour, dependency policy. One line each.
   - **Expertise:** add repo-specific conventions to a layer's `expertise` (frameworks and versions in use,
     architecture pattern, error envelope, naming); keep the profile's stack expertise unless it is wrong here.
   - **Test kinds:** make every `[test_kinds.*]` point at a suite the repo can run (UI / e2e need a
     simulator, browser or emulator command); drop kinds the repo does not have.
   - **Reviewers:** keep the stack reviewers; add focus items for repo-specific risks.
   - **Org:** if the organization has an org pack, set `org = "<name>"` (`ahk org add <git-url> --name <name>`).
3. Show the user a short summary of the draft and the open choices. On approval:
   `ahk init --accept` then `ahk render`.
4. Finish with `ahk doctor` and report the tier. Suggest building the code graph with `/graphify`
   if it is missing, and `ahk install rag|kev` for the optional tiers.

Never write organization names, hosts, tickets or customer data into kit files; they belong in the
repo's `.harness/` or the private org pack.
