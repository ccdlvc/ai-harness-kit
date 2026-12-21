# Concurrent updates of a feature's state

## Problem

`state.json` of a feature was written atomically, but every change to it was load, modify, save with nothing
in between to stop a second process. Two sessions on one feature lost each other's work:

- two `ahk question add` at once both created `Q1`, and one question disappeared;
- `ahk record` read the state, waited for the judge, then wrote back what it had read, overwriting whatever
  another session had added meanwhile; and because it pinned the intake snapshots at write time, a stage could
  be recorded with a snapshot the judge never saw;
- every `ahk status` (it marks stale stages) saved the whole state as well;
- two pastes at once numbered their snapshot file the same and one overwrote the other;
- two review syncs at once on a new verdict took two snapshots, which counts one round twice.

## Design

- One lock per feature: a file lock (`fcntl.flock`, as the ledger uses) on `state.lock` in the feature's
  folder. `feature.locked(repo, id)` holds it; `feature.update(repo, id, change)` reads the state under it,
  applies `change(state)` and saves. The thread that holds the lock may take it again, so one writer can
  call another (review sync → escalation → add a question).
- The lock is held for read, modify, write only. The network, the judge, exit checks and test runs stay
  outside it. A killed holder releases the lock (the operating system does); waiting has no timeout.
- Changes that never conflict, because they are applied to the state just read: adding, assuming and
  resolving a question, storing intake, marking stages stale. Question ids and snapshot numbers are assigned
  under the lock, and the snapshot file is written under it.
- `ahk record` does its checks and the judge without the lock, then takes it and looks again at the state
  as it is now:
  1. what `ahk check --before` checks (upstream stages recorded and not stale, no blocking question);
  2. that the artifact and the intake snapshots of the stage are byte for byte what was judged, and that no
     snapshot was added to the stage.

  If both hold it writes that stage's record into the fresh state, so unrelated changes survive. Otherwise it
  raises `feature.Conflict`: `error: conflict: <stage> changed while it was being recorded (<what>); run the
  command again`, exit 1, the state file untouched, no event.
- `ahk intake --refresh` fetches without the lock and, under it, updates only the entries that still have
  the revision it read.
- Review sync and decide run under the feature's lock. The verdict file itself is written by the reviewer
  agent, not by `ahk`, and is not locked.
- The active-feature marker is replaced atomically (temporary file, then rename).
- Events are emitted after the write succeeded.
- Nothing is added to `state.json`: a state written by an earlier release is read and written as it is. The
  render ignores `state.lock` (and the ledger's lock file).

## Limits

- No `fcntl` (Windows), or a file system that refuses the lock (some network mounts): no lock, as for the
  ledger; writers are then not serialized, as before this change.
- Creating a feature is not locked; two `ahk feature-init` of the same id at once are not handled.
- A user confirmation given to `ahk record --confirm` is written to the ledger before the stage is written;
  a conflict after it leaves that ledger entry, and the next run carries the confirmation.
