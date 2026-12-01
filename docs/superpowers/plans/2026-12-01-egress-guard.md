# Egress Guard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every piece of context sent to the model passes one gate that withholds disallowed classifications (with a placeholder and a log entry) and redacts secrets.

**Architecture:** New `aiharness/egress.py` with `guard()` (items) and `text()` (free strings). RAG search stops filtering by classification; `knowledge.search.search_guarded()` runs the guard **before** judge verification (the `llm` judge backend is itself an egress). Callers: `context.prepare/expand/l0`, MCP `knowledge_search` / `memory_recall`, CLI `ahk knowledge search`.

**Tech Stack:** Python ≥ 3.11 stdlib, `unittest`. Run tests with `PYTHONPATH=.:tests python3.12 -m unittest ...`.

Spec: `docs/superpowers/specs/2026-12-01-egress-guard-design.md`. Additions found while planning: the CLI search
is an exit point too, and guarding must happen before `ksearch.verify` because the `llm` judge sends chunks
to an API.

---

### Task 1: `egress` module

**Files:** Create `aiharness/egress.py`; Test `tests/test_egress.py`

- [ ] **Step 1: failing tests**

```python
import json
import unittest

from helpers import TempRepoCase
from aiharness import config, egress


class GuardTest(TempRepoCase):
    def _log(self):
        path = self.repo / ".harness/context/log.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.is_file() else []

    def test_disallowed_classification_becomes_placeholder_and_is_logged(self):
        cfg = config.load(self.repo)
        [out] = egress.guard(self.repo, cfg, [{"id": "rag:x", "source": "rag", "title": "Pricing",
                                               "full": "margin 12%", "meta": {"classification": "confidential"}}])
        self.assertEqual(out["title"], "[withheld: confidential]")
        self.assertEqual(out["full"], "")
        self.assertEqual(out["withheld"], "confidential")
        [entry] = self._log()
        self.assertEqual((entry["kind"], entry["id"], entry["classification"]), ("withheld", "rag:x", "confidential"))
        self.assertNotIn("margin", json.dumps(entry))

    def test_unknown_classification_is_withheld(self):
        [out] = egress.guard(self.repo, config.load(self.repo),
                             [{"id": "a", "source": "rag", "full": "x", "meta": {"classification": "top-secret"}}])
        self.assertEqual(out["withheld"], "top-secret")

    def test_allowed_items_are_redacted(self):
        cfg = config.load(self.repo)
        [out] = egress.guard(self.repo, cfg, [{"id": "exp:1", "source": "experience", "summary": "token=abc123",
                                               "full": "use AKIAABCDEFGHIJKLMNOP"}])
        self.assertNotIn("abc123", out["summary"])
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", out["full"])
        self.assertNotIn("withheld", out)

    def test_sensitive_fields_and_text(self):
        cfg = {**config.load(self.repo), "compliance": {"sensitive_fields": ["nationalId"]}}
        self.assertEqual(egress.text(cfg, "nationalId: 123"), "nationalId: [REDACTED]")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2:** `PYTHONPATH=.:tests python3.12 -m unittest tests.test_egress` → ERROR `No module named aiharness.egress`.

- [ ] **Step 3: implement `aiharness/egress.py`**

```python
"""Egress guard (design §11.1): one gate for everything sent to the model provider.

Items whose classification may not go to the provider become placeholders (the agent learns a source
exists and can ask the user); the rest are redacted. Withheld items are logged without content.
"""
from __future__ import annotations

from pathlib import Path

from .knowledge.redact import redact, sensitive_fields
from .util import append_jsonl, now_iso

SOURCE_DEFAULT = {"code": "internal", "rules": "internal", "experience": "internal"}
TEXT_FIELDS = ("title", "summary", "full", "text")


def provider(cfg: dict) -> str:
    return cfg.get("model_provider", "anthropic")


def classification(item: dict) -> str:
    meta = item.get("meta") or {}
    return str(meta.get("classification") or SOURCE_DEFAULT.get(item.get("source"), "internal"))


def allowed(cfg: dict, cls: str) -> bool:
    targets = cfg.get("egress", {}).get(cls)
    return targets is not None and ("*" in targets or provider(cfg) in targets)  # unknown class: fail closed


def text(cfg: dict, s: str) -> str:
    return redact(s, sensitive_fields(cfg))


def guard(repo: Path, cfg: dict, items: list[dict]) -> list[dict]:
    fields = sensitive_fields(cfg)
    out = []
    for item in items:
        cls = classification(item)
        if allowed(cfg, cls):
            out.append({**item, **{k: redact(item[k], fields) for k in TEXT_FIELDS if isinstance(item.get(k), str)}})
            continue
        append_jsonl(repo / ".harness" / "context" / "log.jsonl",
                     {"at": now_iso(), "kind": "withheld", "id": item.get("id"), "source": item.get("source"),
                      "classification": cls, "provider": provider(cfg)})
        out.append({"id": item.get("id"), "source": item.get("source"), **{k: "" for k in TEXT_FIELDS},
                    "title": f"[withheld: {cls}]", "withheld": cls})
    return out
```

- [ ] **Step 4:** rerun → 4 tests OK.
- [ ] **Step 5:** commit `feat: egress guard module (classification placeholder + redaction)`.

### Task 2: RAG search guarded before verification

**Files:** Modify `aiharness/knowledge/search.py` (`search`, new `search_guarded`, drop `_allowed`); Modify `tests/test_knowledge.py::test_builtin_search_filters_status_and_egress`

- [ ] **Step 1: update the existing test** (classification no longer dropped by `search`; `search_guarded` withholds it):

```python
    def test_builtin_search_filters_status_and_egress(self):
        cfg = config.load(self.repo)
        hits = search.search(self.repo, cfg, "refund card guarantee", ["company"], top=5, engine="builtin")
        ids = {h["meta"].get("id") for h in hits}
        self.assertIn("order-payment-flow", ids)
        self.assertNotIn("old-flow", ids)        # deprecated dropped
        kept, withheld = search.search_guarded(self.repo, cfg, "refund card guarantee", ["company"], top=5,
                                               engine="builtin")
        self.assertNotIn("secret-flow", {h["meta"].get("id") for h in kept})
        self.assertEqual([w["withheld"] for w in withheld], ["confidential"])  # not allowed to the provider
```

- [ ] **Step 2:** run `tests.test_knowledge` → ERROR `has no attribute 'search_guarded'`.
- [ ] **Step 3: implement** — in `search()` keep only the status filter; delete `_allowed`; add:

```python
def search_guarded(repo: Path, cfg: dict, query: str, scope_list: list[str], top: int = 8,
                   engine: str = "auto") -> tuple[list[dict], list[dict]]:
    """Search, then the egress guard: run it before verify, because the llm judge is an egress too."""
    from .. import egress  # local import: egress imports knowledge.redact
    found = egress.guard(repo, cfg, [{**h, "source": "rag"} for h in search(repo, cfg, query, scope_list, top, engine)])
    return [h for h in found if not h.get("withheld")], [h for h in found if h.get("withheld")]
```

- [ ] **Step 4:** `tests.test_knowledge` OK.
- [ ] **Step 5:** commit with Task 3.

### Task 3: wire every exit point

**Files:** Modify `aiharness/context.py` (`_rag`, `_experience`, `prepare`, `expand`, `l0`), `aiharness/mcp_server.py` (`knowledge_search`, `memory_recall`), `aiharness/cli.py` (`knowledge search`); Test `tests/test_egress.py`

- [ ] **Step 1: failing integration tests** (append to `tests/test_egress.py`):

```python
import os

from aiharness import context, experience, mcp_server
from aiharness.knowledge import scopes

CONF = '+++\nid = "pricing"\nclassification = "confidential"\n+++\n# Pricing\nRefund margin rule is 12 percent.\n'


class ExitPointsTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/invariants.md", "# Invariants\n- api_key=sk-live-should-not-leak-000000\n")
        company = scopes.scope_dir("company", "example-org")
        company.mkdir(parents=True)
        (company / "pricing.md").write_text(CONF)
        experience.write_record(experience.personal_dir("project"), {
            "id": "exp-refund", "type": "failure", "project": self.repo.name, "reuse_scope": "project",
            "trigger": "refund margin wrong", "root_cause": "password=hunter2 in config",
            "resolution": "rotate", "confidence": "verified", "evidence": ["commit:abc"],
            "symbols": [], "use_count": 0, "last_used": "2026-12-01"}, "")

    def test_prepare_withholds_confidential_and_redacts_experience(self):
        pack = context.prepare(self.repo, "refund margin rule", task_type="discovery")
        self.assertIn("[withheld: confidential]", pack["text"])
        self.assertNotIn("12 percent", json.dumps(pack))
        rag = next(i for i in pack["items"] if i.get("withheld"))
        self.assertIn("withheld: classification confidential", context.expand(self.repo, rag["id"]))
        exp = next(i for i in pack["items"] if i["source"] == "experience")
        self.assertNotIn("hunter2", context.expand(self.repo, exp["id"]))

    def test_l0_redacts_invariants(self):
        self.assertNotIn("sk-live-should-not-leak", context.l0(self.repo))

    def test_mcp_tools_are_guarded(self):
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.repo)
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
        hits = mcp_server.call("knowledge_search", {"query": "refund margin rule", "scopes": ["company"]})
        self.assertNotIn("12 percent", json.dumps(hits))
        self.assertTrue(any(h.get("withheld") == "confidential" for h in hits))
        mem = mcp_server.call("memory_recall", {"query": "refund margin"})
        self.assertNotIn("hunter2", json.dumps(mem))
```

- [ ] **Step 2:** run → FAIL (confidential text / secrets present).
- [ ] **Step 3: implement**
  - `context._rag`: `kept, withheld = ksearch.search_guarded(...)`; verify `kept` only; items carry `"meta": h.get("meta", {})`; append `{"id": f"rag:{w['id']}", "source": "rag", "title": w["title"], "summary": "", "full": "", "withheld": w["withheld"]}` for each withheld.
  - `context._experience`: items carry `"meta": h["meta"]`.
  - `context.prepare`: `items = egress.guard(repo, cfg, items)` before the budget loop; `pack.json` entries add `"withheld": i.get("withheld")`.
  - `context.expand`: if `pack[id].get("withheld")` return `f"withheld: classification {cls} is not allowed for provider {egress.provider(cfg)}; ask the user for this source"`.
  - `context.l0`: `return egress.text(cfg, "\n".join(parts))[:limit]`.
  - MCP `knowledge_search`: `kept, withheld = ksearch.search_guarded(...)`; return verified `kept` rows as today plus `{"id", "title", "withheld"}` rows.
  - MCP `memory_recall`: `egress.guard(repo, cfg, [{**h, "source": "experience"} for h in experience.recall(...)])`, same output keys plus `withheld`.
  - CLI `knowledge search`: use `search_guarded`; print withheld rows as `- <id> [withheld: <class>] — ask the user for this source`.
- [ ] **Step 4:** full suite `PYTHONPATH=.:tests python3.12 -m unittest discover -s tests` → OK.
- [ ] **Step 5:** commit `feat: guard every context exit point (prepare, expand, l0, MCP, CLI search)`.

### Task 4: docs

- [ ] Design §11.1: add one sentence — "Withheld items appear as `[withheld: <class>]` placeholders; guarding runs before judge verification because an `llm` judge is an egress too."
- [ ] Commit `docs: egress guard behaviour in design §11.1`.
