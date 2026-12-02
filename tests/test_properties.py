"""Proof over claims, part 4: properties and formal checks, and `ahk tests check`."""
import io
import os
import sys
from contextlib import redirect_stdout

from helpers import TempRepoCase
from aiharness import checks, cli, feature, properties, verify

PBT_TEST = ("from hypothesis import given, strategies as st\nfrom calc import add\n\n"
            "@given(st.integers(), st.integers())\ndef test_add_commutes(a, b):  # PROP-1\n"
            "    assert add(a, b) == add(b, a)\n")
EXAMPLE_TEST = "from calc import add\n\ndef test_add():  # PROP-1\n    assert add(1, 2) == 3\n"


class PropertiesCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        unit = f"{sys.executable} -m unittest discover -s tests -t . -q"
        self.write(".harness/harness.toml", 'version = 1\n[verify]\nsuites = ["unit", "formal"]\n[verify.commands]\n'
                                            f'unit = "{unit}"\nformal = "{sys.executable} -c pass"\n')
        self.write(".gitignore", ".harness/features/\n.harness/tmp/\n__pycache__/\n")
        self.write("calc.py", "def add(a, b):\n    raise NotImplementedError\n")
        self.write("tests/__init__.py", "")
        self.commit_all("base")
        feature.init_feature(self.repo, "F1", size="small")
        self.fdir = feature.feature_dir(self.repo, "F1")
        self.write("calc.py", "def add(a, b):\n    return a + b\n")

    def declare(self, *lines):
        (self.fdir / "feature.md").write_text("## Contract [contract]\n### Properties\n" + "\n".join(lines) + "\n")

    def gate(self):
        return checks.run("properties_tested", {"repo": self.repo, "feature_dir": self.fdir, "text": ""})


class PropertiesTest(PropertiesCase):
    def test_no_properties_pass_unless_required(self):
        self.assertTrue(self.gate()[0])
        cfg = self.repo / ".harness" / "harness.toml"
        cfg.write_text(cfg.read_text() + "[tests]\nrequire_properties = true\n")
        ok, why = self.gate()
        self.assertFalse(ok)
        self.assertIn("PROP-", why)

    def test_a_property_needs_a_property_based_test_that_names_it(self):
        self.declare("- PROP-1: add(a, b) == add(b, a) for all integers")
        self.assertIn("PROP-1", self.gate()[1])
        self.write("tests/test_add.py", EXAMPLE_TEST)
        ok, why = self.gate()
        self.assertFalse(ok)
        self.assertIn("property-based", why)
        self.write("tests/test_add.py", PBT_TEST)
        self.assertEqual(properties.definitions(self.repo, "F1"), {"PROP-1": "add(a, b) == add(b, a) for all integers"})
        self.assertTrue(self.gate()[0])

    def test_a_formal_property_needs_a_passing_signed_formal_suite(self):
        self.declare("- INV-1: the ledger never goes negative (formal)")
        self.assertFalse(self.gate()[0])
        verify.run(self.repo, "F1")
        ok, why = self.gate()
        self.assertFalse(ok)
        self.assertIn("specification", why)                                  # no spec names INV-1 yet
        self.write("specs/Ledger.tla", "---- MODULE Ledger ----\nINV_1 == balance >= 0\n====\n")
        verify.run(self.repo, "F1")
        ok, why = self.gate()
        self.assertTrue(ok, why)
        self.write("calc.py", "def add(a, b):\n    return b + a\n")
        self.assertFalse(self.gate()[0])                                     # the formal run is stale
        cfg = self.repo / ".harness" / "harness.toml"
        cfg.write_text(cfg.read_text().replace(f'formal = "{sys.executable} -c pass"', 'formal = "true"'))
        verify.run(self.repo, "F1")
        ok, why = self.gate()
        self.assertFalse(ok)
        self.assertIn("does nothing", why)


class CheckCommandTest(PropertiesCase):
    def h(self, *args):
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            with redirect_stdout(io.StringIO()) as out:
                code = cli.main(list(args))
        finally:
            os.chdir(cwd)
        return code, out.getvalue()

    def test_check_runs_every_proof_and_reports_each(self):
        self.write("tests/test_calc.py", "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n"
                                         "    def test_add(self):  # AC-1\n        self.assertEqual(add(2, 3), 5)\n"
                                         "        self.assertEqual(add(-1, 1), 0)\n")
        code, out = self.h("tests", "check")
        self.assertEqual(code, 0, out)
        for name in ("audit", "red/green", "properties", "mutation"):
            self.assertIn(name, out)
        self.write("tests/test_calc.py", "import unittest\n\nclass T(unittest.TestCase):\n"
                                         "    def test_add(self):\n        self.assertTrue(True)\n")
        code, out = self.h("tests", "check")
        self.assertEqual(code, 1, out)
