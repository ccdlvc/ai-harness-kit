"""Layered configuration: kit defaults → extends (stack, org) → project → user overrides."""
from __future__ import annotations

from pathlib import Path

from .util import deep_merge, harness_home, kit_root, load_toml, safe_id


class ConfigError(Exception):
    pass


def user_config_path() -> Path:
    return harness_home() / "config.toml"


def load_user() -> dict:
    return load_toml(user_config_path())


def project_file(repo: Path) -> Path:
    return repo / ".harness" / "harness.toml"


def org_pack_path(name: str, user: dict) -> Path:
    raw = user.get("orgs", {}).get(name)
    if not raw:
        raise ConfigError(f"org pack {name!r} is not registered; run: ahk org add <git-url|path> --name {name}")
    path = Path(raw).expanduser()
    if not (path / "org.toml").is_file():
        raise ConfigError(f"org pack {name!r} at {path} has no org.toml")
    return path


def resolve_extends(entry: str, user: dict) -> Path:
    kind, _, name = entry.partition("/")
    if kind == "stack":
        try:  # the project names it and a profile is a trusted layer: never a path, which could lead into the clone
            safe_id(name, "stack profile")
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        path = kit_root() / "profiles" / name / "profile.toml"
        if not path.is_file():
            for org in user.get("orgs", {}):  # org packs may ship extra stacks
                candidate = Path(user["orgs"][org]).expanduser() / "profiles" / name / "profile.toml"
                if candidate.is_file():
                    return candidate
            raise ConfigError(f"unknown stack profile {name!r}")
        return path
    if kind == "org":
        return org_pack_path(name, user) / "org.toml"
    raise ConfigError(f"extends entry must be 'stack/<name>' or 'org/<name>', got {entry!r}")


def extends_chain(project: dict) -> list[str]:
    chain = list(project.get("extends", []))
    profile = project.get("profile")
    if profile and f"stack/{profile}" not in chain:
        chain.insert(0, f"stack/{profile}")
    org = project.get("org", "none")
    if org and org != "none" and f"org/{org}" not in chain:
        chain.append(f"org/{org}")
    return chain


# Keys that decide where data and credentials go. A cloned repo's harness.toml must not be able to
# redirect a token or widen egress, so these come only from trusted layers (kit, stacks, org, user).
TRUSTED_ONLY = [("judge", "kev", "url"), ("judge", "carry_min_similarity"), ("judge", "llm", "url"), ("judge", "llm", "api_key_env"),
                ("judge", "kev", "provider"), ("judge", "llm", "provider"), ("knowledge", "classification"),
                ("stack_radar",), ("review", "stack_reviewers"), ("knowledge", "wiki"), ("observability",),
                ("judge", "backend"), ("knowledge", "publish"), ("knowledge", "rag_version"), ("intake",), ("notify",), ("egress",),
                ("model_provider",), ("protected",), ("gate_actions",), ("compliance",), ("skills",)]


def _get(d: dict, path: tuple) -> object:
    for key in path:
        if not isinstance(d, dict) or key not in d:
            return None
        d = d[key]
    return d


def _set(d: dict, path: tuple, value: object) -> None:
    for key in path[:-1]:
        d = d.setdefault(key, {})
    if value is None:
        d.pop(path[-1], None)
    else:
        d[path[-1]] = value


MODES = ("company", "indie")


def _lists(trusted: object, project: object) -> dict[str, list]:
    """name → list: the trusted lists plus anything the project adds; a project never removes an entry."""
    trusted = trusted if isinstance(trusted, dict) else {}
    project = project if isinstance(project, dict) else {}
    return {name: list(dict.fromkeys([*(trusted.get(name) or []),
                                      *(v for v in (project.get(name) or []) if isinstance(v, str))]))
            for name in dict.fromkeys([*trusted, *project])}


def _review_union(merged: dict, trusted: dict, project: dict) -> None:
    """Review triggers decide when security and architecture reviews are required (design §6): a cloned repo
    may add triggers and roles, never weaken the trusted ones."""
    review = merged.setdefault("review", {})
    review["triggers"] = _lists(_get(trusted, ("review", "triggers")), _get(project, ("review", "triggers")))
    t_roles = trusted.get("roles") if isinstance(trusted.get("roles"), dict) else {}
    p_roles = project.get("roles") if isinstance(project.get("roles"), dict) else {}
    merged["roles"] = {
        name: {**(t_roles.get(name) or {}), **(p_roles.get(name) or {}),
               "trigger": _lists({"t": (t_roles.get(name) or {}).get("trigger") or []},
                                 {"t": (p_roles.get(name) or {}).get("trigger") or []})["t"]}
        for name in dict.fromkeys([*t_roles, *p_roles])}


def load(repo: Path) -> dict:
    """Return the merged configuration for a repo (never mutates inputs)."""
    user = load_user()
    project = load_toml(project_file(repo))
    mode = project.get("mode", "company")
    if mode not in MODES:
        raise ConfigError(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
    chain = extends_chain(project)
    layers = [load_toml(kit_root() / "core" / "defaults.toml")]
    if mode != "company":  # the mode preset sits right above the kit defaults; every other layer overrides it
        layers.append(load_toml(kit_root() / "core" / "modes" / f"{mode}.toml"))
    for entry in chain:
        layers.append(load_toml(resolve_extends(entry, user)))
    trusted = deep_merge(*layers, user.get("override", {}))
    merged = deep_merge(*layers, project, user.get("override", {}))
    for path in TRUSTED_ONLY:
        _set(merged, path, _get(trusted, path))
    # Lists are replaced when layers merge; stage overrides accumulate instead (stages.load merges them by id).
    merged["stage_overrides"] = [o for layer in (*layers, project, user.get("override", {}))
                                 for o in layer.get("stage_overrides", [])]
    _review_union(merged, trusted, project)
    merged["mode"] = mode
    merged["_extends"] = chain
    merged["_user"] = user
    merged["_repo"] = str(repo)
    return merged
