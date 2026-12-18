# Doctor statuses, JSON report and offline mode

## Problem

`ahk doctor` had one boolean per check. A missing optional key (`llm judge key`) looked the same as missing
git, no line said what to run, the command always exited 0, and scripts had nothing to parse.

## Design

- Every check has a `status`, a `detail` and an `action` (none when ok). `ok` stays for older readers and is
  true exactly when the status is `ok`.

  | status | meaning | examples | symbol |
  |---|---|---|---|
  | `ok` | usable | git found | `✔` |
  | `fail` | a requirement is broken | git missing, Python below 3.11, a configuration that does not load | `✖` |
  | `warn` | works, needs attention | kit behind its remote, failed plugin refresh, repository not set up, failed index sync | `!` |
  | `optional` | a capability that is off | graphify, RAG, kev, llm key, tracker and wiki tokens, no `claude` | `○` |
  | `skipped` | not looked at | kev with `--offline`, a kit that was never checked | `–` |

- `ahk doctor --json` prints one object and nothing else on stdout: `schema_version` (1), `tier`,
  `judge_backend`, `offline`, `summary` (a count per status), `checks`. A change that removes or renames a
  field bumps `schema_version`; adding a field does not.
- Exit code: 1 when a check is `fail`, 0 otherwise, in both forms. `ahk init` prints the report and keeps
  its own exit code; `install.sh` ignores doctor's.
- `--offline` skips the only network call doctor makes, the probe of the kev server; the judge backend is
  computed as with kev down. The kit line always comes from the update cache, which `ahk update --check`,
  `ahk update` and the daily background check write.
- The tier is computed as before, from `ok`.

## Not done

An offline switch for the whole kit (`ahk update` contacts the remote because the user asked it to).
