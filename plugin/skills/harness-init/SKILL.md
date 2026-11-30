---
name: harness-init
description: "Sets up the harness in a repository: runs `harness init`, then refines the drafted .harness/_proposal (layers, verify suites, matrix, invariants) by reading the code, and asks the user to accept. Use when the user says 'set up the harness', 'harness init', 'onboard this repo', or a repo has no .harness/harness.toml."
---

# Initialize the harness in a repository

1. `harness init` — detects the stack profile and writes a draft to `.harness/_proposal/`
   (`harness.toml`, `invariants.md`, `PROPOSAL.md`). Nothing is applied yet.
2. Refine the draft by reading the repo (use `graphify query` / `explain` if `graphify-out/` exists):
   - **Layers:** each layer's `paths` must cover the code it owns; add missing layers; remove empty ones.
     Keep layer ownership disjoint where possible.
   - **Verify:** suites and the exact commands the team runs in CI; add a `[matrix]` for variants
     (tenants, regions, brands) and use `"suite:${matrix.<name>}"` entries.
   - **Invariants:** rules a reviewer would block on — migration immutability, masking of sensitive
     fields, contract compatibility, variant-specific behaviour, dependency policy. One line each.
   - **Org:** if the organization has an org pack, set `org = "<name>"` (`harness org add <git-url> --name <name>`).
3. Show the user a short summary of the draft and the open choices. On approval:
   `harness init --accept` then `harness render`.
4. Finish with `harness doctor` and report the tier. Suggest building the code graph with `/graphify`
   if it is missing, and `harness install rag|kev` for the optional tiers.

Never write organization names, hosts, tickets or customer data into kit files; they belong in the
repo's `.harness/` or the private org pack.
