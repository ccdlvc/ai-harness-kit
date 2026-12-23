"""Publish company-scope proposals as child pages of the user's own wiki page (no team noise).

Pages are titled "[harness] <feature> — <topic>", labelled harness-proposed + feature key,
and updated in place on re-runs (page ids kept in harvest/pages.json). Content is redacted first.
"""
from __future__ import annotations

import html
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .. import config, events, feature
from ..intake import _auth_header
from ..util import http_open, read_json, sha256_text, slugify, write_json
from .redact import redact, sensitive_fields


class PublishError(Exception):
    pass


def md_to_storage(md: str) -> str:
    out, in_list, in_code = [], False, False
    for line in md.splitlines():
        if line.startswith("```"):
            out.append("</code></pre>" if in_code else "<pre><code>")
            in_code = not in_code
            continue
        if in_code:
            out.append(html.escape(line))
            continue
        bullet = re.match(r"^\s*[-*] (.*)", line)
        if bullet and not in_list:
            out.append("<ul>")
            in_list = True
        if not bullet and in_list:
            out.append("</ul>")
            in_list = False
        heading = re.match(r"^(#{1,6}) (.*)", line)
        if heading:
            n = len(heading.group(1))
            out.append(f"<h{n}>{html.escape(heading.group(2))}</h{n}>")
        elif bullet:
            out.append(f"<li>{html.escape(bullet.group(1))}</li>")
        elif line.strip():
            out.append(f"<p>{html.escape(line)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def _call(method: str, url: str, headers: dict, body: dict | list | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "Accept": "application/json", **headers})
    try:
        raw, _ = http_open(req, timeout=30)
        return json.loads(raw) if raw else {}
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise PublishError(f"{method} {url}: {exc}") from exc


def _parent(cfg: dict) -> tuple[str, str] | None:
    url = cfg.get("knowledge", {}).get("publish", {}).get("parent_page", "")
    match = re.search(r"/pages/(\d+)", url)
    if not match:
        return None
    parsed = urllib.parse.urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}", match.group(1)


def _check_ours(api: str, headers: dict, page_id: str, title: str, parent_id: str) -> None:
    """pages.json can come with a clone: update only the page this feature published under the configured parent."""
    if re.fullmatch(r"[0-9]+", str(page_id)):
        page = _call("GET", f"{api}/{page_id}?expand=ancestors", headers)
        same = str(page.get("title")).split() == title.split()  # a wiki may store it without extra spaces
        if same and parent_id in {str(a.get("id")) for a in page.get("ancestors", [])}:
            return
    raise PublishError(f"page {page_id!r} is not {title!r} under page {parent_id}: not updated. If it was renamed or "
                       "moved, remove its entry from the feature's harvest/pages.json to publish a new page")


def publish(repo: Path, fid: str, items: list[dict]) -> list[dict]:
    """items: [{"topic": str, "body": markdown}] → [{"title", "action", "page_id"|"path"}]."""
    cfg = config.load(repo)
    fields = sensitive_fields(cfg)
    hdir = feature.feature_dir(repo, fid) / "harvest"
    pages = read_json(hdir / "pages.json", {})
    parent = _parent(cfg)
    headers = _auth_header(cfg, "user_env", "token_env", f"{parent[0]}/wiki/rest/api/content") if parent else {}
    results = []
    for item in items:
        title = f"[harness] {fid} — {item['topic']}"
        body = redact(item["body"], fields)
        if not parent or not headers:
            slug = slugify(item["topic"], 40)
            local = hdir / f"publish-{slug or 'topic'}-{sha256_text(item['topic'])[:8]}.md"
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(f"# {title}\n\n{body}\n")
            results.append({"title": title, "action": "saved-locally", "path": str(local.relative_to(repo)),
                            "reason": "set knowledge.publish.parent_page and wiki token env vars to publish"})
            continue
        base, parent_id = parent
        api = f"{base}/wiki/rest/api/content"
        storage = {"storage": {"value": md_to_storage(body), "representation": "storage"}}
        known = pages.get(title)
        if known:
            _check_ours(api, headers, known["id"], title, parent_id)
            version = known["version"] + 1
            _call("PUT", f"{api}/{known['id']}", headers, {"type": "page", "title": title,
                  "version": {"number": version}, "body": storage})
            pages[title] = {"id": known["id"], "version": version}
            write_json(hdir / "pages.json", pages)  # persist after every success
            results.append({"title": title, "action": "updated", "page_id": known["id"]})
            continue
        space = _call("GET", f"{api}/{parent_id}?expand=space", headers).get("space", {}).get("key")
        created = _call("POST", api, headers, {"type": "page", "title": title, "space": {"key": space},
                        "ancestors": [{"id": parent_id}], "body": storage})
        if not created.get("id"):
            raise PublishError(f"wiki did not return a page id for {title!r}")
        pages[title] = {"id": created["id"], "version": created.get("version", {}).get("number", 1)}
        write_json(hdir / "pages.json", pages)  # persist before labels so a later failure keeps the id
        _call("POST", f"{api}/{created['id']}/label", headers,
              [{"prefix": "global", "name": "harness-proposed"}, {"prefix": "global", "name": fid.lower()}])
        results.append({"title": title, "action": "created", "page_id": created["id"]})
        events.emit(repo, "proposal_ready", feature=fid, kind="wiki", page_id=created["id"])
    write_json(hdir / "pages.json", pages)
    return results


def publish_from_dir(repo: Path, fid: str) -> list[dict]:
    """Publish every harvest/company-*.md draft; the first heading is the topic."""
    hdir = feature.feature_dir(repo, fid) / "harvest"
    items = []
    for path in sorted(hdir.glob("company-*.md")) if hdir.is_dir() else []:
        text = path.read_text()
        heading = re.search(r"^#\s+(.*)$", text, re.M)
        items.append({"topic": heading.group(1) if heading else path.stem, "body": text})
    return publish(repo, fid, items)
