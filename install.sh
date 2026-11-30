#!/bin/sh
# ai-harness-kit installer. Safe to re-run.
#   ./install.sh                     CLI + Claude Code plugin + graphify + user config + doctor
#   ./install.sh --with rag,kev      also the optional local RAG and Kev judge
#   ./install.sh --no-graph          skip graphify
#   ./install.sh --dry-run           print what would happen
set -e
KIT="$(cd "$(dirname "$0")" && pwd)"
HOME_DIR="${AI_HARNESS_HOME:-$HOME/.ai-harness}"
BIN_DIR="${AI_HARNESS_BIN:-$HOME/.local/bin}"
WITH=""; GRAPH=1; DRY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --with) [ $# -ge 2 ] || { echo "--with needs a list, e.g. --with rag,kev" >&2; exit 2; }; WITH="$2"; shift 2 ;;
    --with=*) WITH="${1#--with=}"; shift ;;
    --no-graph) GRAPH=0; shift ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
run() { if [ "$DRY" = 1 ]; then echo "would run: $*"; else "$@"; fi; }
need() { command -v "$1" >/dev/null 2>&1 || { echo "missing required tool: $1" >&2; exit 1; }; }

need git
"$KIT/bin/harness" --help >/dev/null 2>&1 || { echo "Python >= 3.11 is required" >&2; exit 1; }

run mkdir -p "$BIN_DIR" "$HOME_DIR"
if [ -e "$BIN_DIR/harness" ] && [ "$(readlink "$BIN_DIR/harness")" != "$KIT/bin/harness" ]; then
  echo "refusing to replace existing $BIN_DIR/harness (not ours); set AI_HARNESS_BIN to another directory" >&2; exit 1
fi
run ln -sf "$KIT/bin/harness" "$BIN_DIR/harness"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "note: add $BIN_DIR to PATH" ;; esac

if [ ! -f "$HOME_DIR/config.toml" ]; then
  if [ "$DRY" = 1 ]; then echo "would create $HOME_DIR/config.toml"; else
    cat > "$HOME_DIR/config.toml" <<'EOF'
# ai-harness user config (this machine only). Secrets never go here: only env var names.
# [orgs]
# example-org = "~/.ai-harness/orgs/example-org"     # or: harness org add <git-url> --name example-org

[override.judge]
backend = "auto"            # auto | kev | llm | none

[override.knowledge.publish]
parent_page = ""            # your own wiki page for knowledge proposals

[override.notify]
type = "none"               # none | slack | telegram
EOF
  fi
fi

if command -v claude >/dev/null 2>&1; then
  run claude plugin marketplace add "$KIT" || echo "note: add the marketplace manually: /plugin marketplace add $KIT"
  run claude plugin install ai-harness@ai-harness-kit || echo "note: install manually: /plugin install ai-harness@ai-harness-kit"
else
  echo "note: Claude Code not found; the CLI and AGENTS.md still work with other agents"
fi

if [ "$GRAPH" = 1 ]; then
  if command -v graphify >/dev/null 2>&1; then echo "graphify already installed"
  elif command -v uv >/dev/null 2>&1; then run "$KIT/bin/harness" install graph
  else echo "note: install uv (https://docs.astral.sh/uv/) then: harness install graph"; fi
fi

for comp in $(echo "$WITH" | tr ',' ' '); do
  run "$KIT/bin/harness" install "$comp"
done

[ "$DRY" = 1 ] || "$KIT/bin/harness" doctor || true
echo "done. In a repository: harness init"
