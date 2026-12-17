"""Property tests for verify-declared-suites: whatever the configuration, no declared suite goes missing."""
import json
import unittest

from helpers import TempRepoCase
from proptest import given, lists, sampled_from
from aiharness import verify

PLAIN = ["unit", "lint"]
MATRIX = ["component", "e2e"]                      # declared as "<name>:${matrix.tenant}"
DECLARED = PLAIN + [f"{name}:${{matrix.tenant}}" for name in MATRIX]
MATRICES = [None, [], ["acme"], ["acme", "beta"], "acme", ["acme", "acme"], [1, 2], ["acme", ""]]
VALID = (["acme"], ["acme", "beta"])
COMMANDS = ["true", "false", None]                 # passes, fails, not configured


class VerifyDeclaredSuitesProperties(TempRepoCase):
    def full_run(self, suites, matrix, commands):
        chosen = dict(zip(PLAIN + MATRIX, commands))
        body = f"version = 1\n[verify]\nsuites = {json.dumps(suites)}\n[verify.commands]\n"
        body += "".join(f"{name} = '{command}'\n" for name, command in chosen.items() if command)
        if matrix is not None:
            body += f"[matrix]\ntenant = {json.dumps(matrix)}\n"
        self.write(".harness/harness.toml", body)
        result = verify.run(self.repo)
        return result, {s["name"]: s["outcome"] for s in result["suites"]}

    def expected(self, declared, matrix):
        """The rows a declared suite must show up as: its instances, or itself when it cannot be expanded."""
        if "${" not in declared or matrix not in VALID:
            return [declared]
        return [f"{declared.split(':')[0]}:{value}" for value in matrix]

    @given(lists(sampled_from(DECLARED), max_size=5), sampled_from(MATRICES),
           lists(sampled_from(COMMANDS), min_size=4, max_size=4), runs=40)
    def test_prop_1_for_every_configuration_each_entry(self, suites, matrix, commands):  # PROP-1
        _, rows = self.full_run(suites, matrix, commands)
        for declared in suites:
            for name in self.expected(declared, matrix):
                self.assertIn(name, rows)

    @given(lists(sampled_from(DECLARED), max_size=5), sampled_from(MATRICES),
           lists(sampled_from(COMMANDS), min_size=4, max_size=4), runs=40)
    def test_prop_2_full_run_with_outcome_pass(self, suites, matrix, commands):  # PROP-2
        result, rows = self.full_run(suites, matrix, commands)
        if result["outcome"] != "pass":
            return
        self.assertTrue(suites)                                               # nothing declared is not a pass
        for declared in suites:
            self.assertTrue("${" not in declared or matrix in VALID)          # every matrix suite could expand
            for name in self.expected(declared, matrix):
                self.assertEqual(rows[name], "pass")


if __name__ == "__main__":
    unittest.main()
