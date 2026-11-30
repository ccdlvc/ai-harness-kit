# Technical solution — PROJ-1
## Options
A: compute in the renderer. B: separate `receipt_total` used by the renderer.
## Decision
B: separate total function, reusable and testable on its own.
## Changes
Add `receipt_total`, `render_receipt`.
## Test Matrix
Unit tests for AC-1 and AC-2.
