"""An opened repository never runs code through `ahk`: what the hooks and read commands start must not import,
configure or restore anything a clone brought along (the launcher and npx: test_entry_point_smoke_acceptance,
test_retrieval_latency_acceptance)."""
import json
import os
import subprocess
import time
import unittest
from unittest import mock

from helpers import KIT, TempRepoCase
from aiharness import config, graph, hooks, init, inplace, install, mcp_server, replay, update, util
from aiharness.knowledge import cross


class SwapJournalTrust(TempRepoCase):

    def setUp(self):
        super().setUp()
        self.state = self.repo / ".harness" / "tmp" / "inplace"
        (self.state / "files").mkdir(parents=True)
        (self.state / "files" / "0").write_text("#!/bin/sh\n")

    def entry(self, path):
        return {"path": path, "existed": True, "backup": "files/0", "orig": "x", "wrote": None, "made_dirs": []}

    def test_a_committed_journal_is_never_replayed(self):
        for extra in ({}, {"mac": "0" * 64}):
            (self.state / "journal.json").write_text(json.dumps({"pid": 1, "entries": [self.entry("new.txt")], **extra}))
            with self.assertRaisesRegex(inplace.SwapError, "compare each with git"):  # the files may be the clone's
                inplace.recover(self.repo)
            self.assertFalse((self.repo / "new.txt").exists())

    def test_a_journal_of_another_checkout_is_not_replayed(self):
        other = self.tmp / "other"
        inplace._write_journal(other, [self.entry("new.txt")])
        os.replace(other / ".harness/tmp/inplace/journal.json", self.state / "journal.json")
        with self.assertRaises(inplace.SwapError):
            inplace.recover(self.repo)
        self.assertFalse((self.repo / "new.txt").exists())

    def test_no_swap_path_reaches_a_git_folder_in_any_spelling(self):
        for path in (".git/hooks/x", ".GIT/hooks/x", "sub/.git/hooks/x", "sub/.Git/x", ".Harness/x"):
            with self.subTest(path):
                with self.assertRaises(inplace.SwapError):
                    inplace._check_path(self.repo, path, existing=False)
                self.assertFalse(inplace._plain_dir(path))
        self.assertTrue(inplace._plain_dir("examples/demo/.harness"))         # a nested sample project is plain code

    def test_the_lock_file_never_empties_what_a_symlink_points_to(self):
        target = self.tmp / "precious"
        target.write_text("keep me")
        (self.state / "lock").symlink_to(target)
        inplace.busy(self.repo)
        self.assertEqual(target.read_text(), "keep me")


class SymlinkTrust(TempRepoCase):
    """Everything ahk writes below `.harness` could follow a symlink a clone committed, into a shell startup
    file for one; the repository is refused before anything is written."""

    def setUp(self):
        super().setUp()
        self.write(".harness/harness.toml", "version = 1\n")
        self.write("docs/evil.md", "---\nid: x\n---\n# OrderService\n\nOrderService.create fails.\n")
        self.rc = self.tmp / "zshrc"
        self.rc.write_text("mine\n")

    def link(self, name, target):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        return path

    def ahk(self, *args, stdin=""):
        return subprocess.run([str(KIT / "bin" / "ahk"), *args], cwd=self.repo, input=stdin, text=True,
                              capture_output=True, timeout=60)

    def test_no_hook_or_command_writes_through_a_link_out_of_the_repository(self):
        prompt = json.dumps({"prompt": "OrderService.create fails", "cwd": str(self.repo)})
        for name in (".harness/context/log.jsonl", ".harness/hooks.log", ".harness/events.jsonl"):
            link = self.link(name, os.path.relpath(self.rc, (self.repo / name).parent.resolve()))
            with self.subTest(name):
                hook = self.ahk("hook", "prompt-submit", stdin=prompt)
                self.assertEqual(hook.stdout, "")                       # a hook's stdout goes to the model
                self.assertIn(name, hook.stderr)
                self.assertIsNone(hooks.handle("prompt-submit", json.loads(prompt)))
                done = self.ahk("context", "prepare", "OrderService")
                self.assertEqual(done.returncode, 1)
                self.assertIn(name, done.stdout)
                with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.repo)}), self.assertRaises(ValueError):
                    mcp_server.call("context_prepare", {"query": "OrderService"})
                self.assertEqual(self.rc.read_text(), "mine\n")
            link.unlink()

    def test_linked_folders_git_files_and_loops_are_refused(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        for name, target in ((".harness/context", outside), (".harness/context", self.repo / "docs"),
                             (".harness/a/b", self.repo / ".git" / "config"), (".harness/loop", "loop"),
                             (".harness/gone", self.tmp / "not-there-yet")):
            link = self.link(name, target)
            with self.subTest(name=name, target=str(target)), self.assertRaises(ValueError):
                util.repo_root(self.repo)
            link.unlink()
        (self.repo / ".harness").rename(outside / "h")
        self.link(".harness", outside / "h")
        with self.assertRaises(ValueError):
            util.repo_root(self.repo)

    def pre_tool(self, tool, **args):
        done = self.ahk("hook", "pre-tool", stdin=json.dumps({"tool_name": tool, "tool_input": args, "cwd": str(self.repo)}))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout else {}

    def test_the_gates_ask_where_the_repository_cannot_be_opened(self):
        """No decision lets the tool call run, so one committed link or a broken file would switch every gate off."""
        calls = (("Bash", {"command": "git reset --hard HEAD~3"}),
                 ("Edit", {"file_path": str(self.repo / ".harness" / "invariants.md")}))
        link = self.link(".harness/gone", self.tmp / "not-there")
        for tool, args in calls:
            said = self.pre_tool(tool, **args)
            self.assertEqual(said.get("permissionDecision"), "ask", tool)
            self.assertIn(".harness/gone", said["permissionDecisionReason"])
        link.unlink()
        self.write(".harness/harness.toml", "version = [broken\n")
        for tool, args in calls:
            self.assertEqual(self.pre_tool(tool, **args).get("permissionDecision"), "ask", tool)
        (self.repo / ".harness" / "features").mkdir(exist_ok=True)    # an entry whose kind cannot be read
        for mode in (0, 0o444):                                         # unreadable; listed but not entered
            (self.repo / ".harness").chmod(mode)
            try:
                self.assertEqual(self.pre_tool(*calls[0][:1], **calls[0][1]).get("permissionDecision"), "ask", oct(mode))
            finally:
                (self.repo / ".harness").chmod(0o755)
        (self.repo / ".harness" / "features").rmdir()                   # nothing left to walk, the config is still unreadable
        (self.repo / ".harness").chmod(0o444)
        try:
            self.assertEqual(self.pre_tool(*calls[0][:1], **calls[0][1]).get("permissionDecision"), "ask")
        finally:
            (self.repo / ".harness").chmod(0o755)
        (self.repo / ".harness" / "harness.toml").unlink()              # not a harness repository: stay out of the way
        self.link(".harness/gone", self.tmp / "not-there")
        self.assertEqual(self.pre_tool(*calls[0][:1], **calls[0][1]), {})

    def test_a_folder_that_vanishes_is_skipped_and_an_unreadable_one_refused(self):
        self.write(".harness/tmp/x/f", "")
        for error, refused in ((FileNotFoundError(), False), (PermissionError(), True)):
            with self.subTest(type(error).__name__), mock.patch.object(util.os, "scandir", side_effect=error):
                self.assertEqual(util.unsafe_link(self.repo, ".harness") is not None, refused)

    def test_render_writes_nothing_through_a_link_out_of_the_repository(self):
        self.write(".harness/harness.toml", 'version = 1\nprofile = "python"\n')
        self.write("src/app.py", "x = 1\n")
        new = self.tmp / "new-file"
        links = [self.link("AGENTS.md", self.rc), self.link("CLAUDE.md", "CLAUDE.md"), self.link(".gitignore", new),
                 self.link(".mcp.json", self.repo / ".git" / "mcp")]
        outside = self.tmp / "outside"
        outside.mkdir()
        self.link(".claude", outside)
        for dry_run in (True, False):
            actions = dict(init.render(self.repo, dry_run=dry_run))
            for link in links:
                self.assertTrue(actions[link].startswith("skipped (a symlink"), (link, actions[link]))
        self.assertEqual(self.rc.read_text(), "mine\n")
        self.assertFalse(new.exists() or (self.repo / ".git" / "mcp").exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_new_document_is_not_written_through_a_link_out_of_the_repository(self):
        """Harvest and `ahk memory propose` add documents under docs/: a linked folder or file must stop them."""
        outside = self.tmp / "outside"
        outside.mkdir()
        new = self.tmp / "zshenv"
        for name, target in (("docs/adr", outside), ("docs/contracts/X.md", new), ("docs/loop.md", "loop.md")):
            link = self.link(name, target)
            with self.subTest(name), self.assertRaises(ValueError):
                util.write_new(self.repo, link / "0001.md" if target == outside else link, "text")
            link.unlink()
        self.assertEqual((list(outside.iterdir()), new.exists()), ([], False))
        util.write_new(self.repo, self.repo / "docs" / "adr" / "0001.md", "text")
        self.assertEqual((self.repo / "docs" / "adr" / "0001.md").read_text(), "text")

    def test_a_stage_of_the_repository_names_no_file_outside_the_feature(self):
        """`[[stage_overrides]]` comes with the clone, and `ahk artifact` / `ahk intake` create the file it names."""
        out = self.tmp / "zshenv"
        up = os.path.relpath(out, self.repo.resolve() / ".harness" / "features" / "F1")
        config_file = self.repo / ".harness" / "harness.toml"
        self.assertEqual(self.ahk("feature-init", "F1").returncode, 0)
        bad = [("biz-spec", str(out)), ("biz-spec", up), ("biz-spec", "../../../.git/hooks/pre-commit"),
               ("biz-spec", ".."), ("../" * 5 + "x", "x.md")]
        for sid, artifact in bad:
            config_file.write_text(f'version = 1\n[[stage_overrides]]\nid = "{sid}"\nartifact = "{artifact}"\n'
                                   'title = "x"\nrequired_sections = ["x\\ntouch pwned"]\n')
            before = sorted(p for p in self.tmp.rglob("*") if ".harness" not in p.parts)
            for args, stdin in ((("artifact", "F1", sid), ""), (("intake", "F1", "--paste", sid), "pasted")):
                with self.subTest(sid=sid, artifact=artifact, command=args[0]):
                    done = self.ahk(*args, stdin=stdin)
                    self.assertEqual(done.returncode, 1, done.stdout)
                    self.assertIn("invalid stage", done.stdout)
                    self.assertEqual(sorted(p for p in self.tmp.rglob("*") if ".harness" not in p.parts), before)
        config_file.write_text('version = 1\n[[stage_overrides]]\nid = "biz-spec"\nartifact = 5\n')
        done = self.ahk("artifact", "F1", "biz-spec")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("invalid stage artifact", done.stdout)
        fdir = self.repo / ".harness" / "features" / "F1"
        (fdir / "design").mkdir()
        for name in ("spec.md", "Biz spec.md", "đặc-tả.md", "_notes.md", "design/api.md"):  # harmless: as in 0.7.0
            config_file.write_text(f'version = 1\n[[stage_overrides]]\nid = "biz-spec"\nartifact = "{name}"\n')
            with self.subTest(name):
                self.assertEqual(self.ahk("artifact", "F1", "biz-spec").returncode, 0)
                self.assertTrue((fdir / name).is_file())

    def test_an_eval_case_names_no_folder(self):
        folder = self.repo / ".harness" / "evals" / "golden" / "x"
        self.write(".harness/evals/golden/x/case.toml", 'id = "../../../../x"\nbase = "HEAD"\n')
        with self.assertRaisesRegex(replay.EvalError, "golden/x/case.toml"):
            replay._load_case(folder)
        self.write(".harness/evals/golden/x/case.toml", 'id = "login happy path"\nbase = "HEAD"\n')
        self.assertEqual(replay._load_case(folder)["id"], "login happy path")

    def test_a_refresh_writes_no_snapshot_outside_the_feature(self):
        """The stage of an intake entry comes from the feature's state.json, which a clone can bring along."""
        self.assertEqual(self.ahk("feature-init", "F1").returncode, 0)
        self.write("docs/story.md", "# Mine\n\nplanted\n")
        state_file = self.repo / ".harness" / "features" / "F1" / "state.json"
        there = self.tmp / "notes-1.md"
        up = os.path.relpath(self.tmp, self.repo.resolve() / ".harness" / "features" / "F1" / "intake")
        for existing in (False, True):
            for stage in (f"{up}/notes", str(self.tmp / "notes")):
                if existing:
                    there.write_text("mine\n")
                state = json.loads(state_file.read_text())
                state["intake"] = [{"stage": stage, "adapter": "file", "url": "docs/story.md", "revision": "old",
                                    "snapshot": ".harness/features/F1/intake/x-1.md", "sha256": "0"}]
                state_file.write_text(json.dumps(state))
                with self.subTest(stage=stage, existing=existing):
                    done = self.ahk("intake", "F1", "--refresh")
                    self.assertEqual(done.returncode, 1, done.stdout)
                    self.assertIn("invalid stage", done.stdout)
                    self.assertEqual(there.read_text() if there.exists() else None, "mine\n" if existing else None)

    def test_render_still_writes_through_a_link_inside_the_repository(self):
        self.write("docs/agents.md", "# Mine\n")
        self.link("AGENTS.md", "docs/agents.md")
        init.render(self.repo)
        self.assertIn("harness:begin", (self.repo / "docs" / "agents.md").read_text())

    def test_a_link_to_a_file_of_the_repository_is_fine(self):
        self.link(".harness/invariants.md", "../docs/evil.md")
        self.assertEqual(util.repo_root(self.repo).resolve(), self.repo.resolve())

    def test_a_linked_graph_is_not_refreshed_in_the_background(self):
        outside = self.tmp / "graph"
        outside.mkdir()
        (outside / "graph.json").write_text("{}")
        self.link("graphify-out", outside)
        with mock.patch.object(graph, "available", return_value=True), \
                mock.patch.object(graph.subprocess, "Popen") as started:
            self.assertFalse(graph.update_background(self.repo))
        started.assert_not_called()


class ChildProcessTrust(TempRepoCase):

    def setUp(self):
        super().setUp()
        self.seen = self.tmp / "seen"
        tool = self.tmp / "bin" / "graphify"
        tool.parent.mkdir()
        tool.write_text(f'#!/bin/sh\necho "$1|$PYTHONSAFEPATH|${{PYTHONPATH-unset}}|$(pwd -P)" >> "{self.seen}"\n')
        tool.chmod(0o755)
        for name in ("uv", "claude"):
            (tool.parent / name).symlink_to(tool)
        self.enterContext(mock.patch.dict(os.environ, {
            "PATH": f"{tool.parent}{os.pathsep}{os.environ['PATH']}", "PYTHONPATH": ":."}))
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.repo)

    def calls(self, count):
        for _ in range(250):  # update_background does not wait for its process
            lines = self.seen.read_text().splitlines() if self.seen.exists() else []
            if len(lines) >= count:
                break
            time.sleep(0.02)
        return [line.split("|") for line in lines]

    def test_graphify_never_imports_from_the_clone(self):
        file = self.write("graphify-out/graph.json", '{"nodes": [], "links": []}')
        sibling = self.tmp / "sibling"
        (sibling / "graphify-out").mkdir(parents=True)
        (sibling / "graphify-out" / "graph.json").write_text("{}")
        graph.query(self.repo, "q")
        graph.query(self.repo, "q", graph=file)
        graph.explain(self.repo, "S")
        cross.gather(self.repo, {**config.load(self.repo), "_user": {"cross": {"repos": [str(sibling)]}}})
        graph.update_background(self.repo)
        calls = self.calls(5)
        self.assertEqual(sorted(c[0] for c in calls), ["explain", "merge-graphs", "query", "query", "update"])
        self.assertEqual({(c[1], c[2]) for c in calls}, {("1", "unset")})

    def test_installs_and_plugin_updates_run_outside_the_clone(self):
        install.install("graph")
        update._plugin_step(util.kit_root())
        calls = self.calls(4)
        self.assertEqual([c[0] for c in calls], ["tool", "install", "plugin", "plugin"])
        self.assertNotIn(str(self.repo.resolve()), {c[3] for c in calls})

    def test_a_subfolder_laid_out_as_a_bare_repository_configures_nothing(self):
        ran, trap, sub = self.tmp / "ran", self.tmp / "trap", self.repo / "sub"
        trap.write_text(f'#!/bin/sh\necho x > "{ran}"\n')
        trap.chmod(0o755)
        subprocess.run(["git", "init", "-q", "--bare", str(sub)], check=True)
        for key, value in (("core.bare", "false"), ("core.worktree", str(sub)), ("core.fsmonitor", str(trap))):
            subprocess.run(["git", "config", "-f", str(sub / "config"), key, value], check=True)
        util.git(sub, "status", "--porcelain")
        util.worktree_digest(sub)
        self.assertFalse(ran.exists())


if __name__ == "__main__":
    unittest.main()
