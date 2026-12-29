"""Acceptance test for reviewer-quote-conditions, AC-3: a recall command the plugin names is one the CLI accepts."""
import contextlib
import io
import os
import re
import shlex
import unittest
from pathlib import Path

from helpers import TempRepoCase
from aiharness import cli

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"


class RecallCommandAcceptance(TempRepoCase):

    def test_ac_3_every_recall_command_in_the_plugin_runs_as_written(self):  # AC-3
        # example: `ahk memory recall --query "<area>"` in `plugin/agents/code-reviewer.md` → exits 0
        texts = {path.relative_to(PLUGIN).as_posix(): path.read_text() for path in PLUGIN.rglob("*.md")}
        commands = [(path, command) for path, text in texts.items()
                    for command in re.findall(r"`ahk (memory recall[^`]*)`", text)]
        self.assertIn("agents/code-reviewer.md", [path for path, _ in commands])
        # a command written outside an inline code span would not be run below: fail instead of skipping it
        self.assertEqual(len(commands), sum(len(re.findall(r"memory\s+recall", text)) for text in texts.values()))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        for path, command in sorted(commands):
            with self.subTest(path=path, command=command), contextlib.redirect_stdout(io.StringIO()):
                try:
                    code = cli.main(shlex.split(command))
                except SystemExit as stop:
                    code = stop.code
                self.assertEqual(code or 0, 0)


if __name__ == "__main__":
    unittest.main()
