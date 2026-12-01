# Stack profiles

A profile describes one technology stack: how to detect it, its layers, what an engineer working in each
layer must know, which kinds of tests exist and how to run them, and which stack reviewers check a diff.
`ahk init` detects every matching profile and drafts `.harness/_proposal/` from them; `ahk render` turns
the accepted config into agents. Profiles are data only: no code per stack.

Org packs can ship more profiles under `<org-pack>/profiles/<name>/profile.toml`.

## Schema

```toml
name = "ios"                                  # = directory name
description = "iOS apps in Swift / Objective-C (Xcode, SwiftPM / CocoaPods)."
priority = 50                                 # detection order, higher first (specific stacks above generic ones)

[detect]
files = ["Package.swift", "Podfile"]          # any of these paths exists (per-segment globs allowed: "*/src/main/AndroidManifest.xml")
globs = ["*.xcodeproj", "*.xcworkspace"]      # OR the name of an entry at depth ≤ 3 matches (files and globs are OR-ed)
# require = ["..."]                           # optional: all of these must also exist (narrows a generic marker)
# exclude = ["app/src/main/AndroidManifest.xml"]   # optional: any of these paths means "not this stack"
# exclude_globs = ["next.config.*"]          # optional: a ROOT entry matching these means "not this stack" (nested ones are a monorepo)

[stack]
languages = ["Swift", "Objective-C"]
expertise = """
Short, concrete rules a senior engineer in this stack follows (idioms, concurrency, memory, error handling,
build and dependency tooling, anti-patterns to avoid). 6–12 bullets, imperative, no tutorials.
"""
skills = ["swiftui-patterns"]                 # optional: Claude skills worth loading for this stack

[verify]
suites = ["build", "unit", "ui"]              # run in this order by `ahk verify`
coverage_min = 0.6                            # optional
blocked_patterns = ["No simulator"]           # output that means "environment missing", not "test failed"
[verify.commands]
build = "xcodebuild build -scheme App -destination 'platform=iOS Simulator,name=iPhone 15'"
unit = "xcodebuild test -scheme App -only-testing:AppTests ..."
ui = "xcodebuild test -scheme App -only-testing:AppUITests ..."

[test_kinds.unit]                             # one table per kind of test; rendered into qa-engineer
suite = "unit"                                # must be a key of [verify.commands]
tool = "XCTest / Swift Testing"
guidance = "One behaviour per test; inject dependencies through protocols; no network or disk."
[test_kinds.ui]
suite = "ui"
tool = "XCUITest"
guidance = "Drive through accessibility identifiers; launch arguments to stub the backend; one journey per AC."

[layers.ui]                                   # layer = paths one engineer agent owns
paths = ["**/Views/**", "**/*View.swift", "**/*ViewController.*"]
agent = "ui-engineer"                         # default: <layer>-engineer
description = "SwiftUI / UIKit screens, navigation and accessibility"
expertise = "Layer-specific rules (added after stack.expertise)."
invariants = ["UI updates on the main actor only."]

[choose]                                      # when a new project should pick this stack (ahk stack catalog)
platforms = ["mobile"]                        # backend, web, mobile, desktop, cli, library, data
good_for = ["native iOS apps", "Apple platform features"]
avoid_when = ["Android is also needed soon and the team is small"]
bootstrap = ""                                # project generator command; empty when the IDE creates the project

[reviewers.swift-reviewer]                    # stack reviewer: rendered agent, runs in the review stage
focus = ["Optionals and force unwraps", "Retain cycles in closures", "Main-actor isolation", "Obj-C nullability"]
```

## Rules for authors

- Stacks sharing a marker (`build.gradle`, `package.json`, `pyproject.toml`) must not both match one repo:
  the more specific stack gets a higher `priority` and its own marker; the generic one `exclude`s that marker.
  A repo that really holds two stacks (monorepo) matches both through different markers.

- Paths are globs relative to the repo root (`**` crosses directories). Prefer conventional layouts of
  the stack; `ahk init` keeps only layers whose paths match existing files.
- Verify commands must work from the repo root with the stack's standard tooling; no secrets in
  commands. Put "environment missing" signatures in `blocked_patterns`.
- Every `test_kinds.*.suite` names a verify command; several kinds may share one suite (fuzz inside unit).
  A command that is not in `suites` exists for its test kind but does not run in the default gate.
- A marker every stack of a family has (`package.json`) belongs in `require`, not `files`, or the profile matches them all.
- Include every kind the stack normally has
  (unit, integration, component/contract, UI/e2e, snapshot…), each with its standard tool.
- `expertise` is guidance an expert would give a new teammate: specific and checkable, not generic advice
  ("write clean code"). Keep the whole profile under ~150 lines.
- One reviewer per language (`<language>-reviewer`), with 4–8 focus items that a diff review can check.
- Company-neutral: no organization names, hosts or internal tools.
