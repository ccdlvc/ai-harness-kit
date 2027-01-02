# `ahk board`: the harness in one terminal screen

Date: 2026-12-31. Status: approved by the user on 2026-12-31.

## Why

`ahk monitor` shows numbers in a browser, and everything else is one command at a time. Someone who manages
the work wants to see from above how a project is doing, what is stuck and what waits for them, and to answer
it there. The idea comes from OpenFactory's terminal screen; the kit takes the screen, not the runner.

## Scope

One feature, `board`: the screens, the decisions, and the guard that keeps decisions a person's.

Not in it: who is doing what right now (reads running transcripts, a later feature), tokens and goals (the
`ahk monitor` page has them), recording the release stage, chat, accounts, starting agents, mouse, themes.

## Command

`ahk board` opens the screen for the repository of the working directory. macOS and Linux, `curses` from the
standard library: no new dependency.

It needs a real terminal on both stdin and stdout. Without one it prints why and which `ahk` commands do the
same, and exits with code 2. There is no flag that turns this off.

## Structure

New package `aiharness/tui/`:

| File | Holds | Depends on |
|---|---|---|
| `views.py` | One pure function per screen: data in, list of lines out, for a given width and height | nothing but the data |
| `actions.py` | What the screens show, read from feature state and events; what waits for the person; and each decision as a call into existing code | `feature`, `review`, `events` |
| `loop.py` | A pure step function (state and key in, state and call out) and the `curses` loop around it | `views`, `actions` |

Data is read from this repository's `state.json` files and `events.jsonl`, every 5 seconds. Not from
`monitor.summary()`: that scans the transcripts of every project, which is too slow for a screen that refreshes.

The evidence rows take most of a second to read (the review row runs git), so they are read in a thread
beside the loop that reads the keys (`loop.Reading`): asked for on Enter on a feature, on `e` and on every
refresh while the page is shown, the one after a decision too. The loop draws the rows it has and never waits;
until the first rows of a feature are there the page says that the evidence is being read. One reading runs at
a time, a fault in it is a row, and `q` does not wait for it. The readers write nothing and take no feature
lock, so a decision made meanwhile is not held up by them. A reading has no time limit: one that never ends
(a git that hangs) keeps every later reading from starting, and the page keeps the rows it has without saying
so; the keys still answer and `q` leaves.

### A refused confirmation leaves a trace

Today a stage the judge does not approve only prints and exits: nothing on disk says that it waits. So
`feature.record` emits the event `confirmation_needed` (feature, stage, the checks) before it raises
`NeedsConfirmation`. A stage waits for confirmation while it is the feature's current stage, is not recorded,
and has such an event. A new event type changes no stored data that exists.

## Screens

| Key | Screen |
|---|---|
| `h` | Overview: features done, reviews sent back, verify failed and blocked, gates that asked, over 7 days; how many items wait |
| `n` | What needs you: one line per waiting decision, with how long it has waited |
| `f` | Features by stage: the features are listed under a heading per stage; `Enter` opens a feature |
| `e` | Evidence of the open feature: RED, GREEN, review, verify, mutation, and acceptance criteria without a test |
| `p` | Pick another project the kit knows (`projects.known()`), for looking only |
| `?` | Every key |
| `q` | Leave |

A terminal smaller than 80 by 24 shows one line that says so instead of a broken layout.

## Decisions

Only on the `n` screen, and only for the repository `ahk board` was opened in. A project picked with `p` is
read-only: its waiting items show the `ahk` command to run there.

| Waiting item | Key | Calls |
|---|---|---|
| The current stage, which the judge did not approve (a story, or any other stage) | `c` | `feature.record(repo, fid, stage, confirm=True)` |
| A review that was escalated | `a` | `review.decide(repo, fid, role, "accept", reason)` |
| A review that was escalated | `r` | `review.decide(repo, fid, role, "rework", reason)` |

A release that waits, and an open question for the user that is no escalation, are listed with their `ahk`
command and have no key.

One decision goes like this:

1. `Enter` on a line shows what is being decided: the names of the checks the judge did not approve for the
   stage, or the reviewer's open findings. It scrolls.
2. The action key. Accept and rework ask for a reason, which may not be empty.
3. A confirmation screen repeats the feature, the role, the choice and the reason. Confirm and rework go on
   with `y` and `Enter`. Accept overrides a reviewer, so it goes on only when the feature's id is typed in full,
   then `Enter`. Anything else cancels.
4. The result, or the error of the called function word for word, stays on the screen until a key is pressed.

The calls are the ones the CLI makes, so signatures, the ledger and the feature lock behave the same. A
feature whose lock is held reports that and runs nothing. The look at the lock and the decision are two steps
(`feature.busy`, then the call), so another writer can still take the lock in between, and the decision then
waits for it as the CLI does: a lock is held for one read, modify and write. `ahk review decide` asks git for the
state of the tree before it takes the lock; from the screen that one git call runs under the lock the screen holds. A review decision reads the
state before it, decides and reads the state after it under one lock (`review.decide` takes it again), so
the line names a choice as recorded only when this decision closed the question. The confirmation of a stage
does not: `feature.record` asks the judge, which must not wait under the lock, so the state before is read
outside it, and a stage another command records in that moment is named as recorded by this key.

## Keeping decisions a person's

- No terminal, no screen (see Command).
- The hook treats `ahk board` as `human-decision`, which always asks, when an agent runs it through its shell.
  The module form counts too, however `-m` is written: `python3 -m aiharness`, `-Bm aiharness`, `-maiharness`,
  `-m aiharness.__main__`, under `python…` or `pypy…`.
- No flag skips the confirmation.

Known limit: an agent that drives a real terminal can press keys. The same holds for typing the CLI commands
there today, so the screen makes nothing worse. The hook reads the command as it is written, and it is no
shell parser. It reads it twice, and either reading may ask: once with quotes and whole redirections, once
line by line as it stands, because quotes are not what they seem after an apostrophe in a comment or a
here-document.

- It sees through options and redirections between the program and `board`: `2>&1`, `2>| file`, `2>&-board`,
  a target that is quoted or a `$(...)` (`2>"/tmp/a b"`, `2>$(mktemp)`). Operator and target stand on one line.
- What a quoted text or such a target holds is read as a command of its own: `sh -c "ahk 2>$(mktemp) board"`,
  `foo >$(ahk board)`, `echo "$(ahk 2>"a b" board)"`.
- It asks on the safe side, whatever follows, when the first word after the program is one the shell expands
  (`ahk $(true) board`, `ahk $X`: it may expand to nothing) or a redirection target it cannot read to its end
  (a `$(...)` with another `(` inside, a `<(...)`).
  This also asks where `ahk` is only an argument of another command (`ln -sf "$KIT/bin/ahk" "$BIN_DIR/ahk"`,
  `grep -rn ahk $DIR`): a rule that asked only where the program begins its command was tried and let real starts
  of the screen through (`MSG="a b" ahk $X`, `sudo -u root ahk $X`), so it was taken out again.
- It does not see: a command word or a program name spelled with quotes or a backslash inside it, or as a
  pattern where a file of that name is (`b""oard`, `bo\ard`, `boar[d]`, `a""hk`); a program held in a variable
  or named by `eval`, an alias or a script; a target with a blank inside a quoted command line whose quotes
  are escaped (`sh -c "ahk 2>\"a b\" board"`); an expansion to nothing or a brace joined to the word or to the
  program (`ahk board$X`, `ahk$X board`, `$@ahk board`, `ahk {,} board`, `ahk b{oard,}`); a quote in a comment
  followed by a target the line-by-line reading cannot read (`# it's`, then `ahk >$'a b' board` on the next
  line; `# say "`, then `ahk <<<"a b" board`); escaped backticks inside a target in backticks
  (``ahk >`echo \`echo f\`` board``).

## Safe drawing

Every string that comes from a repository (feature ids, findings, reasons, project names) has terminal
control codes removed before it is drawn. A long finding is wrapped on the page of one item, which scrolls;
every other line is cut to the width of the terminal.

## Errors

- Reading the data fails: the last data stays, with one line above the keys of every page that says what
  failed; `a reason is required` and `cancelled` stand there first. An unreadable `state.json`
  is one line with its error, as on the monitor page.
- A decision fails: its error is shown, nothing is retried. The line says what is on disk after the fault:
  `not done: <fault>` when neither the stage nor, for a review, verdict and ledger were written (a round counted
  on the way, with its question, is no decision); `recorded <stage>, but then: <fault>` when the stage was saved
  before the fault (the events of `feature.record` come after the save); `<choice> recorded for <role> of
  <id>, but then: <fault>` when the escalation question was closed (only the round's bookkeeping was left);
  `<choice> may have been recorded for <role> of <id>, but then: <fault>` with `check: ahk review status <id>`
  when the verdict or the ledger was written and the question is still open.
- The terminal is resized: the next refresh draws for the new size.

## Tests

Tests first, `unittest`, none needs a terminal except the last.

- Each view: sample data gives the expected lines; an empty project; a string with control codes; a narrow width.
- `actions`: the waiting items read from state are the right ones; each decision calls the right function
  with the right arguments; an empty reason, a `y` for accept, or any other key calls nothing.
- No terminal gives exit code 2 and names the commands.
- The hook asks when an agent runs `ahk board`.
- A picked project offers no decision.
- One smoke test of the loop through a pty: it opens, draws the overview and leaves on `q`.

## Compatibility

No stored data changes: decisions are written by the existing functions. One new command, exit code 2 only
for the missing terminal. `plugin/` is touched only if the hook's list lives there; then the plugin version
and the changelog move with it.

## Later

- Who is doing what right now, and how long each has been quiet.
- Tokens and goals as screens, if the web page proves not enough.
