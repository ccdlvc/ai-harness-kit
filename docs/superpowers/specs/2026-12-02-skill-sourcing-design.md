# Public skill sourcing — design

Date: 2026-12-02 · Status: approved (autonomous mode) · Group A of the post-gap roadmap

## Why

Layer agents do better work with good engineering skills (testing patterns, framework idioms, review
checklists). Many exist in public repositories, but a skill is instructions an agent follows with the
user's permissions: a third-party skill is a supply-chain channel for prompt injection and for scripts
that run on the user's machine. Stack profiles also name skills (`skills = ["python-patterns", …]`) that
only exist when one particular plugin is installed, so most users see names they cannot load.

## What

`ahk skills` finds skills in trusted public sources, brings one in pinned to a commit, scans it, and lets a
person adopt it — recorded like any other decision. Adopted skills live in the repository and are wired
into Claude Code and into the layer agents that should use them.

### Sources

`[skills.sources.<name>]` with `repo`, `ref` and optional `paths` (folders to fetch). Defaults:
`anthropic` (github.com/anthropics/skills), `superpowers` (github.com/obra/superpowers), `ecc`
(github.com/affaan-m/ECC — the source of the skill names in the stack profiles). The table is trusted-only:
the kit, an org pack or the user's config may add or remove sources; a project may not. Stars and
popularity are not trust: every skill is scanned whatever its source.

Each source is fetched with git (shallow, sparse to `paths`) into `~/.ai-harness/cache/skills/<name>/`. A
skill is a folder holding `SKILL.md`; its name, description and license come from the front matter
(folded descriptions included), else the folder name and a `LICENSE*` file beside it or at the source's
root.

### Commands

- `ahk skills search <query> [--source S] [--offline]` — refresh the sources (unless offline) and list the
  best matches by stemmed similarity of name and description, with source, license and whether adopted.
- `ahk skills add <source>/<skill> [--layer L]…` — copy the skill as of the source's current commit into
  `.harness/proposals/skills/<skill>/` (gitignored), scan it, write `proposal.json` (source, repo, commit,
  path, license, digest, findings, layers) and print the findings.
- `ahk skills adopt <skill> [--accept ID]…` — the gate. Refused when a finding is fatal, or when a
  blocking finding is not accepted by its id or its rule name, or when the proposal changed since it was
  scanned. Otherwise the skill moves to `.harness/skills/<skill>/` (committed), an entry is added to
  `.harness/skills.lock`, and the decision goes to the ledger (kind `decision`, with the accepted
  findings).
- `ahk skills status` — adopted skills (source, commit, layers, whether intact) and the profile's
  suggested skills, each marked adopted, available locally (user or plugin skills on this machine), or
  adoptable from a source.
- `ahk skills verify [--upstream]` — every adopted skill still matches its lock digest and passes today's
  scan rules; `--upstream` also fetches the pinned commit and checks the content is what the source
  published there. Exit 1 on any problem.
- `ahk skills update [<skill>]` — fetch, and when a source changed an adopted skill, stage the new version
  as a proposal with its findings: adopting it again is the only way in. Never automatic.
- `ahk skills retire <skill> --reason …` — remove it, its lock entry and its rendered copy; ledger
  decision.

### The scan

Every file of the skill, each finding with an id `rule@file:line` (or `rule@file`):

| Level | Rule | What |
|---|---|---|
| fatal | `hidden-bidi` | bidirectional control characters: text that reads differently than it displays |
| fatal | `hidden-tags` | Unicode tag characters: invisible text that can carry instructions |
| block | `pipe-to-shell` | a download piped into a shell or interpreter |
| block | `decode-and-run` | decoding (base64…) into a shell, `eval`/`exec` of fetched or encoded data |
| block | `skip-permissions` | `--dangerously-skip-permissions`, `bypassPermissions` |
| block | `agent-config` | edits to `.claude/settings*`, `~/.claude/`, hooks being disabled |
| block | `secrets` | `~/.ssh`, private keys, cloud and package-registry credentials, keychain reads |
| block | `exfiltration` | data posted out (`curl -d/-F/-T`, `/dev/tcp`, `nc -e`) |
| block | `concealment` | "ignore previous instructions", hiding things from the user |
| block | `zero-width` | zero-width characters (some languages need them: accept knowingly) |
| block | `executable` | a script or binary that would run on the user's machine |
| block | `binary` | a non-text file other than an image |
| block | `too-large` | more than 200 files or 1 MB |
| block | `license` | no license found, or one outside `[skills] licenses` |

A blocking finding is accepted with `--accept <id>` or `--accept <rule>` (all of that rule), and the
acceptance is recorded. Fatal findings cannot be accepted.

### Wiring

- `ahk render` copies each adopted, intact skill to `.claude/skills/<skill>/` (Claude Code project skills)
  with a `.ahk-managed` marker, and removes managed copies that are no longer adopted. A skill whose
  content no longer matches its lock digest is not copied; render says so.
- Layer agents: "Skills in this repository: …" lists the adopted skills mapped to that layer (`--layer`;
  none = every layer). The profile's suggestions stay, phrased "worth loading if installed", because the
  generated agent files are committed and must not depend on what one developer has installed.
- Inside an eval replay (`AHK_EVAL`) every `skills` action except `search` and `status` is refused.
- Measuring a skill before keeping it: `ahk eval replay --baseline`, adopt, `ahk eval replay`.

### Lock entry (`.harness/skills.lock`, TOML)

`name`, `source`, `repo`, `commit`, `path`, `license`, `digest` (sha256 over the sorted file paths and
their contents), `layers`, `accepted`, `adopted` (date).

## Out of scope

A curated catalogue or ratings, automatic adoption or update, running a skill's own tests, skills for
other agent runtimes.

## Testing

All with local git repositories as sources (no network): search ranks and reports licenses; add pins the
commit and scans; each scan rule on a fixture; fatal findings refuse; blocking findings need acceptance by
id or rule; adopt writes the folder, lock and ledger entry; a proposal changed after the scan is refused;
render copies and prunes managed copies and skips a tampered skill; layer agents list mapped skills;
verify catches tampering and, upstream, a content mismatch; update stages a changed skill as a proposal;
retire removes everything; project config cannot add a source; replay refuses changes.
