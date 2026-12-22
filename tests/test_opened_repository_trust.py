"""An opened repository never runs code through `ahk`: what the hooks and read commands start must not import,
configure or restore anything a clone brought along (the launcher and npx: test_entry_point_smoke_acceptance,
test_retrieval_latency_acceptance)."""
import json
import os
import subprocess
import time
import unittest
from unittest import mock

from helpers import TempRepoCase
from aiharness import config, graph, inplace, install, update, util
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
            with self.assertRaises(inplace.SwapError):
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
