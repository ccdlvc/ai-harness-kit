---
name: decision-gate
description: "Uses the judge to choose between genuinely different approaches and to gate risky actions (dependency or lockfile changes, destructive git or file commands, deleting tests). Use before picking an approach with real trade-offs, or when a hook asks for approval of a gated action."
---

# Decision gate

The judge is pluggable: **kev** (local calibrated model), **llm** (small model as judge) or **none**
(the user decides). `harness doctor` shows which one is active. Every call is written to the decision
ledger (`.harness/ledger.jsonl`), including human overrides.

## Choosing an approach

Candidates must be concrete paths of action, not slogans:

```bash
harness judge rank "<task>" "patch OrderService.charge" "add PricingStrategy bean" "new pricing module"
```

Record the chosen option and the reason in the technical-solution artifact. If you pick a different
option than the judge's best, say why — that override is the most valuable training signal.

## Gated actions

The pre-tool hook gates commands that match `gate_actions` (dependency changes, `git push`/`reset --hard`/
`clean`, `rm -rf`, deleting tests). Decisions:

| Decision | What happens |
|---|---|
| allow | normal permission flow |
| ask_user | the user is asked; explain the intent and the blast radius |
| block | change the approach or ask the user explicitly |

Judge unavailable never means approved: it falls back to asking the user.
