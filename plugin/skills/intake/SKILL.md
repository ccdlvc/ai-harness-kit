---
name: intake
description: "Imports business spec, epic and story for a feature from tracker/wiki links or pasted text and normalizes them into stage artifacts without inventing requirements. Use when the user pastes Jira/Confluence/GitHub links, says 'import the ticket', 'intake', or a feature's intake stages are pending."
---

# Intake: import, don't author

Business spec, epic and story are owned by product. The developer imports them.

1. Fetch and snapshot. Prefer an MCP server already connected to this session (Atlassian, GitHub, …):
   fetch the page or issue with it, then hand the text over with its URL and revision
   (Confluence version number, Jira `updated` timestamp, …):
   ```bash
   ahk intake <ID> --paste biz-spec --source <link> --revision <rev> < page.md   # fetched via MCP
   ahk intake <ID> --from <link> [--from story=<link>]   # no MCP: CLI adapters, need AHK_TRACKER_* / AHK_WIKI_* env
   ahk intake <ID> --paste story < story.txt            # plain paste, no source
   ```
   Company knowledge that is not this feature's spec (a business rule page, a cross-team contract) goes to
   the shared index instead: `ahk knowledge add --source <link> --revision <rev> --title "…" < page.md`.
   A design the developer already wrote elsewhere (impact analysis, technical approach, implementation
   plan, contract) is imported the same way into its stage: `--from hld=docs/approach.md`, or
   `--paste technical-solution --source <link> --revision <rev>`. The stage is still normalized into its
   required sections and recorded like an authored one.
   Snapshots with their revision land in `<feature>/intake/`; the stage artifact gets a skeleton
   with a `normalize from:` marker.
2. Normalize each artifact from its snapshot:
   - Copy requirement text faithfully; mark every line with its source (`(src: intake/story-1.md)`).
   - Story: give every acceptance criterion an id (`- AC-1: ...`) and one concrete example under
     `## Examples`. If the source has no example, write the question instead of inventing one.
   - Never fill gaps with assumptions. Record them:
     `ahk question add <ID> --text "..." --owner product --affects <stage>`.
     The developer may continue with an explicit assumption: `ahk question assume <ID> --qid Q1 --text "..."`.
   - List every interface the story provides or consumes (an API, an event, a shared schema) with the place of
     its contract. An interface with no contract in the snapshots, the repository or the shared index is a
     question, never an assumed endpoint or field: an assumed one passes your tests and fails against the real
     service.
   - A line you add that no snapshot holds (a scope line, a constraint, an example) ends with `(added)`, so a
     reader can tell the owner's words from yours.
3. Before recording the story, show the developer every `(added)` line, every assumption and every interface
   without a source, in one list, and record only after they agree with each. A list with nothing in it is said
   to be empty, not skipped. For each later stage, think what it would have to ask the owner, and ask it now
   as a question (`ahk question add`), while the story is still open.
4. `ahk record <ID> --stage biz-spec|epic|story`. The checks require unique AC ids and an example per AC.
5. When the source changes later: `ahk intake <ID> --refresh` re-fetches CLI sources and lists the
   MCP sources; re-fetch those through MCP and paste again with the same `--source`. A new revision
   updates the snapshot and makes the stage and everything after it stale.
