# External knowledge and runtime sources (group E)

Design §5 and §5.2 route context from the company wiki, other repositories (contracts, merged code graph),
git history (files that change together) and the running system (APM). Today the company scope is filled
by hand, nothing gathers other repositories, `graph.co_change` is never called and `[observability]` is never
read. Decisions taken without a brainstorm round at the user's request (2026-12-02).

## Company wiki into the `company` scope

- `ahk knowledge add --source <url> --revision <rev> [--title T] [--classification C] < page.md` — for pages
  the agent fetched through an MCP server (Atlassian, GitHub): written to `rag/company/<org>/<slug>.md` with
  front matter (`id`, `scope = "company"`, `source`, `source_version`, `last_synced_at`, `status = "active"`,
  `authority = "official"`, optional `classification`). The same source replaces its file; an older or equal
  revision leaves it alone.
- `ahk knowledge sync` — with tokens: Confluence CQL search over the org pack's `[knowledge.wiki]` spaces and
  keywords (`AHK_WIKI_URL`, `AHK_WIKI_USER`, `AHK_WIKI_TOKEN`, host-bound like every credential), pages changed
  since the last sync, storage HTML → text, written the same way; the last sync time is kept per org.
- Both run text through the egress redaction before writing; the company floor classification applies on
  retrieval as usual.

## Other repositories: the `cross` scope

- User config `[cross] repos = ["~/code/order-service", …]` (paths are personal) lists sibling repositories.
- `ahk knowledge cross` copies each repository's `docs/contracts/*.md` into `rag/cross/<org>/<repo>/` (front
  matter: scope cross, source = repo path, source_version = its HEAD commit) and, when graphify is installed
  and the repositories have `graphify-out/graph.json`, runs `graphify merge-graphs … --out
  rag/cross/<org>/merged-graph.json`.
- Context for `discovery` tasks queries the merged graph (`graphify query --graph …`) as a `code` item.

## Files that change together

- For `debug`, `refactor` and `review` tasks, the context pack adds co-change pointers (`graph.co_change`) for
  the files named in the query or, with an active feature, its first changed files: "usually changes with
  a.py (5×), b.py (3×)".

## Runtime (APM)

- Org pack `[observability] apm = "datadog"`, `site = "datadoghq.com"` (trusted-only); keys from
  `AHK_DD_API_KEY` / `AHK_DD_APP_KEY`; service = `service` in harness.toml, else the repository name.
- `ahk context prepare … --live` (and the MCP `context_prepare` `live` flag) adds, for `debug` tasks, the
  service's recent error logs (Logs Search API, last 60 minutes, at most 10) as `runtime` items. Read-only.
- Runtime items pass the egress guard like everything else (`runtime` floor in `knowledge.classification`,
  default `internal`, plus redaction). No keys or an unreachable API: no runtime items, a `runtime_unavailable`
  log entry, never an error.

## Addendum after security review

- Redirects to another host or scheme keep only harmless headers (allow-list), so no credential — whatever
  its header name — follows a redirect; this applies to every adapter using `http_open`.
- Redaction also covers quoted keys and values (`"card_number": "…"`, `'ssn': '…'`).
- `knowledge add`: one file per wiki page id (else URL + hash), numeric revisions compare as numbers and any
  other different revision replaces, a stored classification survives a later revision without one, empty
  text or an interactive stdin is refused. `sync` saves its position only after a complete run, one day early,
  per spaces/keywords, and reports HTTP failures as errors.
- `cross` follows no symlink out of a repository, skips files over 1 MB, rebuilds each repository's folder
  (named with a path hash) and removes folders of repositories no longer listed; the merged graph is
  classified under the `cross` floor.
- Runtime: an untrusted `service` name falls back to the repository name; server errors and odd JSON yield
  no items. Invariants come first in a context pack; co-change normalizes absolute paths and, when the task
  names no file, uses the working tree's changed files.

## Out of scope

Other APM vendors (the adapter is one function; add more when needed), OTel collectors, continuous sync
daemons, wiki types other than Confluence for `sync` (`add` works for any source).

## Tests

`knowledge add` (front matter, replacement by revision, redaction); `sync` against a fake Confluence (pages
written, second run unchanged, credentials host-bound); `cross` copies contracts and skips the graph merge
without graphify; co-change pointers; `--live` with a fake Datadog (items guarded and redacted; unavailable →
logged, no items); trusted `observability`.
