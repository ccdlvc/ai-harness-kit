---
name: brainstorm
description: "Walks a change request through with the developer when there is no business spec, or the spec is too vague to build from: one question at a time, grounded in the code and the project's knowledge, until the developer confirms the change. The result becomes the feature's intake artifacts (biz-spec, epic, story) and the normal SDD → TDD workflow continues. Use when the user says 'brainstorm', 'change request', 'I have an idea for a change', 'the spec is unclear', 'no ticket for this', or intake finds no usable acceptance criteria."
argument-hint: "[ID] <the change in a sentence>"
---

# Brainstorm a change request

For a change nobody wrote a spec for, or whose spec cannot be built from. You and the developer shape it
together; the outcome is recorded as ordinary intake stages, so everything downstream (design, TDD, review,
verification) works exactly as for an imported ticket.

**No implementation before the developer confirms the change (step 4).** No code, no tests, no design
artifacts. A small change gets a short brainstorm, not a skipped one.

## 1. Ground it

```bash
ahk status                                   # an existing feature with a vague spec? continue that one
ahk context prepare "<the change>" --stage story
ahk knowledge search "<topic>" --scope company
```

Read what the change touches: the code (code graph first when the repo has one), existing specs of
neighbouring features under `.harness/features/`, the invariants in the AGENTS.md harness block. If the
feature already has intake artifacts, list what is missing or ambiguous in them: that list is your agenda.

List every interface the change provides or consumes (an API, an event, a shared schema) with the place of its
contract. One without a contract goes on the agenda as a question, never an assumed endpoint or field.

## 2. Walk it through

Ask **one question per message**, multiple choice when the answers can be listed, and say which answer you
would pick and why. Stop asking when you can write step 3 without guessing. For each later stage (design, implementation, review,
verification, release), think what it would have to ask the developer, and ask it now: a question found during
implementation sends the work back here. Cover, in this order:

1. **Why**: the problem, who has it, what "fixed" looks like.
2. **Behaviour**: the rules, stated on concrete examples with exact values (`<input> → <expected>`).
3. **Scope**: what is in, and what is explicitly out. Cut anything not needed for the "why".
4. **Edges**: empty, duplicate, concurrent, unauthorized, existing data, each variant the repo declares.
5. **Approach**, only when there are genuinely different ones: 2-3 options with trade-offs and your pick.
   The design itself belongs to the design stages; here you only settle what changes the requirement.

Bring findings from the code into the questions ("`OrderService.charge` already rounds half-up: keep
that?"). When several independent changes hide in the request, say so and split them into separate
features before going on.

Who decides what:

- A rule the developer decides is a decision: write it down with its source `(src: developer, <date>)`.
- A rule that belongs to product, or that the developer does not know: do not settle it by guessing.
  It becomes a question (step 5). The developer may continue on an explicit assumption.

## 3. Present the change

Show the whole change in the chat, short enough to read in one go:

- **Goal** (one or two sentences) and **Rules**
- **Scope**: in / out
- **Acceptance criteria**: `AC-n: observable outcome`, each with one example `AC-n: <input> → <expected>`
- **Properties** (`PROP-n`), when a rule must hold for every input
- **Open questions** and the assumption proposed for each
- **Size**: `small` (one layer, no contract change) or `standard`

## 4. Confirm

Ask the developer to confirm or correct it, as a question of its own: "Confirm this change as written?". An
answer to another question, or an "ok" to a detail, is not a confirmation of the whole change. Revise and show it
again until they say yes. Their confirmation
is the point where the change request is fixed; later changes go through this skill again.

## 5. Record it in the SDD

```bash
ahk feature-init <ID> --title "<title>" [--size small]      # only when the feature does not exist yet
ahk intake <ID> --paste <first intake stage> --source brainstorm --revision <YYYY-MM-DD> < notes.md
```

`notes.md` is the confirmed change from step 3 plus the decisions and who made them: the snapshot every
later line traces back to. The first intake stage is `biz-spec` (in indie mode: `story`);
`ahk status <ID>` shows it. Re-pasting with the same `--source` and a new revision after a later brainstorm marks the stage
and everything after it stale.

Then write the intake artifacts from the notes, in the shape the **analyst** agent uses (biz-spec: Goal,
Rules, Scope; epic: Outcome, Dependencies; story: Stories, Acceptance Criteria, Examples, Properties, Open
Questions), every line marked with its source. Record what is still open, and resolve what the brainstorm
answered:

```bash
ahk question add <ID> --text "..." --owner product --affects story
ahk question assume <ID> --qid Q1 --text "<the assumption the developer accepted>"
ahk question resolve <ID> --qid Q2 --text "<the answer>"
ahk record <ID> --stage biz-spec        # then epic, story
```

## 6. Continue

Go on with the **sdd-harness** skill from the stage `ahk status <ID>` names next (impact, or implementation in
indie mode and for what a small feature skips). Carry the approach chosen in step 2 into the
technical-solution stage instead of deciding it again.
