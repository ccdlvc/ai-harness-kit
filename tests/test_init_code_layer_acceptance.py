"""`ahk init` proposes a layer for the source files no profile layer covers."""
import io
import os
import tomllib
import unittest
from contextlib import redirect_stdout

from helpers import TempRepoCase
from aiharness import cli, init


class InitCodeLayerAcceptance(TempRepoCase):

    def layers(self, *files: str, profile: str | None = None) -> dict:
        for rel in files:
            self.write(rel, "x = 1\n")
        init.propose(self.repo, profile)
        return tomllib.loads((self.repo / ".harness/_proposal/harness.toml").read_text())["layers"]

    def test_ac_1_code_no_layer_covers_gets_its_own(self):  # AC-1
        layers = self.layers("pyproject.toml", "src/receipts/core.py", "tests/test_core.py")
        self.assertEqual(layers["code"]["paths"], ["src/**"])
        self.assertEqual(layers["code"]["agent"], "code-engineer")
        self.assertEqual(list(layers), ["infra", "test", "code"])  # last: a profile layer stays the named owner

    def test_ac_2_a_shared_folder_is_split(self):  # AC-2
        layers = self.layers("pyproject.toml", "src/shop/api/routes.py", "src/shop/main.py", "src/shop/billing/tax.py")
        self.assertEqual(layers["code"]["paths"], ["src/shop/billing/**", "src/shop/main.py"])
        self.assertEqual(layers["api"]["paths"], ["**/api/**"])

    def test_ac_2_brackets_in_a_name_are_no_pattern(self):  # AC-2
        layers = self.layers("pyproject.toml", "web/api/a.py", "web/[id]/page.tsx")
        self.assertTrue(init._matches(["web/[id]/page.tsx"], layers["code"]["paths"][0]))
        self.assertFalse(init._matches(["web/i/page.tsx"], layers["code"]["paths"][0]))

    def test_ac_2_components_are_source_files_too(self):  # AC-2
        layers = self.layers("package.json", "src/main.ts", "src/components/A.vue", "admin/Panel.svelte",
                             profile="web-frontend")
        self.assertEqual(layers["code"]["paths"], ["admin/**", "src/main.ts"])

    def test_ac_3_the_code_layer_of_the_profile_is_extended(self):  # AC-3
        layers = self.layers("src/a.py", "app/b.py", profile="generic")
        self.assertEqual(layers["code"]["paths"], ["src/**", "app/**"])
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["init", "--accept"]), 0)

    def test_ac_4_nothing_to_own_gives_no_layer(self):  # AC-4
        self.write("src/shop/__init__.py", "")
        layers = self.layers("setup.py", "pyproject.toml", "vendor/x.py", ".tools/y.py", "src/shop/tax_test.py")
        self.assertNotIn("code", layers)

    def test_ac_4_only_the_top_build_folder_is_output(self):  # AC-4
        layers = self.layers("go.mod", "build/gen.go", "ios/Pods/p.swift", "internal/build/b.go", profile="go")
        self.assertEqual(layers["code"]["paths"], ["internal/**"])

    def test_ac_3_any_folder_name_gives_valid_toml(self):  # AC-3
        paths = ["\U0001f642/**"]
        self.assertEqual(tomllib.loads("a = " + init._toml_list(paths)), {"a": paths})


if __name__ == "__main__":
    unittest.main()
