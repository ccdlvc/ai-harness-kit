"""Runtime signals (design §5.2): read-only APM adapters for debug context. Datadog logs for now."""
from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from .util import credential_host_ok, http_open


def recent_errors(repo: Path, cfg: dict, limit: int = 10, minutes: int = 60) -> list[dict] | None:
    """The service's recent error logs, or None when no APM is configured, keys are missing or it is down."""
    obs = cfg.get("observability", {})
    if obs.get("apm") != "datadog":
        return None
    url = (obs.get("url") or f"https://api.{obs.get('site', 'datadoghq.com')}").rstrip("/") + "/api/v2/logs/events/search"
    api = os.environ.get(obs.get("api_key_env", "AHK_DD_API_KEY"), "")
    app = os.environ.get(obs.get("app_key_env", "AHK_DD_APP_KEY"), "")
    if not (api and app) or not credential_host_ok(url, url):  # https only (plain http for localhost)
        return None
    service = str(cfg.get("service") or "")
    if not re.fullmatch(r"[\w.-]{1,100}", service):  # harness.toml is untrusted: never let it widen the query
        service = repo.name
    body = {"filter": {"query": f"service:{service} status:error", "from": f"now-{minutes}m", "to": "now"},
            "sort": "-timestamp", "page": {"limit": limit}}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "DD-API-KEY": api, "DD-APPLICATION-KEY": app})
    try:
        raw, _ = http_open(req, timeout=15)
        data = json.loads(raw)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return None
    rows = [d.get("attributes") or {} for d in data["data"] if isinstance(d, dict)]
    return [{"at": str(a.get("timestamp", "")), "message": str(a.get("message", ""))} for a in rows][:limit]
