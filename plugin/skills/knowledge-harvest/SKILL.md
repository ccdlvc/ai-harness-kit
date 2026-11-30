---
name: knowledge-harvest
description: "Release-stage knowledge harvest: routes what a feature taught (ADRs, contracts, knowledge gaps, experience, feedback proposals) to the right place — project docs in the PR, company drafts on the user's own wiki page, experience to the memory store. Use at the release stage or when the user says 'harvest', 'capture what we learned', 'update docs/RAG'."
---

# Knowledge harvest

RAG is an index; knowledge is written to its source, then re-indexed.

1. `harness knowledge harvest <ID>` writes `<feature>/knowledge-delta.md` and drafts project files
   (`docs/adr/NNNN-*.md` from the technical solution, `docs/contracts/<ID>.md` from the contract).
2. For each item decide with the user:
   - **[project]** — review the generated doc; it ships in the same PR as the code.
   - **[company]** knowledge gap — write `harvest/company-<topic>.md` (business rule or cross-team fact,
     with sources), then `harness knowledge publish <ID>`: it is redacted and published under the
     user's own proposal page for the owner to promote. Never write into team spaces directly.
   - **[question]** — still open: leave it with its owner.
   - **[experience]** — `harness memory promote --id <ID> --name <candidate>`; evidence is mandatory
     (passing test result, commit, incident link). Without evidence it is dropped, by design.
   - **[feedback]** — `harness feedback decide <pid> accept|reject`.
3. Mark each line `[x]` or `[skip: reason]`. `harness record <ID> --stage release` succeeds only when no
   `[ ]` remains.
4. Weekly: `harness feedback review --scope stack` for proposals that affect several repos, and
   `harness memory propose` to share proven experience with the team via PR.
