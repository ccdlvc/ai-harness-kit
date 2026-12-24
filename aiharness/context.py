"""Context router (design §5.2): which sources, when, within a token budget.

L0 at session start, L1 pointers at stage start or on a detected signal, L2 bodies on demand.
"""
from __future__ import annotations

import json
import os
import re
import stat
import time
from pathlib import Path

from . import config, egress, experience, feature, graph, plan, runtime, update
from .knowledge import cross, frontmatter
from . import stages as stages_mod
from .knowledge import search as ksearch
from .knowledge.redact import redact
from .util import (append_jsonl, deep_merge, estimate_tokens, git_out, kit_root, load_toml, now_iso, overlap,
                   read_json, read_jsonl, sha256_text, stem_words, write_json)

POINTER_TOKENS = 60
STACK = re.compile(r"Traceback \(most recent call last\)|^\s+at [\w.$]+\([\w.]*:\d+\)|Exception in thread|^panic:", re.M)
FAILING = re.compile(r"\bFAIL(ED)?\b|AssertionError|Tests? failed|BUILD FAILED|\d+ failing")
SYMBOL = re.compile(r"\b[A-Z][a-z0-9]+[A-Z]\w*(?:[.#][a-z_]\w*)?\b|\b[A-Z]\w+[.#][a-z_]\w*\b")
LINK = re.compile(r"https?://\S+/(?:browse|pages|issues)/\S+")
DIFF = re.compile(r"^diff --git|^@@ -\d", re.M)
PATH_TOKEN = re.compile(r"[\w./-]+\.\w{1,8}")
COCHANGE_TASKS = ("debug", "refactor", "review")
FIRST = ("rules", "runtime")                 # invariants and live incidents always lead a pack
ADAPTIVE = ("rag", "code", "experience")     # sources whose share is learned from expansions (rules are fixed)
ID_SOURCE = {"rag": "rag", "graph": "code", "graph:cross": "rag", "cochange": "code", "exp": "experience"}
MIN_PACKS, RECENT_PACKS, PRIOR = 20, 500, 20  # learned shares: data needed, window, pseudo-observations
LOG_TAIL_BYTES = 4_000_000
PACKS_KEPT, PACK_HOURS = 50, 24  # each prepare keeps the newest 50 packs of hooks and 50 others, none older than a day
PACK_ID = re.compile(r"p[0-9a-f]{6}")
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


def _rag(repo: Path, cfg: dict, query: str, scopes: list[str], n: int, light: bool = False) -> tuple[list[dict], dict]:
    kept, withheld, info = ksearch.search_guarded(repo, cfg, query, scopes, top=n, engine="builtin" if light else "auto")
    hits = ksearch.verify(cfg, query, kept, use_judge=not light)
    items = [{"id": f"rag:{h['id']}", "source": "rag", "scope": h["scope"], "scopes": h["scopes"],
              "title": h.get("title", ""),
              "meta": h.get("meta", {}),
              "summary": " ".join(h["text"].split())[:160], "score": h.get("relevance") or h.get("score", 0),
              "full": h["text"], "ref": h["ref"], "note": "unverified" if h["verdict"] == "unverified" else ""}
             for h in hits]
    items += [{**w, "score": 0} for w in withheld]  # opaque placeholders from the guard
    return items[:n], info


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


def interleave(items: list[dict], shares: dict) -> list[dict]:
    """Rules and runtime first; then reciprocal-rank fusion of the other sources: an item's place is its rank
    within its own source, ties going to the source with the larger share. Each source's best item comes
    before any source's second, so a few long hits from one source cannot starve the others."""
    first = [i for i in items if i.get("source") in FIRST]
    rank: dict[str, int] = {}
    keyed = []
    for index, item in enumerate(i for i in items if i.get("source") not in FIRST):
        key = str(item.get("source", ""))
        rank[key] = rank.get(key, 0) + 1
        keyed.append(((rank[key], -float(shares.get(key, 0) or 0), index), item))
    return first + [item for _, item in sorted(keyed, key=lambda pair: pair[0])]


def _line(item: dict) -> str:
    note = f" [{item['note']}]" if item.get("note") else ""
    return f"- {item['id']} — {item['title']}: {item['summary']}{note}"


def _dedupe_words(item: dict) -> set[str]:
    """What two items are compared on: an experience record's lesson, not its metadata; others' full text."""
    text = item.get("summary") if item.get("source") == "experience" else item.get("full")
    return stem_words(str(text or "")[:4000])


def fill(items: list[dict], budget: int, header: str, duplicate: float) -> tuple[list[dict], list[str], int]:
    """Pointers in order within the token budget. A near-duplicate of a kept item is dropped (MMR with a hard
    threshold) — never rules or live incidents; an item too long for what is left is skipped, and shorter ones
    after it still get in."""
    lines, used, kept, seen = [header], estimate_tokens(header), [], []
    for item in items:
        words = set() if item.get("source") in FIRST else _dedupe_words(item)
        if duplicate and words and any(overlap(words, other) >= duplicate for other in seen):
            continue
        line = _line(item)
        if used + estimate_tokens(line) > budget:
            continue
        lines.append(line)
        used += estimate_tokens(line)
        kept.append(item)
        if words:
            seen.append(words)
    return kept, lines, used


def _tail(path: Path, limit: int = LOG_TAIL_BYTES) -> list[dict]:
    """The last `limit` bytes of a JSONL log (the first, possibly partial, line dropped)."""
    try:
        size = path.stat().st_size
    except OSError:
        return []
    if size <= limit:
        return read_jsonl(path)
    with path.open("rb") as handle:
        handle.seek(size - limit)
        lines = handle.read().decode("utf-8", "replace").split("\n")[1:]
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def _pack_stats(repo: Path, ttype: str) -> list[tuple[dict, dict]]:
    """Per recent pack of this task type: items injected and expanded, counted by adaptive source."""
    packs: list[tuple[str, set, set]] = []
    latest: dict[str, int] = {}  # item id → the last pack that injected it
    named: dict[str, int] = {}   # pack id → pack: an expansion counts for the pack it names, else for `latest`
    for e in _tail(_store(repo) / "log.jsonl"):
        if e.get("kind") == "pack":
            injected = {str(i) for i in e.get("injected") or []}
            packs.append((str(e.get("task_type")), injected, set()))
            latest.update(dict.fromkeys(injected, len(packs) - 1))
            if e.get("pack"):
                named[str(e["pack"])] = len(packs) - 1
        elif e.get("kind") == "expand" and str(e.get("id")) in latest:
            packs[named.get(str(e.get("pack")), latest[str(e["id"])])][2].add(str(e["id"]))
    return [(_by_source(injected), _by_source(expanded))
            for kind, injected, expanded in [p for p in packs if p[0] == ttype][-RECENT_PACKS:]]


def _by_source(ids: set) -> dict[str, int]:
    found = [ID_SOURCE.get(i, ID_SOURCE.get(i.split(":", 1)[0])) for i in ids]
    return {s: found.count(s) for s in ADAPTIVE}


def learned_shares(repo: Path, ttype: str, shares: dict, cfg: dict) -> dict:
    """Recipe shares adjusted by how often the agent expands each source's items in this task type: a Beta
    posterior on the expansion rate, shrunk toward the task type's overall rate; multipliers clamped to
    [0.5, 2]; the adaptive shares keep their total. Rules and reserve never change."""
    if not cfg.get("context", {}).get("adaptive_shares", True):
        return shares
    stats = _pack_stats(repo, ttype)
    active = [s for s in ADAPTIVE if float(shares.get(s, 0) or 0) > 0]
    if len(stats) < MIN_PACKS or not active:
        return shares
    injected = {s: sum(n[s] for n, _ in stats) for s in active}
    expanded = {s: sum(e[s] for _, e in stats) for s in active}
    if not sum(injected.values()):
        return shares
    overall = (sum(expanded.values()) + 1) / (sum(injected.values()) + 2)
    raw = {s: float(shares[s]) * min(2.0, max(0.5, (expanded[s] + overall * PRIOR) / (injected[s] + PRIOR) / overall))
           for s in active}
    scale = sum(float(shares[s]) for s in active) / sum(raw.values())
    return {**shares, **{s: raw[s] * scale for s in active}}


def prepare(repo: Path, query: str, stage: str | None = None, task_type_: str | None = None,
            feature_id: str | None = None, budget: int | None = None, light: bool = False, live: bool = False,
            record: bool = True, **kw) -> dict:
    """light=True (hooks): built-in search only, no subprocesses.
    record=False (evals): no pack file and no log line, so measuring never moves the precision metric.
    The result has the pack id ("pack", None without a record) and which engine answered the knowledge search
    ("retrieval", None when the recipe has no knowledge share)."""
    cfg = config.load(repo)
    ttype = task_type(cfg, explicit=task_type_ or kw.get("task_type"), stage=stage, prompt=query)
    recipe = load_toml(kit_root() / "core" / "context.toml")["recipes"][ttype]
    recipe = deep_merge(recipe, cfg.get("context", {}).get("recipes", {}).get(ttype, {}))
    budget = budget or cfg.get("context", {}).get("budget_tokens", 8000)
    top = cfg.get("context", {}).get("top_per_source", 5)
    shares = recipe["shares"] if light else learned_shares(repo, ttype, recipe["shares"], cfg)
    cap = {k: max(1, min(top, int(budget * v / 100) // POINTER_TOKENS)) for k, v in shares.items()}
    scopes = recipe["scopes"]
    if stage:
        scopes = stages_mod.get(stages_mod.load(cfg), stage).get("retrieval", {}).get("scopes", scopes)
    fid = feature_id or kw.get("feature") or feature.active(repo)
    rag_items, info = _rag(repo, cfg, query, scopes, cap["rag"], light) if recipe["shares"]["rag"] else ([], None)
    code = [] if light else _code(repo, query, cap["code"])
    if not light and ttype in COCHANGE_TASKS:
        code += _cochange(repo, query, cap["code"])
    if not light and ttype == "discovery":
        code += _cross(repo, cfg, query)
    live_items = _runtime(repo, cfg, fid) if live and ttype == "debug" and not light else []
    items = (_rules(repo, cfg)[: cap["rules"]] + live_items + rag_items + code  # invariants first, always
             + (_experience(repo, query, cap["experience"]) if recipe["shares"]["experience"] else []))
    items = interleave(egress.guard(repo, cfg, items, log=record), shares)
    pid = "p" + sha256_text(f"{time.time_ns()}:{os.getpid()}:{query}")[:6] if record else None
    header = (f"Context ({ttype}) · pack {pid} — expand with: ahk context expand <id> --pack {pid}" if pid
              else f"Context ({ttype}) — expand with: ahk context expand <id>")
    if info and info["fallback"] not in (None, "requested"):
        header += f" · keyword search ({info['fallback']})"
    kept, lines, used = fill(items, budget, header, float(cfg.get("context", {}).get("duplicate_similarity", 0.8)))
    result = {"task_type": ttype, "items": kept, "tokens": used, "text": "\n".join(lines), "pack": pid,
              "retrieval": info}
    if not record:
        return result
    write_json(_packs(repo) / f"{pid}.json", {"id": pid, "at": now_iso(), "light": light,
                                              "items": {i["id"]: _entry(i) for i in kept}})
    _prune(repo)
    _log(repo, kind="pack", feature=fid, stage=stage, task_type=ttype, query=redact(query)[:200], pack=pid,
         injected=[i["id"] for i in kept], tokens=used, **(info or {}),
         full_tokens=sum(estimate_tokens(str(i.get("full") or "")) for i in kept))  # what bodies would have cost
    if recipe["shares"]["rag"] and not rag_items and ttype in ("discovery", "docs"):
        _log(repo, kind="gap", feature=fid, stage=stage, query=redact(query)[:200], scopes=scopes)
    return result


def _packs(repo: Path) -> Path:
    """The pack directory. A cloned repo may ship it as a symlink, and packs are written and deleted there:
    only a directory inside the repository is used."""
    packs = _store(repo) / "packs"
    if not packs.resolve().is_relative_to(repo.resolve()):
        raise ValueError(f"{packs} points outside the repository; remove the symlink")
    return packs


def _entry(item: dict) -> dict:
    """What `expand` needs: the body, and what the egress guard classifies it by, to check it again then."""
    own = (item.get("meta") or {}).get("classification")
    return {"source": item["source"], "full": item["full"], "ref": item.get("ref"), "withheld": item.get("withheld"),
            "scope": item.get("scope"), "scopes": item.get("scopes"),
            **({"meta": {"classification": own}} if own is not None else {})}


def _pack_files(repo: Path) -> list[tuple[float, Path]]:
    """(change time, path) of every pack file, newest first."""
    found = []
    for path in _packs(repo).glob("p*.json"):
        if not PACK_ID.fullmatch(path.stem):
            continue
        try:
            info = path.stat()
        except OSError:  # pruned by another prepare meanwhile
            continue
        if stat.S_ISREG(info.st_mode):  # opening a pipe or a terminal would wait
            found.append((info.st_mtime, path))
    return sorted(found, reverse=True)


def _fresh_packs(repo: Path) -> list[Path]:
    """Pack files younger than PACK_HOURS, newest first."""
    cutoff = time.time() - PACK_HOURS * 3600
    return [p for m, p in _pack_files(repo) if m >= cutoff]


def _light(path: Path) -> bool:
    """A pack of a hook. `prepare` writes the flag before the items, so the start of the file tells."""
    try:
        with path.open("rb") as handle:
            return b'"light": true' in handle.read(200).split(b'"items"')[0]
    except OSError:  # pruned by another prepare meanwhile
        return False


def _prune(repo: Path) -> None:
    """Deletes from one listing only: a pack another prepare writes meanwhile is not in it, so it stays.
    Hooks write many packs, so they are counted apart: they never push out one prepared on request."""
    cutoff = time.time() - PACK_HOURS * 3600
    kept = {True: 0, False: 0}
    for mtime, path in _pack_files(repo):
        light = _light(path)
        kept[light] += 1
        if kept[light] > PACKS_KEPT or mtime < cutoff:
            path.unlink(missing_ok=True)


def _items(path: Path) -> dict:
    try:
        items = read_json(path, {}).get("items")
    except (OSError, ValueError, AttributeError):
        return {}
    return items if isinstance(items, dict) else {}


def _lookup(repo: Path, item_id: str, pack: str | None) -> tuple[dict, str | None]:
    if pack is not None:
        if not PACK_ID.fullmatch(pack):
            raise ValueError(f"{pack!r} is not a pack id (p and six hex digits, as the pack header shows)")
        path = _packs(repo) / f"{pack}.json"
        if path not in _fresh_packs(repo):
            raise ValueError(f"pack {pack} expired; run: ahk context prepare")
        items = _items(path)
        if item_id not in items:
            raise KeyError(f"{item_id} is not in pack {pack}; run: ahk context prepare")
        return items[item_id], pack
    for path in _fresh_packs(repo):
        items = _items(path)
        if item_id in items:
            return items[item_id], path.stem
    legacy = {**read_json(_store(repo) / "pack-signal.json", {}), **read_json(_store(repo) / "pack.json", {})}
    if item_id in legacy:  # the single pack files of versions before pack ids
        return legacy[item_id], None
    raise KeyError(f"{item_id} is not in a recent context pack; run: ahk context prepare")


def _reclassified(repo: Path, entry: dict) -> dict:
    """The entry with the classification its document has now; as stored when the document cannot be read."""
    if entry.get("source") != "rag" or not entry.get("ref"):
        return entry
    try:
        meta = frontmatter.parse((repo / str(entry["ref"]).rsplit("#", 1)[0]).read_text(errors="ignore"))[0]
    except (OSError, ValueError):
        return entry
    return {**entry, "meta": {"classification": meta["classification"]}} if "classification" in meta else entry


def expand(repo: Path, item_id: str, pack: str | None = None) -> str:
    """The body of an item from pack `pack`, else from the newest recent pack holding it, checked again
    against the current egress rules and masking."""
    entry, pid = _lookup(repo, item_id, pack)
    cfg = config.load(repo)
    cls = entry.get("withheld")
    if not cls:
        entry = {**entry, "id": item_id, "full": str(entry.get("full") or "")}
        for view in (entry, _reclassified(repo, entry)):  # as stored and as the document says now: both must pass
            [entry] = egress.guard(repo, cfg, [view], log=False)
            cls = cls or entry.get("withheld")
    _log(repo, kind="expand", id=item_id, pack=pid, tokens=0 if cls else estimate_tokens(entry["full"]))
    if cls:
        return (f"withheld: classification {cls} is not allowed for provider {egress.provider(cfg)}; "
                "ask the user for this source")
    return entry["full"]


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
