# Local monitor (`ahk monitor`)

One local page that answers: which projects use the harness, where each feature is in its flow, what is
blocked or failing, how indie goals are tracking, and how many tokens each project, feature and stage
consumed. Everything comes from files already on the machine; nothing leaves it. Decided without a
brainstorm round at the user's request (2026-12-02).

## Sources

- **Projects**: `~/.ai-harness/projects.json` (written by `ahk init`, `render`, `feature-init`), plus every
  working directory found in Claude Code transcripts (`~/.claude/projects/*/*.jsonl`, the `cwd` field). A
  directory with `.harness/harness.toml` is a harness project; others are listed as "Claude Code only"
  (tokens, no flow). `AHK_CLAUDE_PROJECTS` overrides the transcript directory (tests).
- **Flow**: per project, every feature's state (stage, recorded/total stages, size, open questions, latest
  verify outcome), the goal progress for indie projects, ledger outcome counts, and event counts for the
  last 7 days (verify failures, gate asks/blocks, review rounds and escalations, features done).
- **Tokens**: assistant messages in session transcripts and their subagent transcripts. A message is
  written once per content block with the same usage, so usage is counted **once per message id**.
  Aggregates per project per day and per model: input, output, cache creation, cache read; sessions;
  last activity. Parsed results are cached per transcript file (size + mtime), so reloads are cheap.
- **Tokens per feature and stage**: a token spent at time *t* in a harness project belongs to the first
  `stage_recorded` event at or after *t* (the stage that work was producing); after the last recorded
  event it belongs to the active feature's current stage. An approximation, labelled as such.
- **Decision gate** (added 2026-12-14): ledger entries per kind; `kind = "gate"` decisions (allow / ask_user /
  block) in total and per local day; actions that stopped for a person, from `gate_ask` / `gate_block` events.
- **Context savings** (added 2026-12-14): `.harness/context/log.jsonl`. A pack logs `tokens` (pointers
  injected) and `full_tokens` (what the kept items' bodies would have cost); an expansion logs the body's
  `tokens`. Saved = bodies − pointers − expansions, per local day. A lower bound; packs logged before
  `full_tokens` existed are counted but not measured.
- **With and without the kit**: harness projects against Claude Code only projects on tokens per session,
  output per session, tokens per message and cache hit rate (all time). Not a controlled comparison; the
  page says so.
- **Cost** is shown only when the user configures prices (`[monitor.prices."<model prefix>"]` with
  `input`, `output`, `cache_write`, `cache_read` per million tokens): prices change, so none are built in.

## Server

- `ahk monitor [--port 8765] [--no-open]` serves on `127.0.0.1` only: `/` (one HTML page, inline CSS and JS,
  no CDN, theme-aware, works at phone width) and `/api/summary`, read-only. Requests whose `Host` is not
  `127.0.0.1:<port>` or `localhost:<port>` are refused (DNS rebinding). One summary is computed at a time
  and reused for 10 s; every response carries a strict CSP, `nosniff` and `frame-ancestors 'none'`.
- Resilience (after review): an unreadable project, feature state, cache file or transcript line costs
  only its own row or line, shown with the error; the project registry is best effort and never fails
  `ahk init`. A working directory belongs to its nearest repository; a submodule or linked worktree to the
  repository its `.git` file points into. Days are the user's local days.
- `ahk monitor --html <file>` writes a self-contained snapshot instead of serving.

## Out of scope

Remote or multi-user dashboards, writing anything from the page, Claude usage outside Claude Code transcripts.

## Tests

Project discovery (registry + transcript cwd, harness vs Claude-only); token aggregation with duplicate
message lines and subagent transcripts; per-feature/stage attribution from events; cache reuse; flow summary
(features, goal, ledger, events); cost only with prices; server: summary JSON, unknown project id rejected,
foreign Host rejected; HTML snapshot contains the data.

## 2026-12-28: tool timings and the support summary

- **Sources.** Usage also reads the tool calls of a transcript and their results: per tool the calls, the failed
  results and the time from a call to its result (a wait over 24 hours counts as none). Names and numbers only.
- **Server.** `ahk monitor --support` prints JSON for this repository and serves nothing. It is the one output
  meant to be handed to someone else, so it holds only: the `ahk` version, token totals per model, sessions,
  messages, the tool numbers, and per feature its id, stage, size, counts and verify outcome. One-word tool names
  (as built-in tools are) and published `claude-` model ids are printed; MCP tools are summed as `mcp` and every
  other name as `other`, because a name can hold a path or a server someone named. A feature field that is not
  what the harness writes (an id or stage outside its safe pattern) is left out. No prompt, file content, title
  or path. Feature ids are text a person chose; they are printed because a helper needs them to name a feature.
- **Tests.** `tests/test_skill_review_aids_acceptance.py` (AC-12).
