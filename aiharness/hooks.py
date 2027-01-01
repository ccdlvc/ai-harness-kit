"""Claude Code hook entrypoints: `ahk hook <event>` reads the hook JSON on stdin.

Policy is enforced here, not left to the agent's memory. A hook must never break a session:
any internal error is logged to .harness/hooks.log and the hook stays silent. Only the pre-tool hook answers
"ask" then: without a decision the tool call would run, past every gate.
"""
from __future__ import annotations

import json
import re
import stat
import sys
import time
import traceback
from pathlib import Path

from . import config, context, events, feature, feedback, graph, notify, update
from . import judge as judge_mod
from .judge import ledger
from .judge.kev import JudgeUnavailable  # noqa: F401
from .knowledge.redact import redact, sensitive_fields
from .util import RefusedRepository, glob_match, now_iso, repo_root

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
HOOK_JUDGE_TIMEOUT = 20.0
LOG_MAX_BYTES = 512 * 1024
FAILING = re.compile(r"\bFAIL(ED)?\b|AssertionError|Tests? failed|BUILD FAILED|\d+ failing")


_match = glob_match


def _decision(decision: str, reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


def _context(event: str, text: str) -> dict | None:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}} if text else None


def _rel(repo: Path, file_path: str) -> str | None:
    try:
        return str(Path(file_path).resolve().relative_to(repo.resolve()))
    except ValueError:
        return None


DECISIONS = {("review", "decide"), ("skills", "adopt"), ("ledger", "label"), ("feedback", "decide"),
             ("guardrail", "adopt"), ("guardrail", "retire")}
DECISION_FLAG = re.compile(r"^--(?:acc|conf)")  # --accept / --confirm and any abbreviation of them
HARNESS_WRITE = re.compile(
    r"\bcd\s+[\"']?\S*\.harness\b|\bos\.(?:rename|replace|remove|unlink|symlink|makedirs|rmdir|truncate)\s*\("
    r"|\bshutil\.\w+\s*\(|\bsponge\b|\bPath\([^)]*\.harness[^)]*\)\.(?:write|unlink|rename|replace|touch|symlink)"
    r"|__import__\(\s*[\"']aiharness")


def _simple_commands(command: str, background: str = "&") -> list[str]:
    """The command split into simple commands, line continuations joined: `a \\<newline>b; c` → `a b`, `c`.
    `background` is the pattern of the `&` that ends a command."""
    joined = re.sub(r"\\\r?\n", "", command)
    return [part for part in re.split(rf"\r?\n|;|&&|\|\||\||{background}", joined) if part.strip()]


REDIRECTION = re.compile(r"(?:(?<!\S)\d+)?(?:&>>?|>>?&?|<&?)\s*[^\s<>]*")  # `2>/dev/null`, `2>&1`, `> file`, `<file`, `&>file`
# An escaped character, a quoted text: one piece of a word. A `$(...)` in double quotes has quotes of its own
# (`"$(cat "a b")"`); one that is not read to its end is plain text. Nothing is tried twice (the atomic group).
_QUOTED = r"""\\.|"(?>(?:[^"\\$]|\\.|\$\((?:[^()"]|"[^"]*")*\)|\$)*)"|'[^']*'"""
QUOTED_TARGET = re.compile(r"""(?:(?<!\S)\d+)?(?:&>>?|>>?&?|<&?)[ \t]*(?:"[^"\n]*"|'[^'\n]*')""")  # on one line
# A text that is kept as written (quoted: a `>` or `|` in it is no operator here), or a redirection with a target
# of more than a bare word: `2>"a b"`, `2>$(mktemp).log`, `` 2>`mktemp` ``, `2>/tmp/a\ b`. Operator and target
# stand on one line: a `>` at the end of a line (of a comment, say) takes nothing from the next one.
WHOLE_REDIRECTION = re.compile(rf"""(?P<kept>{_QUOTED})|(?:(?<!\S)\d+)?(?:&>>?|>>?&?|<&?)[ \t]*"""
                               rf"""(?P<target>(?:{_QUOTED}|\$\([^()"'`]*\)|`[^`]*`|[^\s<>;|&"'`()\\])*)""", re.S)
UNREAD = "\x00"  # stands for a redirection whose target is not read to its end
ARGUMENT = "\x01"  # stands before a quoted text that is read again and is no command line as far as is known
COMMAND_TEXT = re.compile(r"(?<!\S)(?:-[A-Za-z]*c|eval)[ \t]+$")  # `sh -c`, `bash -lc`, `eval` before a quoted text


def _without_redirections(command: str) -> str:
    """The command with its redirections taken out, target and all. A quoted text stays as it is, and a target
    of more than a bare word is taken out whole, but either may hold a command the shell runs
    (`sh -c "ahk 2>$(mktemp) board"`, `>$(a; b)`): what is inside is read again as lines of its own, after the
    command. A target that cannot be read to its end (a `$(...)` with a quote or another `(` in it, a `<(...)`,
    a quote that is not closed) would need a real shell parser: `UNREAD` stands in its place, and
    `_opens_board` asks when that is where `board` could be. A quoted text that follows no `-c` or `eval` is
    read again behind `ARGUMENT`: its first word begins no command."""
    again: list[str] = []

    def cut(found: re.Match) -> str:
        if found["kept"]:
            if found[0][0] in "\"'":
                line = COMMAND_TEXT.search(found.string, max(found.start() - 16, 0), found.start())
                again.append(found[0][1:-1] if line else f"{ARGUMENT} {found[0][1:-1]}")
            return found[0]
        if re.search(r"""["'`]|\$\(""", found["target"]):
            again.append(found["target"])
        return f" {UNREAD} " if found.string[found.end():found.end() + 1] in ('"', "'", "`", "(") else " "
    body = WHOLE_REDIRECTION.sub(cut, re.sub(r"\\\r?\n", "", command))
    return "\n".join([body] + [_without_redirections(inner) for inner in again])  # each is shorter: it ends


MODULE = re.compile(r"-[A-Za-z]*m ?aiharness(?:\.__main__)?")  # `-m aiharness`, `-Bm aiharness`, `-maiharness.__main__`
COMMAND_END = r"(?<![<>])&(?!>)"  # the `&` of `2>&1` and `&>file` ends no command


BRACKETS = ("(", ")", "`")
# after these a command begins: a bracket, a word of the shell's grammar, and what takes a command line as the
# next word (`sh -c`, `bash -lc`, `eval`), whose quotes may end anywhere (`sh -c "ahk "$X" board"`)
OPENER = re.compile(r"[()`{!]|if|then|else|elif|while|until|do|time|eval|-[A-Za-z]*c")
# what may stand before the program of a simple command: an option, a word the shell expands, an unread
# redirection, an assignment, a command that runs its arguments
LEADING = re.compile(rf"[-$]|{UNREAD}$|\w+\+?=|(?:env|command|exec|nohup|sudo)$")


def _words(text: str) -> list[str]:
    """The words of a simple command: quotes stand between words, a bracket or a backtick is a word of its
    own, and a backtick that begins a word is a `$` first, as a `$(...)` leaves one: what follows it is
    expanded by the shell."""
    return re.sub(r"[`()]", r" \g<0> ", re.sub(r"[\"']", " ", re.sub(r"(?<!\S)`", " $ `", text))).split()


def _begins(tokens: list[str]) -> list[bool]:
    """For each word, whether a simple command may begin with it: nothing stands before it but what `LEADING`
    names, since the start or the last `OPENER`."""
    # ponytail: a closing bracket opens too (`x) cmd` in a `case`); pair the brackets if that asks too often
    found, begins = [], True
    for token in tokens:
        found.append(begins)
        begins = bool(OPENER.fullmatch(token)) or begins and bool(LEADING.match(token))
    return found


def _starts_board(tokens: list[str]) -> bool:
    """Whether the words of one simple command start the screen: the first word after the program that is no
    option is `board` or a target that was not read, or, where the program begins the command (as an argument
    of another it is a name: `grep -rn ahk $DIR`), a word the shell expands (`$(...)`, `$X`), to nothing
    perhaps, and then `board` may be the next. Read from the end, so that a long line is read once."""
    begins = [begin for token, begin in zip(tokens, _begins(tokens)) if token not in BRACKETS]
    tokens = [token for token in tokens if token not in BRACKETS]
    after = None  # the first word behind the one looked at that is no option
    python = next((i for i, t in enumerate(tokens) if t.rsplit("/", 1)[-1].startswith(("python", "pypy"))), len(tokens))
    for i in range(len(tokens) - 1, -1, -1):
        token = tokens[i]
        module = python < i and any(MODULE.fullmatch(form) for form in (token, " ".join(tokens[max(i - 1, 0):i + 1])))
        program = i if token.rsplit("/", 1)[-1] == "ahk" else python if module else None
        if after and program is not None and (after in ("board", UNREAD) or after[0] == "$" and begins[program]):
            return True
        if not token.startswith("-"):
            after = token
    return False


COMMENT = re.compile(r"(?:^|(?<=[\s;&|()`]))#")  # a `#` that begins a word


def _comments_ended(command: str) -> str:
    """The command without the `\\` at the end of a line that holds a comment: the shell does not join that
    line to the next."""
    return "\n".join(line[:-1] if line.endswith("\\") and COMMENT.search(line) else line
                     for line in command.split("\n"))


def _opens_board(command: str) -> bool:
    """Whether the command starts the kit's screen, which decides on a key, so only a person opens it: `board`
    is the first word after the program that is no option and no redirection (`ahk -- board`,
    `ahk 2>&1 board`; ahk has no option with a value), or what stands there may hide it: a redirection whose
    target cannot be read, a word the shell expands (that one only where the program begins its command). The
    program is `ahk` by any path, or the module `aiharness` (or its `__main__`) that a `python…` or `pypy…`
    runs with `-m`, alone, at the end of a group of short options or with the module joined to it: an argument
    of another command named `aiharness` is not it.

    The command is read twice, and either reading may ask. The first knows quotes and whole redirections, and
    takes a `\\` at the end of a line as joining it to the next, and again as not doing so after a comment. It
    is wrong where the quotes are not what they seem (an apostrophe in a comment or a here-document, a quote
    inside a `"$(...)"`), so the second takes each line as it stands, three ways: joined to the next by a `\\`
    at its end, not joined, and joined unless the line holds a comment (a comment does not go on, the command
    after it may). A quote is a character there, and a redirection goes to one bare word, or to a text in
    quotes on that line. In both `>|` is read as `>`, and `>&-` ends where it stands, as in the shell (`2>&-board`)."""
    command = re.sub(r"([<>]&-)", r"\1 ", command.replace(">|", ">"))
    ended = _comments_ended(command)
    return (any(_starts_board(REDIRECTION.sub(" ", " ".join(_words(part))).split())
                for lines in {command, ended}
                for part in _simple_commands(_without_redirections(lines), COMMAND_END))
            or any(_starts_board(_words(REDIRECTION.sub(" ", text)))
                   for lines in (command, re.sub(r"\\(\r?\n)", r"\1", command), ended)
                   for part in _simple_commands(lines, COMMAND_END)
                   for text in (part, QUOTED_TARGET.sub(" ", part))))


def _builtin_hit(command: str) -> dict | None:
    """What the kit itself always sends to a person: a decision only the user may make (accepting findings or
    mutants, deciding a review, confirming a judge's doubt, adopting a skill…) in any spelling or order, and
    writes into .harness/ the configured patterns cannot see. Best effort for writes: the signatures on
    evidence are the real control."""
    if _opens_board(command):
        return {"name": "human-decision", "always": "ask"}
    for part in _simple_commands(command):
        tokens = re.sub(r"[\"'`()]", " ", part).split()
        if not any(t.rsplit("/", 1)[-1] in ("ahk", "aiharness") for t in tokens) and "aiharness" not in part:
            continue
        words = set(tokens)
        if any(DECISION_FLAG.match(t) for t in tokens) or any(a in words and b in words for a, b in DECISIONS):
            return {"name": "human-decision", "always": "ask"}
    if HARNESS_WRITE.search(command) or (".harness" in command and re.search(r"\bgit\b.*\b(?:checkout|restore|apply)\b",
                                                                              command)):
        return {"name": "harness-state", "always": "ask"}
    return None


def _gate(repo: Path, cfg: dict, command: str, intent: str) -> dict | None:
    builtin = _builtin_hit(command)
    hits = ([builtin] if builtin else []) + [g for g in cfg.get("gate_actions", []) if re.search(g["pattern"], command)]
    if not hits:
        return None
    # a person's decision (accepting findings, deciding a review…) is never the judge's: always ask
    hit = next((g for g in hits if g.get("always") == "ask"), hits[0])
    if hit.get("always") == "ask":
        result = {"backend": "policy", "action": command, "decision": "ask_user"}
    else:
        judge = judge_mod.get(cfg)
        if hasattr(judge, "timeout"):
            judge.timeout = HOOK_JUDGE_TIMEOUT  # stay well inside the hook's own timeout
        try:
            result = judge.gate(command, intent or "no intent given")
            if result.get("decision") not in ("allow", "ask_user", "block"):
                raise ValueError("malformed judge reply")
        except Exception:  # noqa: BLE001 — any judge failure fails closed: ask the human
            result = judge_mod.none.NoneJudge().gate(command, intent)
    fields = sensitive_fields(cfg)
    try:
        ledger.record(repo, feature=feature.active(repo), stage=None, kind="gate",
                      task=redact(intent or command, fields), candidates=[redact(command, fields)],
                      result={k: v for k, v in result.items() if k != "action"}, profile=cfg.get("profile"))
    except OSError:
        pass
    decision = result["decision"]
    if decision == "allow":
        return None  # normal permission flow still applies
    events.emit(repo, "gate_ask" if decision == "ask_user" else "gate_block", action_name=hit["name"],
                feature=feature.active(repo), judge=result["backend"])
    reason = f"gated action '{hit['name']}' (judge: {result['backend']} → {decision})"
    return _decision("ask" if decision == "ask_user" else "deny", reason)


def _scope(repo: Path, cfg: dict, payload: dict, rel: str) -> dict | None:
    for pattern in cfg.get("protected", {}).get("paths", []):
        if _match(rel, pattern):
            return _decision("deny", f"{rel} is protected: file a proposal (ahk feedback) instead of editing it")
    agent = payload.get("agent_type") or payload.get("subagent_type")
    layers = cfg.get("layers", {})
    mine = next((l for n, l in layers.items() if l.get("agent", f"{n}-engineer") == agent), None)
    if mine and not any(_match(rel, p) for p in mine["paths"]):
        owner = next((l.get("agent", f"{n}-engineer") for n, l in layers.items()
                      if any(_match(rel, p) for p in l["paths"])), "another layer")
        return _decision("deny", f"{rel} is outside {agent}'s layer; it belongs to {owner} — report the needed change")
    return None


def pre_tool(repo: Path, cfg: dict, payload: dict) -> dict | None:
    tool, args = payload.get("tool_name"), payload.get("tool_input", {})
    if tool == "Bash":
        return _gate(repo, cfg, args.get("command", ""), args.get("description", ""))
    if tool in EDIT_TOOLS:
        rel = _rel(repo, args.get("file_path") or args.get("notebook_path") or "")
        return _scope(repo, cfg, payload, rel) if rel else None
    return None


def _reminder(repo: Path, rel: str) -> str:
    fid = feature.active(repo)
    if not fid or rel.startswith(".harness/") or rel.startswith("docs/"):
        return ""
    marker = repo / ".harness" / "context" / f"reminded-{fid}"
    if marker.exists():
        return ""
    try:
        problems = feature.check_before(repo, fid, "implementation")
    except (feature.FeatureError, KeyError, ValueError):
        return ""
    if not problems:
        return ""
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(now_iso())
    return (f"Reminder: feature {fid} has not passed `ahk check {fid} --before implementation`:\n- "
            + "\n- ".join(problems[:5]))


def post_tool(repo: Path, cfg: dict, payload: dict) -> dict | None:
    tool, args = payload.get("tool_name"), payload.get("tool_input", {})
    if tool in EDIT_TOOLS:
        rel = _rel(repo, args.get("file_path") or "")
        if not rel:
            return None
        feedback.note_agent_edit(repo, rel, args.get("new_string") or args.get("content") or "")
        stamp = repo / ".harness" / "context" / "graph-updated"
        if not stamp.exists() or time.time() - stamp.stat().st_mtime > 30:
            if graph.update_background(repo):
                stamp.parent.mkdir(parents=True, exist_ok=True)
                stamp.write_text(now_iso())
        return _context("PostToolUse", _reminder(repo, rel))
    if tool == "Bash":
        resp = payload.get("tool_response", "")
        text = resp if isinstance(resp, str) else (resp.get("stdout", "") + resp.get("stderr", ""))
        if FAILING.search(text):
            return _context("PostToolUse", context.signal_pointers(repo, text[-2000:]))
    return None


def session_start(repo: Path, cfg: dict, payload: dict) -> dict | None:
    try:
        update.maybe_check_in_background()  # detached, at most daily; the digest shows the cached result
    except OSError:
        pass
    return _context("SessionStart", context.l0(repo))


def prompt_submit(repo: Path, cfg: dict, payload: dict) -> dict | None:
    prompt = payload.get("prompt", "")
    if feedback.is_correction(prompt):
        feedback.capture(repo, "prompt", prompt)
    return _context("UserPromptSubmit", context.signal_pointers(repo, prompt))


def stop(repo: Path, cfg: dict, payload: dict) -> dict | None:
    feedback.scan_rework(repo)
    notify.flush(repo)
    return None


HANDLERS = {"pre-tool": pre_tool, "post-tool": post_tool, "session-start": session_start,
            "prompt-submit": prompt_submit, "stop": stop}


def _initialized(repo: Path) -> bool:
    """The repository has a harness. OSError when that cannot be known (Path.is_file hides it from Python 3.14 on)."""
    try:
        return stat.S_ISREG((repo / ".harness" / "harness.toml").stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def handle(event: str, payload: dict) -> dict | None:
    repo = None
    try:
        cwd = Path(payload.get("cwd") or ".")
        if not cwd.is_dir():
            return None
        repo = repo_root(cwd)
        if not _initialized(repo):
            return None  # not a harness-initialized repo: stay out of the way
        return HANDLERS[event](repo, config.load(repo), payload)
    except RefusedRepository as exc:
        try:
            if not _initialized(exc.repo):
                return None  # not a harness-initialized repo
        except OSError:
            pass  # cannot be known: ask
        print(f"ahk: {exc}", file=sys.stderr)  # nothing is logged: the log itself could be the link
        return _ungated(event, str(exc))
    except Exception as exc:  # noqa: BLE001 — a hook must never break the session
        if repo is not None:
            try:
                log = repo / ".harness" / "hooks.log"
                if log.is_file() and log.stat().st_size > LOG_MAX_BYTES:
                    log.replace(log.with_suffix(".log.1"))
                with log.open("a") as handle_:
                    handle_.write(f"{now_iso()} {event}\n{traceback.format_exc()}\n")
            except OSError:
                pass
        return _ungated(event, f"{type(exc).__name__}: {exc}")


def _ungated(event: str, why: str) -> dict | None:
    return _decision("ask", f"ahk could not check this call: {why}") if event == "pre-tool" else None


def main(event: str) -> int:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError):
        return 0
    if not isinstance(payload, dict):
        return 0
    out = handle(event, payload)
    if out:
        sys.stdout.write(json.dumps(out))
    return 0
