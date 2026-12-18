# Structured status and explicit feature ids

## Problem

An agent that reopens a session learned where a feature stands by reading the text table of `ahk status`.
Blockers existed only as sentences. Without an ID the command follows the active feature, one marker per
repository that `ahk use` and `ahk feature-init` in any other session overwrite, so a session working on
feature A could continue on feature B.

## Design

- `feature.status(repo, id)` returns the report as data. `ahk status [ID] --json` and `ahk resume [ID] --json`
  print it; the text table and the "Next:" sentence are built from the same report and did not change.

  | field | content |
  |---|---|
  | `schema_version` | 1; removing or renaming a field bumps it, adding one does not |
  | `state` | `not_initialized`, `proposal`, `no_feature`, `blocked`, `stale`, `in_progress`, `done` |
  | `feature` | `id`, `title`, `size`, `mode`; null in the first three states |
  | `stage` | the first stage, in the configured order, that is not recorded; null when done |
  | `stages` | `id`, `status` (`recorded`, `stale`, `pending`), `judge` when one approved it |
  | `blockers` | `code` (`question_open`, `stage_stale`), `stage`, `owner` (one name: who was asked, or the stage's first role), `text`, `action`; a question also has `id` |
  | `questions` | the open questions, assumed ones included |
  | `next` | `stage`, `title`, `verb`, `artifact`, `roles`, `command` |
  | `features` | only without a selected feature: the features here, `id` and `stage` |
  | `goal` | only when the repository has a goal: what `ahk plan status` computes |

- `state` describes `stage`: `blocked` when an open question without an assumption blocks it (its own scope:
  the stage and everything upstream), else `stale`, else `in_progress`. `blockers` lists those questions and
  every stale stage. When blocked, `next.command` is the command that answers the first question (with a placeholder for the
  answer: it is the user's to give), while the text form keeps naming `ahk record`.
- Exit code of the JSON form: 0 whenever a report was printed, whatever the state; 1 for an error (unknown
  ID, a configuration that does not load), with the message on stderr and nothing on stdout. The text form
  keeps its exit codes (1 without a feature and without a goal).
- An explicit ID never reads the active marker.
- Plugin: the feature command and the `sdd-harness` skill settle the ID once (given by the user, or
  `feature.id` of `ahk status --json`) and name it in every later command.

## Not done

Two processes writing one feature's state at the same time (roadmap C2); refusing a state-changing command
that has no ID; `--json` for `ahk check` and `ahk review status`.
