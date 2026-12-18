# Staying up to date

Nothing updates today: GitHub Actions are bumped by hand, the pinned components in `core/versions.toml`
(mcp-local-rag, graphify, kev) say "bump deliberately", users of the kit have no update command, and the
plugin version never moves, so `claude plugin update` cannot tell a new plugin from the installed one.
Decisions taken without a brainstorm round at the user's request (2026-12-02).

## 1. Repository dependencies

`.github/dependabot.yml`: weekly grouped pull requests for GitHub Actions (the only package ecosystem the repo
has; the kit itself has no runtime dependencies).

## 2. Pinned components

- `ahk versions check [--write] [--min-age-days N]` compares each pin in `core/versions.toml` with the stable
  releases on its registry (npm for mcp-local-rag, PyPI for graphify, GitHub releases for kev) and proposes
  the newest release at least `N` days old (default 7: freshly published packages are the usual supply-chain
  risk; a project that releases daily still gets its aged releases proposed). Pre-releases, drafts and yanked
  files are skipped. `--write` edits the pins in place, keeping comments. Kev's weights tag is left alone (tied to the
  model weights, bumped with them by hand).
- `.github/workflows/components.yml` runs it weekly (and on demand) and opens a pull request with the
  report. The pull request asks for `ahk eval run` before merging, as `versions.toml` always required.
  Repository setting needed: "Allow GitHub Actions to create and approve pull requests". Pull requests
  created with the workflow token do not trigger CI by themselves: re-run CI from the pull request.

## 3. The kit itself

- `ahk update --check` fetches the kit's checkout and reports how far behind its upstream branch it is.
- `ahk update` fast-forwards the checkout (refusing when it has local changes or local commits), prints
  what changed, then refreshes the Claude Code plugin (`claude plugin marketplace update` +
  `claude plugin update`; restart Claude Code to load it) and reminds to run `ahk render` in initialized
  repositories so generated agents pick up new templates.
- The checkout and the plugin are reported separately. A plugin command that exits non-zero is
  `plugin: failed (...)` and `ahk update` exits 1; the outcome is kept in the update cache, so the next
  `ahk update` runs the plugin step again although the checkout is current, `ahk doctor` shows it, and
  `ahk update --plugin` runs that step alone (no fetch, no Git change).
- Notification: the session-start hook starts a background check at most once a day; the session digest
  shows "update available" from the cached result. User config:
  ```toml
  [update]
  check = true      # daily background check (false: never contact the remote)
  auto = false      # true: apply fast-forward updates in the background (off by default: code that
                    # runs in hooks should not change without the user knowing)
  ```
- `ahk --version` prints the kit version (`plugin/.claude-plugin/plugin.json`) and commit; `ahk doctor`
  shows the cached update state without touching the network.

## 4. Releases

The plugin version is the kit version. A CI job fails when `plugin/` changes without a version change in
`plugin/.claude-plugin/plugin.json`, so every plugin change reaches users through `claude plugin update`.
This change bumps it to 0.2.0.

## Tests

versions check against fake registries (update, too new, error, write keeps comments); update check/apply on
a local remote (behind, dirty, ahead, fast-forward, plugin refresh skipped without `claude`); daily notice
from the cache and the opt-out; background check spawned only when the cache is stale; version-bump guard on
a temporary repository.
