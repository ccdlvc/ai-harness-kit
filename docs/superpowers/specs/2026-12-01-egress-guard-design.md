# Egress guard for the whole context pack

Design §11.1 promises that the context assembler drops (and logs) anything whose classification may not be
sent to the model provider, and that secrets are filtered before context leaves the machine. Today only RAG
hits are filtered by classification, the drops are silent, and nothing is redacted. This spec closes that gap.

## Exit points (everything that reaches the model)

| Exit | Today |
|---|---|
| `context.prepare` → L1 pointers, `pack.json` | classification on RAG only, no redaction |
| `context.expand` → L2 bodies from `pack.json` | same as above |
| `context.signal_pointers` (hooks) | goes through `prepare` |
| `context.l0` (session start, invariants text) | nothing |
| MCP `knowledge_search`, `memory_recall` | RAG classification only |

## Design

New module `aiharness/egress.py`, the single gate for anything sent to the model.

```python
SOURCE_DEFAULT = {"code": "internal", "rules": "internal", "experience": "internal"}

def guard(repo: Path, cfg: dict, items: list[dict]) -> list[dict]
def text(cfg: dict, s: str) -> str
```

- **Classification** of an item: `item["meta"]["classification"]`, else `SOURCE_DEFAULT[item["source"]]`,
  else `internal`. A classification missing from `[egress]` is **not allowed** (fail closed).
- **Allowed** when the provider (`model_provider`, default `anthropic`) or `*` is in `egress[<class>]`.
- **Not allowed** → the item is replaced by
  `{"id", "source", "title": "[withheld: <class>]", "summary": "", "full": "", "withheld": "<class>"}`
  so the agent knows a relevant source exists and can ask the user. A log entry
  `{"kind": "withheld", "id", "source", "classification", "provider"}` is appended to
  `.harness/context/log.jsonl` — never the content.
- **Allowed** → `summary` and `full` go through `redact(s, sensitive_fields(cfg))`.
- `text()` redacts a free string (L0, MCP text results).

Application points:

1. `context.prepare` calls `guard` after collecting items and before writing `pack.json`, so `expand` and
   `signal_pointers` are covered. `expand` on a withheld item returns
   `withheld: classification <x> is not allowed for provider <p>; ask the user for this source`.
2. `knowledge.search.search` stops dropping by classification; hits keep their `meta`, filtering moves to
   `guard`. The `deprecated` / `archived` status filter stays where it is.
3. MCP `knowledge_search` and `memory_recall` pass their results through `guard`; `context.l0` passes its
   text through `text()`.
4. Experience records may carry `classification`; default `internal`.

## Addendum after security review (2026-12-01)

The first version left gaps, now closed:

- **Trusted floors.** `knowledge.classification` (trusted-only) sets a floor per RAG scope and per context
  source (`code`, `rules`, `experience`, `default` for free text). A document's own class can only raise it.
  A hit's scope is the directory it was found in (symlinked scope directories included), not front matter.
- **Judge egress.** `judge.get()` wraps any backend whose URL is not loopback in `judge.Guarded`: all strings
  are redacted and free text must be allowed for the judge's `provider` (`judge.llm.provider`,
  `judge.kev.provider`, trusted-only). This covers the gate hook, stage exit checks, MCP judge tools and
  experience promotion. RAG chunks and experience candidates the judge's provider may not receive are not
  sent; RAG chunks stay as `unverified`.
- **Other exits and edge cases.** CLI `memory recall` is guarded; placeholders use an opaque id; items
  already withheld are not guarded again; `l0` classifies the invariants; empty or unknown classes and
  unknown scopes fail closed; RAG index rows whose file is gone are skipped.

## Out of scope

- Ledger and log redaction (already done).

## Tests (`tests/test_egress.py`)

1. A `confidential` RAG hit becomes a placeholder and a `withheld` log entry, with no content in the log.
2. A secret inside an experience record or graph output is redacted in the pack and in `expand`.
3. An unknown classification is withheld.
4. `expand` on a withheld item returns the withheld message.
5. MCP `knowledge_search` output is guarded.
6. An org-pack sensitive field (`nationalId: 123`) is redacted.
7. `l0` redacts a secret written in the invariants file.
