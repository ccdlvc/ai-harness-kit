# Invariants

Rules every change must keep. Agents may propose edits; only people apply them.

- Tests first (RED → GREEN → refactor); every acceptance criterion has a test that names its id.
- Remove superseded code, tests and fixtures in the same change.
- No secrets in code or logs; sensitive fields are masked.
- Standard library only (Python ≥ 3.11) plus Git: no new runtime dependency.
- Only synthetic examples: no real tickets, specs, service names, hosts or domain rules in the kit.
- A change under `plugin/` bumps `plugin/.claude-plugin/plugin.json` and adds a `CHANGELOG.md` line.
- CLI exit codes and stored feature, evidence and result data stay compatible with the previous release.
- `blocked` is never a pass: a suite that did not run cannot let a gate through.
- A larger change starts with a short design note in `docs/superpowers/specs/`.
