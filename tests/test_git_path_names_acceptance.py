"""File names git would quote (not ASCII, quotes, blanks) are read as they are on disk."""
import json
import tomllib
import unittest
from pathlib import Path

from helpers import TempRepoCase
from aiharness import changes, config, context, feature, graph, guardrails, init, mutation, properties, review, scaffold, verify
from aiharness.util import git, repo_files

NAME = "đơn/tính.py"
ODD = [NAME, 'q"x.py', "back\\slash.py", "line\nbreak.py", " đầu.py"]


class GitPathNamesAcceptance(TempRepoCase):

    def test_ac_1_repo_files_returns_names_as_they_are(self):  # AC-1
        for rel in ODD:
            self.write(rel, "x = 1\n")
        self.assertEqual(sorted(repo_files(self.repo)), sorted(ODD))  # untracked
        self.commit_all()
        self.assertEqual(sorted(repo_files(self.repo)), sorted(ODD))  # tracked
        self.assertIn("đơn/tính.py", repo_files(self.repo))
        self.assertEqual(len(repo_files(self.repo, limit=2)), 2)

    def test_ac_1_no_files_and_no_git(self):  # AC-1
        self.assertEqual(repo_files(self.repo), [])
        plain = self.tmp / "plain"
        (plain / "đơn").mkdir(parents=True)
        (plain / NAME).write_text("")
        self.assertEqual(repo_files(plain), [NAME])

    def test_ac_2_init_gives_the_file_a_layer(self):  # AC-2
        self.write("pyproject.toml", "")
        self.write(NAME, "x = 1\n")
        init.propose(self.repo)
        layers = tomllib.loads((self.repo / ".harness/_proposal/harness.toml").read_text())["layers"]
        self.assertEqual(layers["code"]["paths"], ["đơn/**"])

    def test_ac_3_a_profile_layer_with_only_that_file_is_active(self):  # AC-3
        self.write("api/đơn.py", "x = 1\n")
        self.assertIn("api", init.active_layers(self.repo, {"layers": {"api": {"paths": ["api/**"]}}}))

    def test_ac_3_a_guardrail_reads_the_file(self):  # AC-3
        self.write(".harness/harness.toml", "version = 1\n")
        self.write(".harness/guardrails/no-x.toml", 'id = "no-x"\ndescription = "no x"\nengine = "regex"\n'
                   'paths = ["src/**/*.java"]\npattern = "@Forbidden"\nbaseline = []\n'
                   '[fixtures]\nbad = ["@Forbidden"]\ngood = ["ok"]\n')
        self.write("src/main/java/Đơn.java", "@Forbidden class A {}\n")
        [result] = guardrails.check(self.repo, "no-x")
        self.assertEqual(result["outcome"], "fail")
        self.assertIn("Đơn.java", json.dumps(result, ensure_ascii=False))

    def test_ac_3_a_formal_specification_is_found(self):  # AC-3
        self.write("specs/đơn.tla", "INV_1 == TRUE\n")
        self.assertEqual(properties._specs_naming(self.repo, "INV-1"), ["specs/đơn.tla"])

    def test_ac_3_scaffold_finds_contracts_and_feature_files(self):  # AC-3
        self.write("đặc-tả/openapi.yaml", "openapi: 3.1.0\n")
        self.write("tests/đơn/tính.feature", "Feature: x\n")
        self.assertIn("đặc-tả/openapi.yaml", scaffold._contract_hints(self.repo, "python")[0])
        cfg = {"tests": {"globs": ["tests/**"]}}
        self.assertEqual(scaffold._features_dir(self.repo, cfg, Path(".")), "tests/đơn")

    def test_ac_3_a_line_break_in_a_name_stays_in_the_comment(self):  # AC-3
        self.write("a\nraise SystemExit #/openapi.yaml", "openapi: 3.1.0\n")
        [hint, _] = scaffold._contract_hints(self.repo, "python")
        self.assertIn("a raise SystemExit #/openapi.yaml", hint)

    def test_ac_4_the_review_sees_changed_and_new_files(self):  # AC-4
        self.assertIn("**/*.sql", config.load(self.repo)["review"]["triggers"]["migration"])
        self.write("db/đơn.sql", "select 1;\n")
        first = self._review("PROJ-0")  # nothing committed yet: staged and new files are the diff
        self.assertIn("migration: db/đơn.sql", first)
        self.commit_all()
        feature.init_feature(self.repo, "PROJ-1")
        self.write("db/đơn.sql", "select 2;\n")
        self.assertIn("migration: db/đơn.sql", self._review("PROJ-1"))
        self.write("db/mới.sql", "select 3;\n")
        files, added, _ = review._diff(self.repo, feature.load(self.repo, "PROJ-1"))
        self.assertEqual(files, ["db/mới.sql", "db/đơn.sql"])
        self.assertIn("select 3;", added)

    def _review(self, fid: str) -> str:
        if fid == "PROJ-0":
            git(self.repo, "add", "-A")
            feature.init_feature(self.repo, fid)
        return {r["role"]: r["why"] for r in review.required(self.repo, fid)}["architecture-reviewer"]

    def test_ac_5_the_fix_patch_holds_the_new_file(self):  # AC-5
        self.write(".harness/harness.toml", '[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "test -f sửa.txt"\n')
        self.commit_all()
        feature.init_feature(self.repo, "PROJ-1")
        self.assertEqual(verify.run(self.repo, "PROJ-1")["outcome"], "fail")
        self.write("sửa.txt", "repaired\n")
        self.assertEqual(verify.run(self.repo, "PROJ-1")["outcome"], "pass")
        patch = feature.feature_dir(self.repo, "PROJ-1") / "verify/002/fix.patch"
        self.assertIn("+repaired", patch.read_text())

    def test_ac_5_the_mutation_diff_holds_each_file_once(self):  # AC-5
        self.write(NAME, "x = 1\n")
        self.commit_all()
        self.write(NAME, "x = 2\n")
        self.write("mới.py", "y = 1\n")
        diff = mutation._diff(self.repo, "HEAD", [NAME, "mới.py"])
        self.assertEqual((diff.count("+x = 2"), diff.count("+y = 1")), (1, 1))

    def test_ac_6_files_that_change_together(self):  # AC-6
        for text in ("1\n", "2\n"):
            self.write('q"x.py', text)
            self.write("đơn.py", text)
            self.commit_all()
        self.write("other.py", "")
        self.commit_all()
        self.assertEqual(graph.co_change(self.repo, "đơn.py"), [('q"x.py', 2)])
        self.assertEqual(graph.co_change(self.repo, 'q"x.py'), [("đơn.py", 2)])
        self.write("đơn.py", "3\n")
        [item] = context._cochange(self.repo, "no file named here", 3)
        self.assertEqual(item["id"], "cochange:đơn.py")

    def test_ac_7_a_leading_blank_stays(self):  # AC-7
        self.write("a.py", "")
        self.commit_all()
        self.write(" đầu.py", "x = 1\n")
        self.assertEqual(changes.changed(self.repo, "HEAD"), [("A", " đầu.py")])


if __name__ == "__main__":
    unittest.main()
