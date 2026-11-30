"""Layered configuration: kit defaults → extends (stack, org) → project → user overrides."""
from __future__ import annotations

from pathlib import Path

from .util import deep_merge, harness_home, kit_root, load_toml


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
        raise ConfigError(f"org pack {name!r} is not registered; run: harness org add <git-url|path> --name {name}")
    path = Path(raw).expanduser()
    if not (path / "org.toml").is_file():
        raise ConfigError(f"org pack {name!r} at {path} has no org.toml")
    return path


def resolve_extends(entry: str, user: dict) -> Path:
    kind, _, name = entry.partition("/")
    if kind == "stack":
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


def load(repo: Path) -> dict:
    """Return the merged configuration for a repo (never mutates inputs)."""
    user = load_user()
    project = load_toml(project_file(repo))
    chain = extends_chain(project)
    layers = [load_toml(kit_root() / "core" / "defaults.toml")]
    for entry in chain:
        layers.append(load_toml(resolve_extends(entry, user)))
    layers.append(project)
    layers.append(user.get("override", {}))
    merged = deep_merge(*layers)
    merged["_extends"] = chain
    merged["_user"] = user
    merged["_repo"] = str(repo)
    return merged
