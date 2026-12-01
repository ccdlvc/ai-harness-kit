"""Release guard: a change under plugin/ must come with a new plugin version, or `claude plugin update`
cannot deliver it to users. Run by CI: python -m aiharness.release <base-sha> <head-sha>."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .util import git

MANIFEST = "plugin/.claude-plugin/plugin.json"


def _version(repo: Path, rev: str) -> str | None:
    try:
        return json.loads(git(repo, "show", f"{rev}:{MANIFEST}") or "{}").get("version")
    except ValueError:
        return None


def check(repo: Path, base: str, head: str) -> tuple[bool, str]:
    if not base or set(base) <= {"0"}:
        return True, "nothing to compare (new branch)"
    changed = (git(repo, "diff", "--name-only", base, head, "--", "plugin/") or "").splitlines()
    if not changed:
        return True, "plugin unchanged"
    old, new = _version(repo, base), _version(repo, head)
    if old == new:
        return False, (f"plugin/ changed ({len(changed)} files) but its version is still {new}: bump {MANIFEST} "
                       "so `claude plugin update` delivers the change")
    return True, f"plugin version {old} → {new}"


if __name__ == "__main__":  # pragma: no cover - exercised by CI
    ok, message = check(Path.cwd(), *(sys.argv[1:3] + ["", ""])[:2])
    print(message)
    sys.exit(0 if ok else 1)
