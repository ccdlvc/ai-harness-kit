---
name: intake
description: "Imports business spec, epic and story for a feature from tracker/wiki links or pasted text and normalizes them into stage artifacts without inventing requirements. Use when the user pastes Jira/Confluence/GitHub links, says 'import the ticket', 'intake', or a feature's intake stages are pending."
---

# Intake: import, don't author

Business spec, epic and story are owned by product. The developer imports them.

1. Fetch and snapshot:
   ```bash
   harness intake <ID> --from <link> [--from story=<link>]   # adapters: jira, confluence, github, url, file
   harness intake <ID> --paste story < story.txt            # when no token/adapter is available
   ```
   Snapshots with their revision land in `<feature>/intake/`; the stage artifact gets a skeleton
   with a `normalize from:` marker.
2. Normalize each artifact from its snapshot:
   - Copy requirement text faithfully; mark every line with its source (`(src: intake/story-1.md)`).
   - Story: give every acceptance criterion an id (`- AC-1: ...`) and one concrete example under
     `## Examples`. If the source has no example, write the question instead of inventing one.
   - Never fill gaps with assumptions. Record them:
     `harness question add <ID> --text "..." --owner product --affects <stage>`.
     The developer may continue with an explicit assumption: `harness question assume <ID> --qid Q1 --text "..."`.
3. `harness record <ID> --stage biz-spec|epic|story`. The checks require unique AC ids and an example per AC.
4. When the source changes later: `harness intake <ID> --refresh` re-fetches; changed revisions make the
   stage and everything after it stale.
