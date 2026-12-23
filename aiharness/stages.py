"""The SDD→TDD workflow as data: load, override, order and traverse stages."""
from __future__ import annotations

from .util import deep_merge, kit_root, load_toml, plain_name


def _base() -> list[dict]:
    return load_toml(kit_root() / "core" / "stages.toml").get("stages", [])


def load(cfg: dict) -> list[dict]:
    overrides: dict[str, dict] = {}
    for o in cfg.get("stage_overrides", []):  # later layers refine earlier ones (mode preset → project)
        overrides[o["id"]] = deep_merge(overrides.get(o["id"], {}), o)
    merged = [deep_merge(s, overrides.get(s["id"], {})) for s in _base()]
    merged.extend(o for sid, o in overrides.items() if sid not in {s["id"] for s in merged})
    for s in merged:  # a repository's own config can add these, and both name files of the feature: nothing outside it
        plain_name(s["id"], "stage id")
        artifact = s.get("artifact", "x")
        for part in artifact.split("/") if isinstance(artifact, str) else [artifact]:
            plain_name(part, f"stage artifact {artifact!r}")
    enabled = [s for s in merged if s.get("enabled", True)]
    ids = {s["id"] for s in enabled}
    # A disabled stage disappears from dependency lists; its own prerequisites are inherited.
    removed = {s["id"]: s.get("after", []) for s in merged if not s.get("enabled", True)}
    result = []
    for stage in enabled:
        after: list[str] = []
        pending = list(stage.get("after", []))
        while pending:
            dep = pending.pop(0)
            if dep in ids and dep not in after:
                after.append(dep)
            elif dep in removed:
                pending.extend(removed[dep])
        result.append({**stage, "after": after})
    return ordered(result)


def ordered(stages: list[dict]) -> list[dict]:
    by_id = {s["id"]: s for s in stages}
    done: list[str] = []
    visiting: set[str] = set()

    def visit(sid: str) -> None:
        if sid in done:
            return
        if sid in visiting:
            raise ValueError(f"stage cycle at {sid}")
        visiting.add(sid)
        for dep in by_id[sid].get("after", []):
            visit(dep)
        visiting.discard(sid)
        done.append(sid)

    for stage in stages:
        visit(stage["id"])
    return [by_id[s] for s in done]


def get(stages: list[dict], sid: str) -> dict:
    for stage in stages:
        if stage["id"] == sid:
            return stage
    raise KeyError(f"unknown stage {sid!r}; known: {', '.join(s['id'] for s in stages)}")


def upstream(stages: list[dict], sid: str) -> list[str]:
    seen: list[str] = []
    pending = list(get(stages, sid).get("after", []))
    while pending:
        dep = pending.pop()
        if dep not in seen:
            seen.append(dep)
            pending.extend(get(stages, dep).get("after", []))
    order = [s["id"] for s in stages]
    return sorted(seen, key=order.index)


def downstream(stages: list[dict], sid: str) -> list[str]:
    return [s["id"] for s in stages if sid in upstream(stages, s["id"])]
