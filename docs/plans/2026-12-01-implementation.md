# Implementation plan — ai-harness-kit v0.1

Source design: `docs/design/architecture.md`. Decisions taken autonomously follow
the design's recommended options.

## Constraints

- Python ≥ 3.11 standard library only (`tomllib`); no runtime dependencies.
- Package `aiharness/` (not `harness/`, to avoid clashing with old prototypes).
- User home: `~/.ai-harness/` (override with `AI_HARNESS_HOME`) — config, rag scopes, experience, ledger cache, kev checkout.
- Organization-neutral: placeholders only; nothing from any real company.
- Tests: `python3 -m unittest discover -s tests`; every module has tests; golden replay over `examples/sample-service`.

## Tasks (in order)

| # | Module | Delivers | Tests |
|---|---|---|---|
| 1 | `util`, `config` | TOML loading, layered merge (`extends`: stack/org), user config, paths | merge order, extends resolution |
| 2 | `stages`, `checks` | `core/stages.toml`, ordering, downstream, deterministic exit checks | order, stale propagation, each check |
| 3 | `feature` | feature-init (sizes), record (checks + judge), check --before, status/resume, questions, stale | lifecycle end to end |
| 4 | `judge` | interface, `none` / `kev` (System One) / `llm` (Anthropic API) backends, `auto`, ledger | fake HTTP server, fallbacks |
| 5 | `intake` | `--from` adapters: file, url, jira, confluence, paste; snapshot + revision; refresh → stale | file + fake HTTP |
| 6 | `knowledge` | frontmatter, scope dirs, search (mcp-local-rag CLI or built-in keyword fallback), filter, harvest, redaction, personal-page publish | search fallback, filters, harvest, redaction |
| 7 | `graph` | graphify wrapper, symbol existence | stub graph.json |
| 8 | `context` | router (stage × task type × signals), budgets, L0/L1/L2, expand, log | routing, budget fit |
| 9 | `experience` | records, capture, promote guards, dedupe, recall, decay, propose proven | guards, dedupe, decay |
| 10 | `feedback` | correction detection, classification, clustering, proposals, digest | detection, thresholds |
| 11 | `verify` | suites from profile + matrix, result.json, blocked vs fail | pass/fail/blocked |
| 12 | `init`, `doctor`, `install` | detect, scaffold, heuristic proposal, render agents / AGENTS.md / .mcp.json / .gitignore; tiers; installers (dry-run) | render idempotent, detect |
| 13 | `events`, `notify`, `evals` | events.jsonl, metadata-only Slack/Telegram, metrics + regression run | allowlist, metrics |
| 14 | `hooks`, `mcp_server` | Claude Code hook entrypoints, stdio MCP server | hook JSON contracts, MCP handshake |
| 15 | plugin, profiles, templates | skills, 7 role agents, hooks.json, marketplace; spring-gradle / python / node-ts / generic | parse all TOML/JSON |
| 16 | sample, CI, README, LICENSE, install.sh | golden replay, GitHub Actions, docs | golden replay |

## Status (2026-12-01)

All 16 tasks implemented; `PYTHONPATH=.:tests python3 -m unittest discover -s tests` green, including the
golden replay. Smoke-tested read-only on a real Spring/Gradle repo (profile detected, tier
core+knowledge+judge) and against a live Kev server (gate → ask_user/block, rank).

Deliberately not done (needs the user):
- No `git push`, no GitHub repository, no real install into `~/.local/bin` or Claude Code.
- No migration of an existing hand-made harness (design §9.1) — it removes files, so it waits for review.
- The upstream `harness` meta-skill was not vendored: `harness-init` covers its role for now.
