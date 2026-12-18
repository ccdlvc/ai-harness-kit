#!/bin/sh
# Smoke test of the real entry points: the installer, the launcher and the minimal flow in a sample repository.
#   sh tests/smoke.sh
# Works only in a temporary directory: its own AHK_HOME and AHK_BIN, a fake `claude` that records how it was
# called, no network, nothing installed. Prints one `ok AC-n ...` line per criterion of the entry-point-smoke
# feature and stops at the first one that fails.
set -eu
KIT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
BASE_PATH="$PATH"
unset AHK_PYTHON  # the launcher would use it first and never look at PATH
export AHK_JUDGE=none

ok() { echo "ok $*"; }
fail() { echo "not ok $*" >&2; for f in "$TMP"/*.log; do [ -f "$f" ] && { echo "--- $f" >&2; cat "$f" >&2; }; done; exit 1; }

# a `claude` that only writes down its arguments
mkdir -p "$TMP/fake"
cat > "$TMP/fake/claude" <<EOF
#!/bin/sh
echo "\$*" >> "$TMP/claude.log"
EOF
chmod +x "$TMP/fake/claude"

# AC-1: a first install
export AHK_HOME="$TMP/home" AHK_BIN="$TMP/bin"
PATH="$TMP/fake:$BASE_PATH" sh "$KIT/install.sh" --no-graph > "$TMP/install-1.log" 2>&1 || fail AC-1 "install.sh exited $?"
[ -L "$AHK_BIN/ahk" ] && [ "$(readlink "$AHK_BIN/ahk")" = "$KIT/bin/ahk" ] || fail AC-1 "no symlink to the kit"
[ -f "$AHK_HOME/config.toml" ] || fail AC-1 "no user configuration"
ok AC-1 "install.sh --no-graph: exit 0, \$AHK_BIN/ahk is a symlink to the kit's bin/ahk, \$AHK_HOME/config.toml exists"

# AC-2: the plugin steps, in order
[ "$(sed -n 1p "$TMP/claude.log")" = "plugin marketplace add $KIT" ] || fail AC-2 "marketplace add was not the first call"
[ "$(sed -n 2p "$TMP/claude.log")" = "plugin install ai-harness@ai-harness-kit" ] || fail AC-2 "plugin install was not the second call"
ok AC-2 "claude was called with: plugin marketplace add <kit>, then: plugin install ai-harness@ai-harness-kit"

# AC-3: a second install keeps what the user wrote
echo "# mine" >> "$AHK_HOME/config.toml"
PATH="$TMP/fake:$BASE_PATH" sh "$KIT/install.sh" --no-graph > "$TMP/install-2.log" 2>&1 || fail AC-3 "the second install exited $?"
grep -qx "# mine" "$AHK_HOME/config.toml" || fail AC-3 "the user configuration was rewritten"
ok AC-3 "second install: exit 0, # mine is still there"

# AC-4: the launcher through the symlink
VERSION="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$KIT/plugin/.claude-plugin/plugin.json" | sed -n 1p)"
SAID="$("$AHK_BIN/ahk" --version 2> "$TMP/version.log")" || fail AC-4 "ahk --version exited $?"
case "$SAID" in "ahk $VERSION"*) ;; *) fail AC-4 "ahk --version printed: $SAID" ;; esac
ok AC-4 "\$AHK_BIN/ahk --version: exit 0, prints ahk $VERSION"

# AC-5: a Python that is too old, first on PATH, is asked and skipped
mkdir -p "$TMP/old"
cat > "$TMP/old/python3.13" <<EOF
#!/bin/sh
echo asked >> "$TMP/old-python.log"
exit 1
EOF
chmod +x "$TMP/old/python3.13"
PATH="$TMP/old:$BASE_PATH" "$AHK_BIN/ahk" --version > "$TMP/version-old.log" 2>&1 || fail AC-5 "ahk --version exited $?"
[ -s "$TMP/old-python.log" ] || fail AC-5 "the old python3.13 was never asked"
ok AC-5 "a python3.13 below 3.11 first on PATH was asked and skipped: ahk --version exits 0"

# AC-6: the minimal flow in a copy of the sample service
cp -R "$KIT/examples/sample-service" "$TMP/repo"
rm -rf "$TMP/repo/golden"
(
  cd "$TMP/repo"
  git init -q -b main . || exit 60
  git config user.email smoke@example.com && git config user.name smoke || exit 60
  git add -A && git commit -q -m sample || exit 60
  "$AHK_BIN/ahk" init --profile python --yes > "$TMP/init.log" 2>&1 || exit 61
  git add -A && git commit -q -m harness || exit 60
  "$AHK_BIN/ahk" doctor --offline > "$TMP/doctor.log" 2>&1 || exit 65
  # a rendered file goes missing: a dry run has something to say, and must not bring it back
  RENDERED="$(ls .claude/agents/*.md | sed -n 1p)"
  [ -n "$RENDERED" ] && rm "$RENDERED" || exit 63
  echo "$RENDERED" > "$TMP/rendered.txt"
  git status --porcelain > "$TMP/before.txt"
  "$AHK_BIN/ahk" render --dry-run > "$TMP/render.log" 2>&1 || exit 62
  git status --porcelain > "$TMP/after.txt"
  [ ! -e "$RENDERED" ] || exit 64
) || fail AC-6 "step $? failed (60: git, 61: ahk init, 62: ahk render --dry-run, 63: nothing rendered, 64: the dry run wrote the file, 65: ahk doctor --offline)"
grep -qF -- "$(cat "$TMP/rendered.txt")" "$TMP/render.log" || fail AC-6 "the dry run did not name the missing file"
cmp -s "$TMP/before.txt" "$TMP/after.txt" || fail AC-6 "ahk render --dry-run changed the repository"
ok AC-6 "sample service: ahk init --profile python --yes exit 0; ahk render --dry-run exit 0, git status --porcelain is unchanged"

# AC-7: no Claude Code on PATH. The tools the installer needs are linked into one directory, then every
# directory holding a `claude` leaves the PATH (it may be the one git or python live in).
mkdir -p "$TMP/tools"
for tool in git python3 python3.11 python3.12 python3.13; do
  found="$(command -v "$tool" 2>/dev/null)" && ln -s "$found" "$TMP/tools/$tool"
done
CLEAN="$TMP/tools"
OLD_IFS="$IFS"; IFS=:
for dir in $BASE_PATH; do
  case "$dir" in /bin|/usr/bin) CLEAN="$CLEAN:$dir"; continue ;; esac  # sh, sed, readlink: never dropped
  [ -f "$dir/claude" ] && [ -x "$dir/claude" ] || CLEAN="$CLEAN:$dir"
done
IFS="$OLD_IFS"
if PATH="$CLEAN" command -v claude > /dev/null 2>&1; then fail AC-7 "claude lives in a system directory and cannot be hidden"; fi
AHK_HOME="$TMP/home-2" AHK_BIN="$TMP/bin-2" PATH="$CLEAN" sh "$KIT/install.sh" --no-graph > "$TMP/install-3.log" 2>&1 \
  || fail AC-7 "install.sh exited $?"
grep -q "note: Claude Code not found" "$TMP/install-3.log" || fail AC-7 "the note is missing"
ok AC-7 "no claude on PATH: exit 0, prints note: Claude Code not found"

# AC-8: a file that is not ours stays
mkdir -p "$TMP/bin-3"
echo "someone else's" > "$TMP/bin-3/ahk"
STATUS=0
AHK_HOME="$TMP/home-3" AHK_BIN="$TMP/bin-3" PATH="$TMP/fake:$BASE_PATH" sh "$KIT/install.sh" --no-graph > "$TMP/install-4.log" 2>&1 || STATUS=$?
[ "$STATUS" = 1 ] || fail AC-8 "install.sh exited $STATUS"
grep -q "refusing to replace existing" "$TMP/install-4.log" || fail AC-8 "the refusal is missing"
[ "$(cat "$TMP/bin-3/ahk")" = "someone else's" ] || fail AC-8 "the file was replaced"
ok AC-8 "an ordinary file at \$AHK_BIN/ahk: exit 1, prints refusing to replace existing, the file is unchanged"
