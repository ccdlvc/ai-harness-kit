"""Proof over claims, part 3: mutation testing on the changed lines."""
import sys
import textwrap
import unittest
from unittest import mock

from helpers import TempRepoCase
from aiharness import checks, feature, mutation

IMPL = "def add(a, b):\n    if a == 0:\n        return b\n    return a + b\n"
WEAK = "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n    def test_zero(self):  # AC-1\n        self.assertEqual(add(0, 5), 5)\n"
STRONG = WEAK + "\n    def test_sum(self):\n        self.assertEqual(add(2, 3), 5)\n        self.assertEqual(add(1, 1), 2)\n"


class MutantsTest(unittest.TestCase):
    def mutate(self, path, text):
        return [(m["line"], m["before"], m["after"]) for m in mutation.mutants_of(path, text, None)]

    def test_python_operators_literals_and_conditions(self):
        found = self.mutate("calc.py", IMPL)
        self.assertIn((2, "==", "!="), found)
        self.assertIn((2, "0", "1"), found)
        self.assertIn((2, "if a == 0:", "if not (a == 0):"), found)
        self.assertIn((4, "+", "-"), found)

    def test_strings_comments_and_docstrings_are_left_alone(self):
        text = 'def f(x):\n    """the total is a + b\n    and c == d"""\n    s = "a + b"  # x + y\n    return x\n'
        self.assertEqual(self.mutate("m.py", text), [(5, "return x", "return None")])   # only the code

    def test_c_like_code_skips_generics_arrows_and_shifts(self):
        text = "List<String> names = list;\nconst f = (a) => a;\nx -> y;\nint z = a >> 2;\n/* a == b */\n"
        self.assertEqual([m for m in self.mutate("A.java", text) if m[1] not in ("2",)], [])
        found = self.mutate("a.ts", "if (a === b && c > limit) { return true; } // x == y\n")
        self.assertEqual({m[1] for m in found}, {"===", "&&", ">", "true"})

    def test_sampling_is_capped_and_deterministic(self):
        candidates = [{"id": f"f{i % 3}.py:{i}:1:==", "file": f"f{i % 3}.py"} for i in range(40)]
        first = mutation.sample(candidates, 7)
        self.assertEqual(len(first), 7)
        self.assertEqual(first, mutation.sample(candidates, 7))
        self.assertEqual({c["file"] for c in first}, {"f0.py", "f1.py", "f2.py"})


class MutationRunCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        unit = f"{sys.executable} -m unittest discover -s tests -t . -q"
        self.write(".harness/harness.toml", f'version = 1\n[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "{unit}"\n')
        self.write(".gitignore", ".harness/features/\n.harness/tmp/\n__pycache__/\n")
        self.write("calc.py", "def add(a, b):\n    raise NotImplementedError\n")
        self.write("tests/__init__.py", "")
        self.commit_all("base")
        feature.init_feature(self.repo, "F1", size="small")
        self.fdir = feature.feature_dir(self.repo, "F1")
        self.write("calc.py", IMPL)

    def ctx(self):
        return {"repo": self.repo, "feature_dir": self.fdir, "text": ""}


class MutationRunTest(MutationRunCase):
    def test_weak_tests_let_mutants_survive_and_fail_the_gate(self):
        self.write("tests/test_calc.py", WEAK)
        result = mutation.run(self.repo, "F1")
        self.assertEqual(result["killed"], 1)                                    # only `return None` on line 3
        self.assertEqual((self.repo / "calc.py").read_text(), IMPL)              # every mutant undone
        ok, why = checks.run("mutation_score_met", self.ctx())
        self.assertFalse(ok)
        self.assertIn("survived", why)

    def test_strong_tests_kill_them_all(self):
        self.write("tests/test_calc.py", STRONG)
        self.assertEqual(mutation.run(self.repo, "F1")["killed"], 6)
        ok, why = checks.run("mutation_score_met", self.ctx())
        self.assertTrue(ok, why)
        self.write("calc.py", IMPL + "\n")
        self.assertFalse(checks.run("mutation_score_met", self.ctx())[0])        # stale after a change

    def test_an_equivalent_mutant_can_be_accepted_with_a_reason(self):
        cfg = self.repo / ".harness" / "harness.toml"
        cfg.write_text(cfg.read_text() + "[tests]\nmutation_min_score = 0.9\n")
        self.write("tests/test_calc.py", STRONG.replace("        self.assertEqual(add(1, 1), 2)\n", ""))
        result = mutation.run(self.repo, "F1")
        [survivor] = result["survived"]
        self.assertEqual(survivor["after"], "1")
        self.assertFalse(checks.run("mutation_score_met", self.ctx())[0])        # 3 of 4 < 0.9
        with self.assertRaises(ValueError):
            mutation.accept(self.repo, "F1", [survivor["id"]], "")
        mutation.accept(self.repo, "F1", [survivor["id"]], "a == 1 and a == 0 behave the same here")
        ok, why = checks.run("mutation_score_met", self.ctx())
        self.assertTrue(ok, why)

    def test_the_tests_must_pass_first(self):
        self.write("tests/test_calc.py", WEAK.replace("), 5)", "), 6)"))
        with self.assertRaises(ValueError):
            mutation.run(self.repo, "F1")

    def test_a_mutant_that_hangs_is_killed_by_the_timeout(self):
        self.write("calc.py", "def spin(n):\n    i = 0\n    while i < n:\n        i = i + 1\n    return i\n")
        self.write("tests/test_calc.py", "import unittest\nfrom calc import spin\n\nclass T(unittest.TestCase):\n"
                                         "    def test_spin(self):\n        self.assertEqual(spin(3), 3)\n")
        with mock.patch.object(mutation, "MIN_TIMEOUT", 2):
            result = mutation.run(self.repo, "F1")
        hung = [m for m in result["results"] if m["after"] == "-"]
        self.assertTrue(hung and all(m["status"] == "killed" for m in hung))

    def test_a_tests_only_change_has_nothing_to_mutate(self):
        self.write("calc.py", "def add(a, b):\n    raise NotImplementedError\n")       # back to the base
        self.write("tests/test_more.py", "import unittest\n\nclass M(unittest.TestCase):\n"
                                         "    def test_m(self):\n        self.assertEqual(3 - 1, 2)\n")
        mutation.run(self.repo, "F1")
        ok, why = checks.run("mutation_score_met", self.ctx())
        self.assertTrue(ok, why)
        self.assertIn("no production code", why)

    def test_a_native_tool_can_score_instead(self):
        self.write("tests/test_calc.py", STRONG)
        script = textwrap.dedent('''
            version = 1
            [verify]
            suites = ["unit"]
            [verify.commands]
            unit = "true"
            [tests]
            mutation_command = "echo 'Mutation score: 82.5%'"
            mutation_score_pattern = "score: (?P<score>[0-9.]+)%"
        ''')
        self.write(".harness/harness.toml", script)
        self.assertEqual(mutation.run(self.repo, "F1")["score"], 0.825)
        self.assertTrue(checks.run("mutation_score_met", self.ctx())[0])



class NativeCommandTest(MutationRunCase):
    def command(self, command, pattern=r"score: (?P<score>[0-9.]+)%"):
        self.write("tests/test_calc.py", STRONG)
        self.write(".harness/harness.toml", textwrap.dedent(f'''
            version = 1
            [verify]
            suites = ["unit"]
            [verify.commands]
            unit = "true"
            [tests]
            mutation_command = "{command}"
            mutation_score_pattern = '{pattern}'
        '''))

    def test_it_gets_the_changed_files_and_the_diff(self):
        self.command("echo mutating {files} with {diff}; echo score: 66.67%")
        record = mutation.run(self.repo, "F1")
        self.assertEqual(record["score"], 0.6667)
        log = next((self.repo / record["logs"]).glob("*.log")).read_text()
        self.assertIn("mutating calc.py with ", log)
        self.assertTrue(checks.run("mutation_score_met", self.ctx())[0])

    def test_only_the_tools_own_output_counts(self):
        self.command("true {files}")                              # prints nothing: a file name is the only match
        self.write("score: 100% of it.py", "X = 1\n")
        with self.assertRaisesRegex(ValueError, "held no score"):
            mutation.run(self.repo, "F1")
        self.command("no-such-mutation-tool {files}")             # not installed
        with self.assertRaisesRegex(ValueError, "did not run"):
            mutation.run(self.repo, "F1")
        self.assertFalse(checks.run("mutation_score_met", self.ctx())[0])

    def test_it_keeps_reading_the_first_score(self):
        self.command("echo score: 55.0%; echo zzz.js score: 100.0%")
        self.assertEqual(mutation.run(self.repo, "F1")["score"], 0.55)
