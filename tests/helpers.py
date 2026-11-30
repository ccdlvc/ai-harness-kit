"""Shared test helpers: temporary repos and an isolated harness home."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent


class TempRepoCase(unittest.TestCase):
    """Each test gets a fresh git repo and its own AI_HARNESS_HOME."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="aih-test-")
        self.tmp = Path(self._tmp)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self._old_home = os.environ.get("AI_HARNESS_HOME")
        os.environ["AI_HARNESS_HOME"] = str(self.home)
        os.environ["AI_HARNESS_JUDGE"] = "none"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Test"], check=True)

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AI_HARNESS_HOME", None)
        else:
            os.environ["AI_HARNESS_HOME"] = self._old_home
        os.environ.pop("AI_HARNESS_JUDGE", None)
        shutil.rmtree(self._tmp, ignore_errors=True)

    def write(self, rel: str, text: str) -> Path:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def commit_all(self, message: str = "c") -> None:
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", message], check=True)
