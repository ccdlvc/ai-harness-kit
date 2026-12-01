"""Company knowledge into the `company` scope (design §5): pages handed over after an MCP fetch (`add`) or
pulled from Confluence with the user's own tokens (`sync`). Written with provenance front matter, redacted.
"""
from __future__ import annotations

import datetime as _dt
import http.client
import json
import re
import urllib.error
import urllib.parse
from pathlib import Path

from .. import intake
from ..util import read_json, sha256_text, slugify, write_json
from . import frontmatter, scopes
from .redact import redact, sensitive_fields

SYNC_PAGES_MAX = 500  # pages read per sync run


def company_dir(cfg: dict) -> Path:
    org = cfg.get("org", "none")
    return scopes.scope_dir("company", org) if org and org != "none" else scopes.scope_dir("company")


def _newer(new: str, old: str) -> bool:
    """Version numbers compare as numbers; anything else (SHAs, timestamps) has no order: different = newer."""
    if new.isdigit() and old.isdigit():
        return int(new) > int(old)
    return new != old


def _slug(source: str) -> str:
    """One file per page: a wiki page id when the URL has one (titles change), else the URL plus its hash."""
    parsed = urllib.parse.urlparse(source)
    page = re.search(r"/pages/(\d+)", parsed.path)
    if page:
        return slugify(f"{parsed.netloc}-page-{page.group(1)}", 120, "page")
    return f"{slugify(source, 60, 'page')}-{sha256_text(source)[:8]}"


def add(repo: Path, cfg: dict, text: str, source: str, revision: str, title: str | None = None,
        classification: str | None = None) -> Path | None:
    """Write one page; None when the stored revision is the same or newer. A stored classification is kept
    unless a new one is given (a sync never lowers a label someone set)."""
    if not source.strip() or not str(revision).strip():
        raise ValueError("a page needs --source and --revision (provenance)")
    if not text.strip():
        raise ValueError("the page text is empty; pipe it in: ahk knowledge add … < page.md")
    path = company_dir(cfg) / f"{_slug(source)}.md"
    stored_meta: dict = {}
    if path.is_file():
        try:
            stored_meta = frontmatter.parse(path.read_text())[0]
        except ValueError:
            stored_meta = {}
        stored = str(stored_meta.get("source_version", ""))
        if stored and not _newer(str(revision), stored):
            return None
    classification = classification or stored_meta.get("classification")
    slug = path.stem
    meta = {"id": slug, "scope": "company", "title": title or source, "source": source,
            "source_version": str(revision), "last_synced_at": _dt.date.today().isoformat(), "status": "active",
            "authority": "official"}
    if classification:
        meta["classification"] = classification
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f"# {title or source}\n\n{redact(text, sensitive_fields(cfg)).strip()}\n"
    path.write_text(frontmatter.dump(meta, body))
    return path


def _cql(wiki: dict, since: str | None) -> str:
    cql = "type = page"
    if wiki.get("spaces"):
        cql += f" AND space in ({', '.join(json.dumps(s) for s in wiki['spaces'])})"
    if wiki.get("keywords"):
        cql += " AND (" + " OR ".join(f"text ~ {json.dumps(k)}" for k in wiki["keywords"]) + ")"
    if since:
        cql += f' AND lastmodified >= "{since}"'
    return cql


def sync(repo: Path, cfg: dict) -> dict:
    """Pages of the org pack's wiki spaces matching its keywords, changed since the last complete sync. The
    position is saved only after a complete run, one day early (time zones, index lag; repeats are skipped)."""
    wiki = cfg.get("knowledge", {}).get("wiki", {})
    site = str(wiki.get("site", "")).rstrip("/")
    if wiki.get("type", "confluence") != "confluence" or not site:
        raise ValueError('configure [knowledge.wiki] type = "confluence", site, spaces, keywords in the org pack')
    state = company_dir(cfg) / f".sync-{sha256_text(_cql(wiki, None))[:8]}.json"  # per spaces and keywords
    since = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
    query = urllib.parse.urlencode({"cql": _cql(wiki, read_json(state, {}).get("since")),
                                    "expand": "body.storage,version", "limit": 50})
    url, host = f"{site}/wiki/rest/api/content/search?{query}", urllib.parse.urlparse(site).netloc
    written = seen = 0
    complete = False
    while url and seen < SYNC_PAGES_MAX:
        try:
            raw, _ = intake._get(url, intake._auth_header(cfg, "user_env", "token_env", url))
            data = json.loads(raw)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise ValueError(f"wiki sync failed at {url.split('?')[0]}: {exc}") from exc
        for page in data.get("results", []):
            seen += 1
            source = f"{site}/wiki{page.get('_links', {}).get('webui', '/pages/' + str(page.get('id')))}"
            text = intake.html_to_text(page.get("body", {}).get("storage", {}).get("value", ""))
            if add(repo, cfg, text, source, str(page.get("version", {}).get("number", "")), title=page.get("title")):
                written += 1
        links = data.get("_links", {})
        nxt = f"{links.get('base') or site + '/wiki'}{links['next']}" if links.get("next") else None
        complete = nxt is None
        url = nxt if nxt and urllib.parse.urlparse(nxt).netloc == host else None  # never follow off the site
    if complete:
        company_dir(cfg).mkdir(parents=True, exist_ok=True)
        write_json(state, {"since": since})
    return {"written": written, "seen": seen, "complete": complete}
