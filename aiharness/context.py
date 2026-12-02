"""Context router (design §5.2): which sources, when, within a token budget.

L0 at session start, L1 pointers at stage start or on a detected signal, L2 bodies on demand.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import config, egress, experience, feature, graph, plan, runtime, update
from .knowledge import cross
from . import stages as stages_mod
from .knowledge import search as ksearch
from .knowledge.redact import redact
from .util import (append_jsonl, deep_merge, estimate_tokens, git_out, kit_root, load_toml, now_iso, read_json,
                   read_jsonl, write_json)

POINTER_TOKENS = 60
STACK = re.compile(r"Traceback \(most recent call last\)|^\s+at [\w.$]+\([\w.]*:\d+\)|Exception in thread|^panic:", re.M)
FAILING = re.compile(r"\bFAIL(ED)?\b|AssertionError|Tests? failed|BUILD FAILED|\d+ failing")
SYMBOL = re.compile(r"\b[A-Z][a-z0-9]+[A-Z]\w*(?:[.#][a-z_]\w*)?\b|\b[A-Z]\w+[.#][a-z_]\w*\b")
LINK = re.compile(r"https?://\S+/(?:browse|pages|issues)/\S+")
DIFF = re.compile(r"^diff --git|^@@ -\d", re.M)
PATH_TOKEN = re.compile(r"[\w./-]+\.\w{1,8}")
COCHANGE_TASKS = ("debug", "refactor", "review")
KEYWORDS = [("refactor", re.compile(r"\b(refactor|rename|extract|restructure)\b", re.I)),
            ("review", re.compile(r"\b(review|audit)\b", re.I)),
            ("docs", re.compile(r"\b(document|readme|docs?)\b", re.I)),
            ("discovery", re.compile(r"\b(why|how does|where is|investigate|explain|impact)\b", re.I))]


def detect_signals(text: str) -> dict:
    return {"stack_trace": bool(STACK.search(text)), "failing_test": bool(FAILING.search(text)),
            "symbols": list(dict.fromkeys(SYMBOL.findall(text)))[:5], "links": LINK.findall(text)[:3],
            "diff": bool(DIFF.search(text))}


def task_type(cfg: dict, explicit: str | None = None, stage: str | None = None, prompt: str | None = None) -> str:
    if explicit:
        return explicit
    if stage:
        return stages_mod.get(stages_mod.load(cfg), stage).get("task_type", "implement")
    if prompt:
        sig = detect_signals(prompt)
        if sig["stack_trace"] or sig["failing_test"]:
            return "debug"
        if sig["diff"]:
            return "review"
        for name, pattern in KEYWORDS:
            if pattern.search(prompt):
                return name
    return "implement"


def _store(repo: Path) -> Path:
    return repo / ".harness" / "context"


def _log(repo: Path, **entry) -> None:
    append_jsonl(_store(repo) / "log.jsonl", {"at": now_iso(), **entry})


def _invariants(repo: Path, cfg: dict) -> Path | None:
    """`invariants_file` comes from the untrusted project config: only a file inside the repo is read."""
    inv = repo / cfg.get("invariants_file", ".harness/invariants.md")
    return inv if inv.is_file() and inv.resolve().is_relative_to(repo.resolve()) else None


def _rules(repo: Path, cfg: dict) -> list[dict]:
    items = []
    inv = _invariants(repo, cfg)
    if inv:
        text = inv.read_text()
        first = next((l.strip("-# ") for l in text.splitlines() if l.strip("-# ").strip()), "invariants")
        items.append({"id": "rules:invariants", "source": "rules", "title": "Project invariants",
                      "summary": first[:160], "score": 1.0, "full": text})
    return items


def _rag(repo: Path, cfg: dict, query: str, scopes: list[str], n: int, light: bool = False) -> list[dict]:
    kept, withheld = ksearch.search_guarded(repo, cfg, query, scopes, top=n, engine="builtin" if light else "auto")
    hits = ksearch.verify(cfg, query, kept, use_judge=not light)
    items = [{"id": f"rag:{h['id']}", "source": "rag", "scope": h["scope"], "scopes": h["scopes"],
              "title": h.get("title", ""),
              "meta": h.get("meta", {}),
              "summary": " ".join(h["text"].split())[:160], "score": h.get("relevance") or h.get("score", 0),
              "full": h["text"], "ref": h["ref"], "note": "unverified" if h["verdict"] == "unverified" else ""}
             for h in hits]
    items += [{**w, "score": 0} for w in withheld]  # opaque placeholders from the guard
    return items[:n]


def _code(repo: Path, query: str, n: int) -> list[dict]:
    items = []
    out = graph.query(repo, query)
    if out:
        items.append({"id": "graph:query", "source": "code", "title": "code graph",
                      "summary": " ".join(out.split())[:160], "score": 0.8, "full": out})
    for sym in detect_signals(query)["symbols"]:
        exp = graph.explain(repo, sym)
        if exp:
            items.append({"id": f"graph:{sym}", "source": "code", "title": sym,
                          "summary": " ".join(exp.split())[:160], "score": 0.7, "full": exp})
    return items[:n]


def _repo_paths(repo: Path, query: str) -> list[str]:
    """Repository-relative files named in the task (absolute paths from stack traces included)."""
    root, out = repo.resolve(), []
    for token in PATH_TOKEN.findall(query):
        path = Path(token)
        try:
            rel = path.resolve().relative_to(root).as_posix() if path.is_absolute() else token
        except ValueError:
            continue
        if (repo / rel).is_file() and rel not in out:
            out.append(rel)
    return out


def _cochange(repo: Path, query: str, n: int) -> list[dict]:
    """Files named in the task (else the active work's changed files) and the files that usually change with them."""
    names = _repo_paths(repo, query) or [f for f in (git_out(repo, "diff", "--name-only", "HEAD") or "").splitlines()
                                         if f and not f.startswith(".harness/")]
    items = []
    for name in names[:2]:
        pairs = graph.co_change(repo, name, limit=3)
        if pairs:
            listed = ", ".join(f"{p} ({c}×)" for p, c in pairs)
            items.append({"id": f"cochange:{name}", "source": "code", "title": f"changes with {name}",
                          "summary": f"usually changes with {listed}", "score": 0.6,
                          "full": f"{name} usually changes together with: {listed}"})
    return items[:n]


def _cross(repo: Path, cfg: dict, query: str) -> list[dict]:
    out = graph.query(repo, query, graph=cross.merged_graph(cfg))
    return [{"id": "graph:cross", "source": "rag", "scope": "cross", "title": "cross-repository graph",
             "summary": " ".join(out.split())[:160], "score": 0.7, "full": out}] if out else []


def _runtime(repo: Path, cfg: dict, fid: str | None) -> list[dict]:
    found = runtime.recent_errors(repo, cfg)
    if found is None:
        _log(repo, kind="runtime_unavailable", feature=fid)
        return []
    return [{"id": f"runtime:{i + 1}", "source": "runtime", "title": f"{e['at']} error",
             "summary": " ".join(e["message"].split())[:160], "score": 0.9, "full": e["message"]}
            for i, e in enumerate(found)]


def _experience(repo: Path, query: str, n: int) -> list[dict]:
    return [{"id": f"exp:{h['id']}", "source": "experience", "title": h["meta"].get("type", ""), "meta": h["meta"],
             "summary": h["summary"][:160], "score": h["score"], "full": h["full"],
             "note": h["meta"].get("confidence", "")} for h in experience.recall(repo, query, top=n)]


def prepare(repo: Path, query: str, stage: str | None = None, task_type_: str | None = None,
            feature_id: str | None = None, budget: int | None = None, light: bool = False, live: bool = False,
            record: bool = True, **kw) -> dict:
    """light=True (hooks): built-in search only, no subprocesses, separate pack file.
    record=False (evals): no pack file and no log line, so measuring never moves the precision metric."""
    cfg = config.load(repo)
    ttype = task_type(cfg, explicit=task_type_ or kw.get("task_type"), stage=stage, prompt=query)
    recipe = load_toml(kit_root() / "core" / "context.toml")["recipes"][ttype]
    recipe = deep_merge(recipe, cfg.get("context", {}).get("recipes", {}).get(ttype, {}))
    budget = budget or cfg.get("context", {}).get("budget_tokens", 8000)
    top = cfg.get("context", {}).get("top_per_source", 5)
    cap = {k: max(1, min(top, int(budget * v / 100) // POINTER_TOKENS)) for k, v in recipe["shares"].items()}
    scopes = recipe["scopes"]
    if stage:
        scopes = stages_mod.get(stages_mod.load(cfg), stage).get("retrieval", {}).get("scopes", scopes)
    fid = feature_id or kw.get("feature") or feature.active(repo)
    rag_items = _rag(repo, cfg, query, scopes, cap["rag"], light) if recipe["shares"]["rag"] else []
    code = [] if light else _code(repo, query, cap["code"])
    if not light and ttype in COCHANGE_TASKS:
        code += _cochange(repo, query, cap["code"])
    if not light and ttype == "discovery":
        code += _cross(repo, cfg, query)
    live_items = _runtime(repo, cfg, fid) if live and ttype == "debug" and not light else []
    items = (_rules(repo, cfg)[: cap["rules"]] + live_items + rag_items + code  # invariants first, always
             + (_experience(repo, query, cap["experience"]) if recipe["shares"]["experience"] else []))
    items = egress.guard(repo, cfg, items, log=record)
    lines, used, kept = [f"Context ({ttype}) — expand with: ahk context expand <id>"], 0, []
    used = estimate_tokens(lines[0])
    for item in items:
        note = f" [{item['note']}]" if item.get("note") else ""
        line = f"- {item['id']} — {item['title']}: {item['summary']}{note}"
        if used + estimate_tokens(line) > budget:
            break
        lines.append(line)
        used += estimate_tokens(line)
        kept.append(item)
    result = {"task_type": ttype, "items": kept, "tokens": used, "text": "\n".join(lines)}
    if not record:
        return result
    store = _store(repo) / ("pack-signal.json" if light else "pack.json")
    write_json(store, {i["id"]: {"source": i["source"], "full": i["full"], "ref": i.get("ref"),
                                 "withheld": i.get("withheld")} for i in kept})
    _log(repo, kind="pack", feature=fid, stage=stage, task_type=ttype, query=redact(query)[:200],
         injected=[i["id"] for i in kept], tokens=used)
    if recipe["shares"]["rag"] and not rag_items and ttype in ("discovery", "docs"):
        _log(repo, kind="gap", feature=fid, stage=stage, query=redact(query)[:200], scopes=scopes)
    return result


def expand(repo: Path, item_id: str) -> str:
    pack = {**read_json(_store(repo) / "pack-signal.json", {}), **read_json(_store(repo) / "pack.json", {})}
    if item_id not in pack:
        raise KeyError(f"{item_id} is not in the last context pack; run: ahk context prepare")
    _log(repo, kind="expand", id=item_id)
    cls = pack[item_id].get("withheld")
    if cls:
        provider = egress.provider(config.load(repo))
        return f"withheld: classification {cls} is not allowed for provider {provider}; ask the user for this source"
    return pack[item_id]["full"]


def signal_pointers(repo: Path, text: str) -> str:
    sig = detect_signals(text)
    if not (sig["stack_trace"] or sig["failing_test"] or sig["symbols"] or sig["links"] or sig["diff"]):
        return ""
    cfg = config.load(repo)
    limit = cfg.get("context", {}).get("signal_max_tokens", 300)
    pack = prepare(repo, text[:400], budget=limit, light=True)
    return pack["text"][: limit * 4] if len(pack["items"]) else ""


def l0(repo: Path) -> str:
    cfg = config.load(repo)
    limit = cfg.get("context", {}).get("l0_max_tokens", 1500) * 4
    parts = ["## Harness"]
    inv = _invariants(repo, cfg)
    if inv:
        [rules] = egress.guard(repo, cfg, [{"id": "rules:invariants", "source": "rules",
                                            "full": "\n".join(inv.read_text().splitlines()[:12])}])
        parts.append("Invariants:\n" + (rules["title"] if rules.get("withheld") else rules["full"]))
    goal = plan.progress(repo)
    if goal:
        parts.append(plan.goal_line(goal))
    fid = feature.active(repo)
    if fid:
        try:
            state = feature.load(repo, fid)
            parts.append(f"Active feature {fid} — {state['title']} (stage: {state['stage']})")
            parts.append("Next: " + feature.next_action(repo, fid))
        except (feature.FeatureError, ValueError, KeyError):
            pass
    news = update.notice()
    if news:
        parts.append(news)
    parts.append("Tools: ahk context prepare|expand · ahk status · graphify query")
    return egress.text(cfg, "\n".join(parts))[:limit]


def precision(repo: Path) -> float | None:
    log = read_jsonl(_store(repo) / "log.jsonl")
    injected = sum(len(e.get("injected", [])) for e in log if e.get("kind") == "pack")
    expanded = len({e["id"] for e in log if e.get("kind") == "expand"})
    return round(expanded / injected, 3) if injected else None
