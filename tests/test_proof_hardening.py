"""Proof over claims, hardening after review: what an agent could still do to pass a gate without proof."""
import json
import os
import shutil
import subprocess
import sys

from helpers import TempRepoCase
from aiharness import changes, checks, claims, config, evidence, feature, hooks, properties, review
from aiharness.util import worktree_digest

IMPL = "def add(a, b):\n    if a == 0:\n        return b\n    return a + b\n"


class HardeningCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        unit = f"{sys.executable} -m unittest discover -s tests -t . -q"
        self.write(".harness/harness.toml", f'version = 1\n[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "{unit}"\n')
        self.write(".gitignore", ".harness/features/\n.harness/tmp/\n__pycache__/\n")
        self.write("calc.py", "def add(a, b):\n    raise NotImplementedError\n")
        self.write("tests/__init__.py", "")
        self.write("tests/test_old.py", "import unittest\n\nclass Old(unittest.TestCase):\n"
                                         "    def test_one(self):\n        self.assertEqual(1 + 1, 2)\n")
        self.commit_all("base")
        feature.init_feature(self.repo, "F1", size="small")
        self.fdir = feature.feature_dir(self.repo, "F1")

    def ctx(self, text=""):
        return {"repo": self.repo, "feature_dir": self.fdir, "text": text}

    def bash(self, command):
        payload = {"tool_name": "Bash", "tool_input": {"command": command, "description": "x"}}
        decision = hooks.pre_tool(self.repo, config.load(self.repo), payload)
        return decision["hookSpecificOutput"]["permissionDecision"] if decision else "allow"


class HumanOnlyTest(HardeningCase):
    def test_human_decisions_and_harness_state_writes_ask_the_person(self):
        for command in ("ahk tests audit F1 --accept no-tests@feature --reason ok",
                        "ahk tests mutate F1 --accept calc.py:2:9:x --reason same",
                        "ahk review decide F1 code-reviewer accept --reason fine",
                        "ahk record F1 --stage story --confirm",
                        "python3 -c 'from aiharness import testaudit; testaudit.accept(...)'",
                        "sed -i 's/base/HEAD/' .harness/features/F1/state.json",
                        "echo '{}' > .harness/features/F1/evidence/redgreen/1.json",
                        "cp /tmp/x.json .harness/features/F1/evidence/accepted.json"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), "ask")
        for command in ("ahk tests audit F1", "ahk tests check F1", "cat .harness/harness.toml", "ahk verify F1"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), "allow")

    def test_a_forged_user_decision_is_not_trusted_but_a_real_one_is(self):
        self.write("calc.py", IMPL)
        rdir = self.fdir / "review"
        rdir.mkdir()
        (rdir / "code-reviewer.json").write_text(json.dumps({"verdict": "approve", "decided_by": "user", "findings": []}))
        self.assertTrue(any("signed" in p for p in claims.verdict_problems(self.repo, "F1", "code-reviewer")))
        (rdir / "code-reviewer.json").write_text(json.dumps({"verdict": "changes_requested", "findings": []}))
        review.decide(self.repo, "F1", "code-reviewer", "accept", "the finding is out of scope")
        self.assertEqual(claims.verdict_problems(self.repo, "F1", "code-reviewer"), [])


class BaseAndBindingTest(HardeningCase):
    def test_an_edited_base_in_state_does_not_move_the_signed_base(self):
        signed = changes.base(self.repo, "F1")
        self.write("calc.py", IMPL)
        self.commit_all("work")
        state = feature.load(self.repo, "F1")
        state["base"] = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                       text=True).stdout.strip()
        (self.fdir / "state.json").write_text(json.dumps(state))
        self.assertEqual(changes.base(self.repo, "F1"), signed)

    def test_evidence_is_bound_to_its_feature(self):
        feature.init_feature(self.repo, "F2", size="small")
        path = evidence.write(self.repo, "F2", "redgreen", {"red": "fail", "green": "pass"})
        target = evidence.folder(self.repo, "F1", "redgreen")
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy(path, target / path.name)
        self.assertIsNone(evidence.latest(self.repo, "F1", "redgreen")[0])

    def test_checks_fail_closed_with_a_message_when_the_base_is_unknown(self):
        (self.fdir / "evidence" / "base.json").unlink()
        state = feature.load(self.repo, "F1")
        state["base"] = None
        (self.fdir / "state.json").write_text(json.dumps(state))
        ok, why = checks.run("tests_honest", self.ctx())                  # on main itself: no merge-base either
        self.assertFalse(ok)
        self.assertIn("base", why)


class DigestTest(HardeningCase):
    def test_committing_the_same_content_keeps_evidence_fresh(self):
        self.write("calc.py", IMPL)
        before = worktree_digest(self.repo)
        self.commit_all("same content, now committed")
        self.assertEqual(before, worktree_digest(self.repo))

    def test_harness_policy_and_invariants_count_and_test_reports_do_not(self):
        before = worktree_digest(self.repo)
        self.write(".harness/invariants.md", "- money never negative\n")
        after = worktree_digest(self.repo)
        self.assertNotEqual(before, after)
        self.write("coverage.xml", "<coverage/>")
        self.write("junit.xml", "<testsuites/>")
        self.write(".coverage", "x")
        self.assertEqual(after, worktree_digest(self.repo))

    def test_large_untracked_files_and_staged_then_edited_files_count(self):
        big = self.repo / "data.bin"
        big.write_bytes(b"a" * 6_000_000)
        before = worktree_digest(self.repo)
        stat = big.stat()
        big.write_bytes(b"b" * 6_000_000)
        os.utime(big, (stat.st_atime, stat.st_mtime))                      # same size, same mtime
        self.assertNotEqual(before, worktree_digest(self.repo))

    def test_a_repository_without_commits_still_tracks_content(self):
        fresh = self.tmp / "fresh"
        fresh.mkdir()
        subprocess.run(["git", "init", "-q", str(fresh)], check=True)
        (fresh / "a.py").write_text("x = 1\n")
        subprocess.run(["git", "-C", str(fresh), "add", "a.py"], check=True)
        before = worktree_digest(fresh)
        (fresh / "a.py").write_text("x = 2\n")
        self.assertNotEqual(before, worktree_digest(fresh))


class ClaimsTightTest(HardeningCase):
    def verdict(self, data):
        rdir = self.fdir / "review"
        rdir.mkdir(exist_ok=True)
        (rdir / "code-reviewer.json").write_text(json.dumps(data))

    def test_quotes_must_come_from_lines_the_feature_changed(self):
        self.write("calc.py", IMPL)
        self.commit_all("work")
        self.verdict({"verdict": "approve", "findings": [], "evidence": [
            {"file": "calc.py", "line": 1, "quote": "def add(a, b):"}]})                     # unchanged line
        self.assertTrue(any("changed" in p for p in claims.verdict_problems(self.repo, "F1", "code-reviewer")))

    def test_an_approval_is_about_the_code_it_read(self):
        self.write("calc.py", IMPL)
        approve = {"verdict": "approve", "findings": [], "evidence": [
            {"file": "calc.py", "line": 2, "quote": "if a == 0:\n        return b"}]}
        self.verdict(approve)
        self.assertEqual(claims.verdict_problems(self.repo, "F1", "code-reviewer"), [])
        self.write("calc.py", IMPL + "\n\ndef sub(a, b):\n    return a - b\n")
        self.assertTrue(any("changed since" in p for p in claims.verdict_problems(self.repo, "F1", "code-reviewer")))
        self.verdict(approve)                                               # the reviewer looks again
        self.assertEqual(claims.verdict_problems(self.repo, "F1", "code-reviewer"), [])

    def test_new_marks_cover_only_their_path_and_only_new_paths(self):
        problems = claims.artifact_problems(self.repo, self.fdir, "- `calc.py` (new) and `src/missing.py`\n")
        self.assertTrue(any("calc.py" in p and "exists" in p for p in problems))
        self.assertTrue(any("src/missing.py" in p for p in problems))


class TagsTest(HardeningCase):
    def test_an_ac_tag_above_an_old_test_does_not_count(self):
        (self.fdir / "feature.md").write_text("## Acceptance Criteria\n- AC-1: adds\n")
        old = (self.repo / "tests/test_old.py").read_text().replace("    def test_one", "    # AC-1\n    def test_one")
        self.write("tests/test_old.py", old)
        self.assertFalse(checks.run("tests_added_for_each_ac", self.ctx())[0])

    def test_a_prop_id_must_sit_in_a_property_based_test_function(self):
        (self.fdir / "feature.md").write_text("## Contract [contract]\n### Properties\n- PROP-1: add commutes\n")
        self.write("calc.py", IMPL)
        self.write("tests/test_add.py", "from hypothesis import given, strategies as st\nfrom calc import add\n\n"
                                        "# PROP-1 is covered below\n\ndef test_example():\n    assert add(1, 2) == 3\n")
        self.assertFalse(properties.check(self.repo, "F1")[0])
        self.write("tests/test_add.py", "from hypothesis import given, strategies as st\nfrom calc import add\n\n"
                                        "@given(st.integers(), st.integers())\ndef test_commutes(a, b):  # PROP-1\n"
                                        "    assert add(a, b) == add(b, a)\n")
        self.assertTrue(properties.check(self.repo, "F1")[0])

    def test_full_width_colons_define_ids(self):
        (self.fdir / "feature.md").write_text("## Contract [contract]\n### Properties\n- PROP-1：tổng không âm\n")
        self.assertEqual(properties.definitions(self.repo, "F1"), {"PROP-1": "tổng không âm"})


class SwapSafetyTest(HardeningCase):
    def state(self):
        return self.repo / ".harness" / "tmp" / "inplace"

    def test_an_unreadable_journal_stops_new_swaps_and_keeps_the_backups(self):
        from aiharness import inplace
        (self.state() / "files").mkdir(parents=True)
        (self.state() / "files" / "0").write_text("original\n")
        (self.state() / "journal.json").write_text("")                         # torn by a power loss
        with self.assertRaises(inplace.SwapError):
            with inplace.swapped(self.repo, {"calc.py": b"mutant"}):
                pass
        self.assertEqual((self.state() / "files" / "0").read_text(), "original\n")
        self.assertIn("NotImplementedError", (self.repo / "calc.py").read_text())

    def test_a_missing_backup_never_deletes_the_file(self):
        from aiharness import inplace
        with inplace.swapped(self.repo, {"calc.py": b"mutant\n"}):
            import shutil as sh
            sh.rmtree(self.state() / "files")
        self.assertTrue((self.repo / "calc.py").exists())
        with self.assertRaises(inplace.SwapError):                               # the journal stays for a person
            with inplace.swapped(self.repo, {"calc.py": b"again"}):
                pass

    def test_a_crafted_journal_cannot_write_outside_the_repository(self):
        from aiharness import inplace
        (self.state() / "files").mkdir(parents=True)
        (self.state() / "files" / "0").write_text("pwned")
        inplace._write_journal(self.repo, [{"path": "../outside.txt", "existed": True, "backup": "files/0",
                                            "orig": "x", "wrote": None}])
        notes = []
        try:
            notes = inplace.recover(self.repo)
        except inplace.SwapError:
            pass
        self.assertFalse((self.tmp / "outside.txt").exists())

    def test_verify_waits_for_a_running_session(self):
        from aiharness import inplace, verify
        import multiprocessing
        ready, done = multiprocessing.Event(), multiprocessing.Event()
        proc = multiprocessing.Process(target=_hold, args=(str(self.repo), ready, done))
        proc.start()
        self.addCleanup(proc.join)
        self.addCleanup(done.set)
        ready.wait(10)
        with self.assertRaises(inplace.SwapError):
            verify.run(self.repo, "F1")


def _hold(repo, ready, done):
    from pathlib import Path
    from aiharness import inplace
    with inplace.session(Path(repo)):
        ready.set()
        done.wait(10)


class MutationHonestyTest(HardeningCase):
    def setUp(self):
        super().setUp()
        self.write("calc.py", IMPL)
        self.write("tests/test_calc.py", "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n"
                                         "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
                                         "        self.assertEqual(add(0, 4), 4)\n        self.assertEqual(add(1, 1), 2)\n")

    def test_blocked_mutants_leave_the_gate_undecided(self):
        from aiharness import mutation
        from unittest import mock
        with mock.patch.object(mutation.changes, "run_suites", side_effect=[("pass", 0.1, "")] + [("blocked", 0.1, "docker down")] * 10):
            result = mutation.run(self.repo, "F1")
        ok, why = mutation.verdict(self.repo, "F1")
        self.assertFalse(ok)
        self.assertIn("could not run", why)
        self.assertTrue(all(r["status"] == "error" for r in result["results"]))

    def test_changed_code_with_nothing_to_mutate_needs_a_person(self):
        from aiharness import mutation
        self.write("calc.py", "def add(a, b):\n    pass\n")
        mutation.run(self.repo, "F1")
        ok, why = mutation.verdict(self.repo, "F1")
        self.assertFalse(ok)
        self.assertIn("no-mutants@feature", why)
        mutation.accept(self.repo, "F1", ["no-mutants@feature"], "a one-line delegation; covered by test_add")
        self.assertTrue(mutation.verdict(self.repo, "F1")[0])

    def test_mutants_that_do_not_compile_are_not_kills(self):
        from aiharness import mutation
        found = mutation.mutants_of("a.ts", "import * as fs from 'fs';\nexport * from './x';\nconst s = \"a\" + b;\n", None)
        self.assertEqual(found, [])
        self.assertEqual(mutation.mutants_of("a.rb", "class A < B\nend\n", None), [])
        self.assertEqual(mutation._status("fail", "  File \"calc.py\", line 2\nSyntaxError: invalid syntax\n"), "nonviable")
        self.assertEqual(mutation._status("fail", "AssertionError: 3 != 5"), "killed")

    def test_python_returns_are_mutated_too(self):
        from aiharness import mutation
        found = {(m["before"], m["after"]) for m in mutation.mutants_of("m.py", "def f(x):\n    return x.strip()\n", None)}
        self.assertIn(("return x.strip()", "return None"), found)


class GateSpellingTest(HardeningCase):
    def test_abbreviated_flags_reordered_words_and_split_lines_still_ask(self):
        for command in ("ahk tests audit F1 --acc no-tests@feature --reason r",
                        "ahk record F1 --stage s --conf",
                        "ahk review --reason x decide F1 code-reviewer accept",
                        "ahk \\\nrecord F1 --stage s --co\\\nnfirm",
                        "ahk record F1 --stage s \\\n--confirm",
                        "bash -c 'ahk tests mutate F1 --accept x --reason y'",
                        "python3 -m aiharness tests audit F1 --accept x --reason y",
                        "python3 -c \"__import__('aiharness')\"",
                        "cd .harness && echo x > features/F1/state.json",
                        "git -C . checkout -- .harness/features/F1/state.json"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), "ask")
        for command in ("ahk review status F1", "ahk tests audit F1", "ahk skills search tdd"):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), "allow")

    def test_the_cli_takes_no_abbreviated_options(self):
        from aiharness import cli
        with self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["tests", "audit", "F1", "--acc", "x"])
        with self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["record", "F1", "--stage", "s", "--conf"])


class PinTest(HardeningCase):
    def test_a_deleted_pin_fails_closed_instead_of_trusting_state(self):
        (self.fdir / "evidence" / "base.json").unlink()
        self.write("calc.py", IMPL)
        self.commit_all("work")
        state = feature.load(self.repo, "F1")
        state["base"] = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                       text=True).stdout.strip()
        (self.fdir / "state.json").write_text(json.dumps(state))
        ok, why = checks.run("tests_honest", self.ctx())
        self.assertFalse(ok)
        self.assertIn("base", why)

    def test_touching_an_approval_adds_no_review_round(self):
        rdir = self.fdir / "review"
        rdir.mkdir()
        verdict = rdir / "code-reviewer.json"
        verdict.write_text(json.dumps({"verdict": "changes_requested", "findings": []}))
        review.sync(self.repo, "F1")
        verdict.write_text(json.dumps({"verdict": "approve", "findings": []}))
        review.sync(self.repo, "F1")
        for _ in range(3):
            self.write("calc.py", (self.repo / "calc.py").read_text() + "# edit\n")
            os.utime(verdict)
            review.sync(self.repo, "F1")
        self.assertEqual(review._rounds(self.fdir, "code-reviewer"), 1)


class DigestSideEffectTest(HardeningCase):
    def test_the_digest_leaves_no_objects_and_no_index_changes(self):
        self.write("calc.py", IMPL)
        self.write("new_module.py", "x = 1\n")
        index = self.repo / ".git" / "index"
        before_index = index.read_bytes()
        count = lambda: subprocess.run(["git", "-C", str(self.repo), "count-objects"], capture_output=True,
                                       text=True).stdout
        before = count()
        worktree_digest(self.repo)
        self.assertEqual(count(), before)
        self.assertEqual(index.read_bytes(), before_index)
