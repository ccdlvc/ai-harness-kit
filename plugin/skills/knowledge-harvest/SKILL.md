---
name: knowledge-harvest
description: "Release-stage knowledge harvest: routes what a feature taught (ADRs, contracts, knowledge gaps, experience, feedback proposals) to the right place — project docs in the PR, company drafts on the user's own wiki page, experience to the memory store. Use at the release stage or when the user says 'harvest', 'capture what we learned', 'update docs/RAG'."
---

# Knowledge harvest

RAG is an index; knowledge is written to its source, then re-indexed.

1. `ahk knowledge harvest <ID>` writes `<feature>/knowledge-delta.md` and drafts project files
   (`docs/adr/NNNN-*.md` from the technical solution, `docs/contracts/<ID>.md` from the contract).
2. For each item decide with the user:
   - **[project]** — review the generated doc; it ships in the same PR as the code.
   - **[company]** knowledge gap — write `harvest/company-<topic>.md` (business rule or cross-team fact,
     with sources), then `ahk knowledge publish <ID>`: it is redacted and published under the
     user's own proposal page for the owner to promote. Never write into team spaces directly.
   - **[question]** — still open: leave it with its owner.
   - **[experience]** — `ahk memory promote --id <ID> --name <a> --name <b>` (review them together, promote in
     one call); evidence is mandatory
     (passing test result, commit, incident link). Without evidence it is dropped, by design.
     Word it for the next, unrelated feature: no feature id, criterion id, ticket or date in it, and about a kind
     of code (a layer, a concern), not one class or endpoint. A lesson that would not change how another feature
     is built is a fact about this one: it belongs in the project docs. When one on the same concern exists
     (`ahk memory recall --query "<area>"`), sharpen that one instead of adding a second.
   - **[feedback]** — `ahk feedback decide <pid> accept|reject`.
3. Mark each line `[x]` or `[skip: reason]`. `ahk record <ID> --stage release` succeeds only when no
   `[ ]` remains.
4. Weekly: `ahk feedback review --scope stack` for proposals that affect several repos, and
   `ahk memory propose` to share proven experience with the team via PR.
