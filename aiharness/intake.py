"""Intake: import biz-spec / epic / story from tracker and wiki links instead of authoring them.

Sources are fetched, snapshotted with their revision, and pinned to the stage they feed.
`refresh` re-fetches; a changed revision rewrites the snapshot, which makes the stage stale.
"""
from __future__ import annotations

import base64
import html
import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, events, feature
from . import stages as stages_mod
from .util import credential_host_ok, http_open, now_iso, plain_name, sha256_file, sha256_text

INTAKE_STAGES = ("biz-spec", "epic", "story")  # stages a link's type can be inferred for


def _stage_ids(cfg: dict) -> list[str]:
    """Any configured stage can take an explicit import, e.g. a design the team already wrote."""
    return [s["id"] for s in stages_mod.load(cfg)]


class IntakeError(Exception):
    pass


def detect(source: str) -> str:
    if not re.match(r"^https?://", source):
        return "file"
    parsed = urllib.parse.urlparse(source)
    if parsed.netloc.endswith("github.com") and "/issues/" in parsed.path:
        return "github"
    if "/browse/" in parsed.path:
        return "jira"
    if "/wiki/" in parsed.path or "/pages/" in parsed.path:
        return "confluence"
    return "url"


def html_to_text(markup: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", "", markup)
    text = re.sub(r"(?i)<h[1-6][^>]*>", "\n# ", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"(?i)<(br|/p|/div|/h[1-6]|/tr)[^>]*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", text)).strip()


BASE_ENV = {"jira_user_env": "jira_url_env", "user_env": "base_url_env"}


def _auth_header(cfg: dict, user_key: str, token_key: str, url: str) -> dict:
    """Credentials only for the host named in the user's base-URL env var, over https."""
    icfg = cfg.get("intake", {}) | cfg.get("knowledge", {}).get("publish", {})
    base = os.environ.get(icfg.get(BASE_ENV[user_key], ""), "")
    if not credential_host_ok(url, base):
        return {}
    user = os.environ.get(icfg.get(user_key, ""), "")
    token = os.environ.get(icfg.get(token_key, ""), "")
    if user and token:
        return {"Authorization": "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()}
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def _get(url: str, headers: dict) -> tuple[bytes, dict]:
    req = urllib.request.Request(url, headers={"Accept": "application/json", **headers})
    return http_open(req, timeout=30)


def _base(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _fetch_jira(url: str, cfg: dict) -> dict:
    key = urllib.parse.urlparse(url).path.split("/browse/")[1].split("/")[0]
    api = f"{_base(url)}/rest/api/2/issue/{urllib.parse.quote(key)}?fields=summary,description,updated,issuetype"
    raw, _ = _get(api, _auth_header(cfg, "jira_user_env", "jira_token_env", api))
    data = json.loads(raw)
    fields = data["fields"]
    kind = (fields.get("issuetype") or {}).get("name", "").lower()
    return {"title": f"{key} {fields.get('summary', '')}", "text": fields.get("description") or "",
            "revision": fields.get("updated", ""), "stage": "epic" if kind == "epic" else "story"}


def _fetch_confluence(url: str, cfg: dict) -> dict:
    match = re.search(r"/pages/(\d+)", url) or re.search(r"pageId=(\d+)", url)
    if not match:
        raise IntakeError(f"cannot find a page id in {url}")
    api = f"{_base(url)}/wiki/rest/api/content/{match.group(1)}?expand=body.storage,version"
    raw, _ = _get(api, _auth_header(cfg, "user_env", "token_env", api))
    data = json.loads(raw)
    return {"title": data.get("title", ""), "text": html_to_text(data["body"]["storage"]["value"]),
            "revision": str(data["version"]["number"]), "stage": "biz-spec"}


def _fetch_github(url: str, cfg: dict) -> dict:
    path = urllib.parse.urlparse(url).path.strip("/").split("/")
    owner, repo, number = path[0], path[1], path[3]
    token = os.environ.get(cfg.get("intake", {}).get("github_token_env", "GITHUB_TOKEN"), "")
    raw, _ = _get(f"https://api.github.com/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(repo)}"
                  f"/issues/{int(number)}",
                  {"Authorization": f"Bearer {token}"} if token else {})
    data = json.loads(raw)
    return {"title": data.get("title", ""), "text": data.get("body") or "",
            "revision": data.get("updated_at", ""), "stage": "story"}


def _fetch_url(url: str, cfg: dict) -> dict:
    raw, headers = _get(url, {})
    text = raw.decode(errors="replace")
    if "html" in headers.get("Content-Type", "") or text.lstrip().startswith("<"):
        text = html_to_text(text)
    revision = sha256_text(text)[:12]  # content hash: weak or dynamic ETags would mark stages stale forever
    return {"title": url, "text": text, "revision": revision, "stage": "biz-spec"}


def _fetch_file(source: str, repo: Path) -> dict:
    path = (repo / source).resolve()
    if not path.is_relative_to(repo.resolve()):
        raise IntakeError(f"file sources must be inside the repository: {source}")
    if not path.is_file():
        raise IntakeError(f"file not found: {source}")
    name = path.name.lower()
    stage = "epic" if "epic" in name else ("story" if "story" in name else "biz-spec")
    return {"title": path.name, "text": path.read_text(), "revision": sha256_file(path)[:12], "stage": stage}


FETCHERS = {"jira": _fetch_jira, "confluence": _fetch_confluence, "github": _fetch_github, "url": _fetch_url}


def fetch(source: str, repo: Path, cfg: dict) -> dict:
    adapter = detect(source)
    try:
        data = _fetch_file(source, repo) if adapter == "file" else FETCHERS[adapter](source, cfg)
    except (urllib.error.URLError, http.client.HTTPException, OSError, KeyError, ValueError,
            IndexError, TypeError) as exc:
        raise IntakeError(f"could not fetch {source} via {adapter} ({exc}). "
                          "Check the token env vars, or use: ahk intake <id> --paste <stage> < file") from exc
    return {"adapter": adapter, "url": source, **data}


def _snapshot(repo: Path, fid: str, stage: str, n: int, data: dict) -> Path:
    path = feature.feature_dir(repo, fid) / "intake" / f"{plain_name(stage, 'stage')}-{n}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = " | ".join(f"{k}: {str(data[k]).replace('--', '- -')}" for k in ("url", "adapter", "revision"))
    path.write_text(f"<!-- {meta} -->\n"
                    f"# {data['title']}\n\n{data['text']}\n")
    return path


def _skeleton(repo: Path, fid: str, stage: str, snapshot: Path) -> None:
    path = feature.write_template(repo, fid, stage)
    text = path.read_text()
    marker = f"<!-- normalize from: {snapshot.relative_to(feature.feature_dir(repo, fid))} -->"
    if marker not in text:
        path.write_text(text.rstrip() + f"\n\n{marker}\n")


def _store(repo: Path, fid: str, stage: str, data: dict) -> dict:
    def add(state: dict) -> tuple[dict, Path]:
        # numbered and written under the lock: two stores at once never share a snapshot file
        n = 1 + sum(1 for e in state["intake"] if e.get("stage") == stage)
        snap = _snapshot(repo, fid, stage, n, data)
        entry = {"url": data["url"], "adapter": data["adapter"], "stage": stage, "revision": data["revision"],
                 "title": data["title"], "snapshot": str(snap.relative_to(repo)), "sha256": sha256_file(snap),
                 "fetched_at": now_iso()}
        state["intake"].append(entry)
        return entry, snap
    entry, snap = feature.update(repo, fid, add)
    if feature.load(repo, fid)["size"] == "standard":
        _skeleton(repo, fid, stage, snap)
    events.emit(repo, "intake_added", feature=fid, stage=stage, adapter=data["adapter"])
    return entry


def add_sources(repo: Path, fid: str, sources: list[str]) -> list[dict]:
    """Each source is 'url' or 'stage=url'; the stage is inferred when omitted."""
    cfg = config.load(repo)
    out = []
    for raw in sources:
        stage, sep, src = raw.partition("=")
        if not sep or stage not in _stage_ids(cfg):
            stage, src = "", raw
        data = fetch(src, repo, cfg)
        out.append(_store(repo, fid, stage or data["stage"], data))
    return out


def add_paste(repo: Path, fid: str, stage: str, text: str, source: str | None = None,
              revision: str | None = None) -> dict:
    """Pasted text, or text an agent fetched through an MCP server (`source` = its URL).

    Re-pasting the same source with a new revision updates that entry in place and marks the stage stale.
    """
    known = _stage_ids(config.load(repo))
    if stage not in known:
        raise IntakeError(f"paste stage must be one of {', '.join(known)}")
    data = {"adapter": "mcp" if source else "paste", "url": source or "paste",
            "title": f"{stage} ({'via MCP' if source else 'pasted'})", "text": text,
            "revision": revision or sha256_text(text)[:12]}
    with feature.locked(repo, fid):  # find-or-add is one step: the same source pasted twice is one entry
        if source:
            state = feature.load(repo, fid)
            for entry in state["intake"]:
                if entry["url"] == source and entry["stage"] == stage:
                    if entry["revision"] != data["revision"]:
                        _update(repo, fid, entry, data)
                        feature.save(repo, state)
                        feature.refresh(repo, fid)
                    return entry
        return _store(repo, fid, stage, data)


def mcp_sources(repo: Path, fid: str) -> list[str]:
    """Sources the CLI cannot re-fetch itself; an agent re-fetches them through MCP and re-pastes."""
    return [e["url"] for e in feature.load(repo, fid)["intake"] if e["adapter"] == "mcp"]


def _update(repo: Path, fid: str, entry: dict, data: dict) -> None:
    n = int(Path(entry["snapshot"]).stem.rsplit("-", 1)[1])
    _snapshot(repo, fid, entry["stage"], n, data)
    entry.update(revision=data["revision"], fetched_at=now_iso())
    # keep entry["sha256"] at the recorded value so the pin mismatch marks the stage stale


def refresh(repo: Path, fid: str) -> list[str]:
    """Re-fetch remote sources; rewrite changed snapshots; return stages that became stale."""
    cfg = config.load(repo)
    failed, fetched = [], []
    for entry in feature.load(repo, fid)["intake"]:  # the network, without the lock
        if entry["adapter"] in ("paste", "mcp"):
            continue
        try:
            data = fetch(entry["url"], repo, cfg)
        except IntakeError as exc:
            failed.append(str(exc))
            continue
        if data["revision"] != entry["revision"]:
            fetched.append((entry["snapshot"], entry["revision"], data))

    def apply(state: dict) -> None:
        for snapshot, read, data in fetched:  # only what is still as it was read: another session may have moved it
            for entry in state["intake"]:
                if entry["snapshot"] == snapshot and entry["revision"] == read:
                    _update(repo, fid, entry, data)
    feature.update(repo, fid, apply)
    stale = feature.refresh(repo, fid)
    if failed:
        events.emit(repo, "intake_refresh_failed", feature=fid, count=len(failed))
        raise IntakeError("some sources could not be refreshed (others were):\n  " + "\n  ".join(failed))
    return stale
