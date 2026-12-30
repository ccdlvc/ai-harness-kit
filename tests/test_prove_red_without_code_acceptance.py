"""Acceptance tests for prove-red-without-code: a change to an agent definition, a template or another file that is
no source code gets a red run of its own."""
import contextlib
import io
import os
import shutil
import sys
import unittest
from unittest import mock

import test_proof_tests
from aiharness import changes, checks, cli, evidence, feature, testaudit

AGENT = "Review the diff.\n"


def needs(path: str, text: str) -> str:
    """The source of a test that passes when the file `path` holds `text`."""
    return ("import unittest\nfrom pathlib import Path\n\nclass Text(unittest.TestCase):\n    def test_text(self):\n"
            f"        self.assertIn({text!r}, Path({path!r}).read_text())\n")


class ProveRedWithoutCodeAcceptance(test_proof_tests.TestsCase):

    def setUp(self):
        super().setUp()
        self.write("agents/reviewer.md", AGENT)
        self.write("core/engineer.md.tmpl", "{{name}}\n")
        self.write("CHANGELOG.md", "# Changelog\n")
        self.commit_all("agent files")
        feature.init_feature(self.repo, "F2", title="Agent files", size="small")
        self.fdir = feature.feature_dir(self.repo, "F2")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        # a test file rewritten within the same second, with the same length, would run from its old bytecode
        self.enterContext(mock.patch.dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))

    def prove(self):
        """The CLI's exit code and output, and the signed record it wrote."""
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = cli.main(["tests", "prove", "F2"])
        self.assertEqual(checks.run("red_green_proven", self.ctx())[0], code == 0)     # the stage gate agrees
        return code, out.getvalue(), evidence.latest(self.repo, "F2", "redgreen")[0]

    def test_ac_1_a_changed_agent_file_or_template_turns_its_test_red(self):  # AC-1
        for path in ("agents/reviewer.md", "core/engineer.md.tmpl"):
            with self.subTest(path):
                before = (self.repo / path).read_text()
                changed = before + "quote three lines\n"
                self.write(path, changed)
                self.write("tests/test_text.py", needs(path, "quote three lines"))
                code, out, record = self.prove()
                self.assertEqual(code, 0, out)
                self.assertIn("red without the change: fail", out)
                self.assertIn("red without the change, green with it (signed)", out)
                self.assertEqual((record["reverted"], record["red_cause"]), ([path], "assertion"))
                self.assertEqual((self.repo / path).read_text(), changed)       # restored after the red run
                self.write(path, before)

    def test_ac_2_a_test_that_passes_without_the_change_is_accepted_and_named(self):  # AC-2
        self.write("CHANGELOG.md", "# Changelog\n\n- A line.\n")
        self.write("tests/test_more.py", needs("CHANGELOG.md", "# Changelog"))
        code, out, _ = self.prove()
        self.assertEqual(code, 0, out)
        self.assertIn("red without the change: pass", out)
        self.assertIn("\naccepted: no file of a known source language changed", out)       # not "proven"
        self.assertIn("the tests pass without the change: they do not specify CHANGELOG.md", out)

    def test_ac_3_a_red_run_that_was_blocked_refuses_the_proof(self):  # AC-3
        unit = f"grep -q quote agents/reviewer.md || exit 127; {sys.executable} -m unittest discover -s tests -t . -q"
        self.write(".harness/harness.toml",
                   f'version = 1\n[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "{unit}"\n')
        self.write("agents/reviewer.md", AGENT + "quote three lines\n")
        self.write("tests/test_more.py", needs("CHANGELOG.md", "# Changelog"))
        code, out, _ = self.prove()
        self.assertEqual(code, 1, out)
        self.assertIn("green: pass · red without the change: blocked", out)
        self.assertIn("could not run without the change", out)
        self.assertIn("[tests] build_globs", out)                                      # the way out

    def test_a_record_of_an_earlier_version_reads_as_before(self):
        evidence.write(self.repo, "F2", "redgreen", {
            "base": changes.base(self.repo, "F2"), "tests": ["tests/test_more.py"], "code": [],
            "reverted": ["CHANGELOG.md"], "green": "pass", "red": None})
        ok, why = checks.run("red_green_proven", self.ctx())
        self.assertTrue(ok, why)
        self.assertIn("nothing to turn red", why)

    def moved(self, fid, base, change):
        """The proof of a feature that starts from `base()` and does `change()`, with a test that needs the change."""
        base()
        self.commit_all("before the move")
        feature.init_feature(self.repo, fid, title="A move", size="small")
        change()
        self.write("CHANGELOG.md", f"# Changelog\n\n- Moved in {fid}.\n")
        self.write("tests/test_move.py", needs("CHANGELOG.md", f"- Moved in {fid}."))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = cli.main(["tests", "prove", fid])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("red without the change: fail", out.getvalue())
        self.assertEqual(list(self.repo.rglob("*.ahk-orig-*")), [])
        return evidence.latest(self.repo, fid, "redgreen")[0]

    def test_a_link_or_file_that_became_a_folder_is_left_out(self):
        for name, make in (("link", lambda p: p.symlink_to("agents")), ("file", lambda p: p.write_text("text\n"))):
            with self.subTest(name):
                path = self.repo / f"docs-{name}"

                def change():
                    path.unlink()
                    self.write(f"docs-{name}/a.md", "A page.\n")
                record = self.moved(f"F-{name}", lambda: make(path), change)
                self.assertEqual(record["skipped"], [f"docs-{name}"])
                self.assertIn(f"docs-{name}/a.md", record["reverted"])
                self.assertEqual((path / "a.md").read_text(), "A page.\n")

    def test_a_folder_that_became_a_link_or_a_file_is_left_out(self):
        for name, make in (("link", lambda p: p.symlink_to("agents")), ("file", lambda p: p.write_text("text\n"))):
            with self.subTest(name):
                path = self.repo / f"docs-{name}"

                def change():
                    shutil.rmtree(path)
                    make(path)
                record = self.moved(f"F-{name}", lambda: self.write(f"docs-{name}/reviewer.md", "A page.\n"), change)
                self.assertIn(f"docs-{name}/reviewer.md", record["skipped"])
                self.assertEqual((self.repo / "agents/reviewer.md").read_text(), AGENT)

    def test_source_files_that_cannot_be_swapped_are_never_waved_through(self):
        hollow, needed = needs("CHANGELOG.md", "# Changelog"), needs("pkg/rate.py", "RATE = 2")
        cases = {"hollow": (hollow, 1), "none": (None, 1), "needed": (needed, 0)}
        for name, (test, expected) in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.repo / "tests")
                self.write("tests/__init__.py", "")
                self.write("tests/test_old.py", hollow)
                if (self.repo / "pkg").is_symlink():
                    (self.repo / "pkg").unlink()
                self.write("pkg/rate.py", "RATE = 1\n")
                self.write("other/rate.py", "RATE = 2\n")
                self.commit_all(f"before {name}")
                feature.init_feature(self.repo, f"F-{name}", title="A link", size="small")
                shutil.rmtree(self.repo / "pkg")
                (self.repo / "pkg").symlink_to("other")
                if test:
                    self.write("tests/test_rate.py", test)
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    code = cli.main(["tests", "prove", f"F-{name}"])
                self.assertEqual(code, expected, out.getvalue())
                record = evidence.latest(self.repo, f"F-{name}", "redgreen")[0]
                self.assertIn("pkg/rate.py", record["code"])

    def test_ac_4_a_link_in_place_of_source_needs_a_person(self):  # AC-4
        self.write("v1/rate.py", "RATE = 1\n")
        self.write("v2/rate.py", "RATE = 2\n")
        (self.repo / "rates").symlink_to("v1")
        self.commit_all("two versions")
        for name, path, target in (("file", "calc.py", "v2/rate.py"), ("dangling", "calc.py", "gone.py"),
                                   ("folder", "rates", "v2")):
            with self.subTest(name):
                feature.init_feature(self.repo, f"F-{name}", title="A link", size="small")
                (self.repo / path).unlink()
                (self.repo / path).symlink_to(target)
                self.write("tests/test_more.py", needs("CHANGELOG.md", "# Changelog") + f"# {name}\n")
                self.assertEqual(self.ahk_tests("prove", f"F-{name}")[0], 1)
                [found] = testaudit.open_findings(self.repo, f"F-{name}")
                self.assertEqual((found["rule"], found["file"], found["text"]), ("linked-source", path, f"→ {target}"))
                testaudit.accept(self.repo, f"F-{name}", [found["id"]], "the same code, shared")
                code, out = self.ahk_tests("prove", f"F-{name}")
                self.assertEqual(code, 0, out)
                self.assertIn("accepted: ", out)
                (self.repo / path).unlink()                                            # another target, another decision
                (self.repo / path).symlink_to(f"agents/../{target}")
                self.assertEqual(len(testaudit.open_findings(self.repo, f"F-{name}")), 1)
                self.commit_all(f"after {name}")

    def test_ac_4_links_that_hold_or_held_source_are_found_whatever_their_name(self):  # AC-4
        self.write("v1/rate.py", "RATE = 1\n")
        for link, target in (("held", "v1"), ("plain", "agents")):
            (self.repo / link).symlink_to(target)
        self.commit_all("links")
        for name, path, target in (("tool", "tool", "v1/rate.py"), ("held", "held", "agents"), ("emptied", "held", "gone"),
                                   ("plain", "plain", "core")):
            with self.subTest(name):
                feature.init_feature(self.repo, f"F-{name}", title="A link", size="small")
                before = os.readlink(self.repo / path) if (self.repo / path).is_symlink() else None
                (self.repo / path).unlink(missing_ok=True)
                (self.repo / path).symlink_to(target)
                rules = [f["file"] for f in testaudit.open_findings(self.repo, f"F-{name}") if f["rule"] == "linked-source"]
                self.assertEqual(rules, [] if name == "plain" else [path])
                (self.repo / path).unlink()
                if before:
                    (self.repo / path).symlink_to(before)

    def test_ac_4_a_moved_link_without_a_test_has_a_way_out(self):  # AC-4
        self.write("v1/rate.py", "RATE = 1\n")
        self.write("v2/rate.py", "RATE = 2\n")
        (self.repo / "rates").symlink_to("v1")
        self.commit_all("two versions")
        feature.init_feature(self.repo, "F3", title="A link", size="small")
        (self.repo / "rates").unlink()
        (self.repo / "rates").symlink_to("v2")
        code, out = self.ahk_tests("prove", "F3")
        self.assertEqual(code, 1)
        self.assertIn(testaudit.NO_TESTS, out)
        testaudit.accept(self.repo, "F3", [testaudit.NO_TESTS], "covered elsewhere")
        self.assertEqual(self.ahk_tests("prove", "F3")[0], 0)
        self.assertEqual([f["rule"] for f in testaudit.open_findings(self.repo, "F3")], ["linked-source"])

    def test_ac_4_a_red_run_beside_a_link_says_what_it_did_not_cover(self):  # AC-4
        self.write("v1/rate.py", "RATE = 1\n")
        self.commit_all("one version")
        feature.init_feature(self.repo, "F3", title="A link", size="small")
        (self.repo / "calc.py").unlink()
        (self.repo / "calc.py").symlink_to("v1/rate.py")
        self.write("v1/more.py", "MORE = 1\n")
        self.write("tests/test_more.py", needs("v1/more.py", "MORE = 1"))
        code, out = self.ahk_tests("prove", "F3")
        self.assertEqual(code, 0, out)
        self.assertIn("proven: red without the change, green with it (signed)", out)
        self.assertIn("the red run did not cover the link calc.py", out)
        self.assertEqual([f["rule"] for f in testaudit.open_findings(self.repo, "F3")], ["linked-source"])

    def test_a_link_to_documents_needs_nobody(self):
        (self.repo / "docs").symlink_to("agents")
        self.write("tests/test_more.py", needs("CHANGELOG.md", "# Changelog"))
        self.assertEqual(testaudit.open_findings(self.repo, "F2"), [])
        self.assertEqual(self.prove()[0], 0)

    def ahk_tests(self, action, fid):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            return cli.main(["tests", action, fid]), out.getvalue()


if __name__ == "__main__":
    unittest.main()
