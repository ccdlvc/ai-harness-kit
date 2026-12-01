# Invariants

Rules every change must keep. Agents may propose edits; only people apply them.

- Tests first (RED → GREEN → refactor); every acceptance criterion has a test that names its id.
- Remove superseded code, tests and fixtures in the same change.
- No secrets in code or logs; sensitive fields are masked.
