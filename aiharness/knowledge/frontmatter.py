"""Front matter: TOML between '+++' lines (canonical) or a simple YAML subset between '---' lines."""
from __future__ import annotations

import datetime as _dt
import json
import re
import tomllib


def parse(text: str) -> tuple[dict, str]:
    if text.startswith("+++\n"):
        end = text.find("\n+++", 4)
        if end != -1:
            meta = tomllib.loads(text[4:end])
            return meta, text[end + 4:].lstrip("\n")
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            return _yaml_subset(text[4:end]), text[end + 4:].lstrip("\n")
    return {}, text


def _yaml_subset(block: str) -> dict:
    meta: dict = {}
    for line in block.splitlines():
        match = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if not match:
            continue
        key, raw = match.group(1), match.group(2).strip()
        if raw.startswith("[") and raw.endswith("]"):
            meta[key] = [v.strip().strip("'\"") for v in raw[1:-1].split(",") if v.strip()]
        else:
            meta[key] = raw.strip("'\"")
    return meta


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (_dt.date, _dt.datetime)):
        return v.isoformat()
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)  # JSON string escapes are valid TOML basic strings


def dump(meta: dict, body: str) -> str:
    """Write flat metadata as TOML front matter (nested tables are not used by the kit)."""
    lines = [f"{k} = {_value(v)}" for k, v in meta.items() if v is not None and not isinstance(v, dict)]
    return "+++\n" + "\n".join(lines) + "\n+++\n" + body
