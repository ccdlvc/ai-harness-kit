# Contributing

## Setup

The kit is stdlib Python (≥ 3.11) with nothing to install.

```bash
PYTHONPATH=.:tests python3.12 -m unittest discover -s tests
```

## Changes

- Write the test first; a change without a failing test first is not reviewed.
- Keep it stdlib: no new runtime dependency.
- Only synthetic examples. No real tickets, specs, service names, hosts or domain rules — organization
  content belongs in a private org pack (`examples/org-pack` shows the shape).
- A change under `plugin/` needs a new version in `plugin/.claude-plugin/plugin.json` (CI checks), and a
  line in `CHANGELOG.md`.
- Commit messages: `<type>: <description>` with type `feat`, `fix`, `refactor`, `docs`, `test`, `chore`,
  `perf` or `ci`.
- A larger change starts with a short design note in `docs/superpowers/specs/`.

## Releases

Bump the plugin version, add the `CHANGELOG.md` section, then tag the commit `vX.Y.Z`.

## Security

Do not open a public issue for a vulnerability: see `SECURITY.md`.
