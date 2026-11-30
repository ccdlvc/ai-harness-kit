"""Golden replay: drive the synthetic sample service through every stage with the real CLI."""
import io
import os
import shutil
import time
import unittest
from contextlib import redirect_stdout

from helpers import KIT, TempRepoCase
from aiharness import cli, events, feature

SAMPLE = KIT / "examples" / "sample-service"
GOLDEN = SAMPLE / "golden" / "PROJ-1"
DESIGN = ["impact", "hld", "technical-solution", "contract"]


class GoldenReplayTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.repo)
        shutil.copytree(SAMPLE, self.repo, ignore=shutil.ignore_patterns("golden"))
        super_git = __import__("subprocess")
        super_git.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        super_git.run(["git", "-C", str(self.repo), "config", "user.email", "t@example.com"], check=True)
        super_git.run(["git", "-C", str(self.repo), "config", "user.name", "Test"], check=True)
        self.commit_all("sample")
        self._cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def h(self, *args) -> int:
        with redirect_stdout(io.StringIO()) as buf:
            code = cli.main(list(args))
        self.last = buf.getvalue()
        return code

    def test_full_feature(self):
        self.assertEqual(self.h("init", "--profile", "python", "--yes"), 0, self.last)
        with (self.repo / ".harness" / "harness.toml").open("a") as cfg:
            cfg.write('\n[verify]\nsuites = ["unit"]\n[verify.commands]\n'
                      'unit = "PYTHONPATH=src python3 -m unittest discover -s tests"\n')
        self.assertEqual(self.h("feature-init", "PROJ-1", "--title", "Receipt total",
                                "--from", "biz-spec=specs/biz-spec.md", "--from", "epic=specs/epic.md",
                                "--from", "story=specs/story.md"), 0, self.last)
        fdir = feature.feature_dir(self.repo, "PROJ-1")
        for sid in ("biz-spec", "epic", "story"):  # normalized intake = the spec files themselves
            shutil.copyfile(self.repo / "specs" / f"{sid}.md", fdir / f"{sid}.md")
            self.assertEqual(self.h("record", "--stage", sid, "--confirm"), 0, self.last)
        self.assertEqual(self.h("check", "--before", "implementation"), 1)  # design not done yet
        for sid in DESIGN:
            shutil.copyfile(GOLDEN / f"{sid}.md", fdir / f"{sid}.md")
            self.assertEqual(self.h("record", "--stage", sid, "--confirm"), 0, self.last)
        self.assertEqual(self.h("check", "--before", "implementation"), 0, self.last)

        (fdir / "evidence").mkdir()
        shutil.copyfile(GOLDEN / "evidence" / "red.log", fdir / "evidence" / "red.log")
        time.sleep(0.01)
        shutil.copyfile(GOLDEN / "evidence" / "green.log", fdir / "evidence" / "green.log")
        shutil.copyfile(GOLDEN / "implementation.md", fdir / "implementation.md")
        self.assertEqual(self.h("record", "--stage", "implementation"), 0, self.last)

        shutil.copytree(GOLDEN / "review", fdir / "review")
        shutil.copyfile(GOLDEN / "review.md", fdir / "review.md")
        self.assertEqual(self.h("record", "--stage", "review"), 0, self.last)

        self.assertEqual(self.h("verify"), 0, self.last)
        shutil.copyfile(GOLDEN / "verification.md", fdir / "verification.md")
        self.assertEqual(self.h("record", "--stage", "verification"), 0, self.last)

        shutil.copyfile(GOLDEN / "release.md", fdir / "release.md")
        self.assertEqual(self.h("record", "--stage", "release"), 1)  # harvest not done
        self.assertEqual(self.h("knowledge", "harvest"), 0, self.last)
        self.assertTrue(list((self.repo / "docs" / "adr").glob("0001-proj-1-*.md")))
        delta = fdir / "knowledge-delta.md"
        delta.write_text(delta.read_text().replace("- [ ]", "- [x]"))
        self.assertEqual(self.h("record", "--stage", "release"), 0, self.last)

        self.assertEqual(feature.load(self.repo, "PROJ-1")["stage"], "done")
        self.assertIn("feature_done", [e["type"] for e in events.read(self.repo)])
        # editing an upstream artifact afterwards makes everything downstream stale
        (fdir / "contract.md").write_text((fdir / "contract.md").read_text() + "\nchanged\n")
        self.h("status")
        self.assertIn("! implementation", self.last)


if __name__ == "__main__":
    unittest.main()
