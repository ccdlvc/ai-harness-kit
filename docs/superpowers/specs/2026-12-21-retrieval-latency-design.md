# Retrieval within a time budget, and context packs with ids

Feature `retrieval-latency` (roadmap E). Decisions by the developer, 2026-12-21.

## Problem

- A search synced every changed docs directory inline (up to 120 s each), then queried (up to 120 s); any
  failure fell back to the keyword engine without saying so.
- `indexed.json` was read, changed and written without a lock, so two searches could both sync a directory
  and the later write dropped the earlier record. A timeout stopped `npx` but not the `node` it started.
- A context pack was one file per repository (two with hooks): the next prepare, from any session or hook,
  replaced it, and `expand` of the earlier items failed. `expand` returned bodies as classified when cached.

## Search

- One deadline per search: `[knowledge] query_budget_seconds` (default 10, at most 120) from its start. The sync of each
  directory and the query take their timeouts from what is left; no sync starts once nothing is left.
- The inline sync takes `<harness home>/rag/sync.lock` (`fcntl.flock`, non-blocking). Held elsewhere: no
  sync, query the index as it is; a directory that never finished a sync goes to the keyword engine
  (`sync_busy`). `ahk knowledge index` waits for the lock and has no budget (1800 s per directory, as before).
  `indexed.json` is only written under the lock. No `fcntl` (Windows): no lock, as for the feature state.
- A RAG call runs in the RAG's own folder, with `npx --prefix` pointing there: the opened
  repository's `node_modules` and `.npmrc` are not used.
- A RAG call runs in its own process group; on a timeout or any other exception (Ctrl-C too) the group is
  killed, `node` included. SIGTERM of `ahk` stops it too (since 0.8.1); SIGKILL of `ahk` itself still leaves a running sync behind.
- A sync stopped at the deadline is recorded as a failed sync of that directory ("sync stopped at the query
  budget; run: ahk knowledge index"): `ahk doctor` shows it, and it is retried after the usual back-off or
  when the files change. Until then the next searches query the existing index if the directory ever finished
  a sync; if not, the index does not hold it and the keyword engine answers (`sync_timeout`, or `sync_error`
  when the sync failed for another reason).
- `search.find` returns the hits and `{"engine": "rag" | "keyword", "fallback": …}`; `fallback` is null
  exactly when the RAG answered. Reasons: `not_installed`, `sync_busy`, `sync_timeout`, `sync_error`, `query_timeout`,
  `query_error`, and `requested` when the caller asked for the keyword engine (hooks). `search` keeps its
  list-only signature; `search_guarded` returns the info as a third value.
- The prepare result carries it as `retrieval`, its log line as `engine` / `fallback`, and the pack header
  says `keyword search (<reason>)` when the RAG should have answered and did not.

## Packs

- Every recorded prepare (hooks too) writes `.harness/context/packs/<id>.json`, id `p` + six hex digits from
  the time, the process and the query. The header names it: `expand with: ahk context expand <id> --pack <id>`.
- Each write prunes: the 50 newest packs of hooks and the 50 newest others stay, none older than 24 hours (constants, not
  configuration; counted together before 0.8.1). It works
  from one listing and touches pack files only; a `packs` directory outside the repository is refused.
- `expand <item> --pack <id>` reads that pack only; a malformed id is refused, a missing or older one is
  `pack <id> expired; run: ahk context prepare`. Without `--pack`: the newest fresh pack holding the item,
  then the `pack.json` / `pack-signal.json` of earlier versions (read, never written).
- A pack entry keeps the source, scope(s) and the document's own classification, so `expand` runs the egress
  guard again with the current rules, for the stored classification and the one the document has now: newly denied → the withheld message; sensitive fields masked again.
  An entry of an earlier version has no scope and is withheld when it came from the RAG (fail closed).

## Measuring

- `ahk eval retrieval --runs N` runs each case N times: per case `prepare_p50` / `prepare_p95`; overall the
  same for prepare and expand (the guard pass `expand` makes), `engines` and `fallbacks` counts. Scores are
  averaged over the runs, so one run gives what it gave before.
- `examples/retrieval-corpus/` is the fixed corpus: 20 synthetic documents, 12 cases.
- Measured on the maintainer's machine with mcp-local-rag 0.23.3, 3 runs, before and after the change:
  see the feature's implementation section. On this corpus a sync takes about a second, far below the budget,
  so the budget changes the tail only when the RAG is slow or hangs (a large tree, a cold `npx`). The 20%
  lower p95 of the roadmap is reported, not a gate.

## Not done

A background sync; the RAG in hooks; a lock on Windows; a real RAG in CI (a fake `npx` stands in:
`tests/fake_rag.py`).
