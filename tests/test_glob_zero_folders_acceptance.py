"""Acceptance tests for glob-zero-folders: a `/**/` inside a glob matches any number of folders, zero included."""
import fnmatch
import ntpath
import time
import tomllib
import unittest
from unittest import mock

from helpers import TempRepoCase
from proptest import given, texts
from aiharness import init
from aiharness.util import glob_match


def spellings(pattern: str) -> set[str]:
    """The pattern with and without each of its `**/` folder parts."""
    found, todo = set(), ["/" + pattern]
    while todo:
        one = todo.pop()
        if one not in found:
            found.add(one)
            todo += [one[:i] + one[i + 3:] for i in range(len(one)) if one.startswith("/**/", i)]
    return found


class GlobZeroFolders(TempRepoCase):
    def test_ac_1_an_inner_double_star_matches_zero_folders(self):  # AC-1
        for pattern, direct, nested in (
                ("src/**/services/**", "src/services/a.ts", "src/x/y/services/a.ts"),
                ("lib/**/screens/**", "lib/screens/a.dart", "lib/x/screens/a.dart"),
                ("internal/**/service/**", "internal/service/a.go", "internal/x/service/a.go")):
            with self.subTest(pattern=pattern):
                self.assertTrue(glob_match(direct, pattern))
                self.assertTrue(glob_match(nested, pattern))

    def test_ac_2_each_one_matches_zero_folders_on_its_own(self):  # AC-2
        for path in ("src/features/model/a.ts", "src/x/features/model/a.ts", "src/features/x/model/a.ts",
                     "src/x/features/y/model/a.ts"):
            with self.subTest(path=path):
                self.assertTrue(glob_match(path, "src/**/features/**/model/**"))

    def test_ac_3_names_are_not_joined_and_other_matches_stay(self):  # AC-3
        for path, pattern, expected in (
                ("src/myservices/a.ts", "src/**/services/**", False),
                ("srcservices/a.ts", "src/**/services/**", False),
                ("mysrc/services/a.ts", "src/**/services/**", False),
                ("src/services", "src/**/services/**", False),
                ("a/x/b/c", "a/*/c", True),
                ("package.json", "**/package.json", True),
                ("mypackage.json", "**/package.json", False)):
            with self.subTest(path=path, pattern=pattern):
                self.assertEqual(glob_match(path, pattern), expected)

    @given(texts("aab//.", max_size=9), texts("ab/*?.", max_size=5), texts("ab/*?", max_size=4),
           texts("ab*?/", max_size=4), runs=3000)
    def test_ac_3_equals_the_old_matching_over_every_spelling(self, path, head, middle, tail):  # AC-3
        pattern = f"{head}/**/{middle}/**/{tail}"
        expected = any(fnmatch.fnmatchcase("/" + path, p) for p in spellings(pattern))
        self.assertEqual(glob_match(path, pattern), expected, (path, pattern))

    def test_ac_3_a_set_with_slashes_is_still_a_set(self):  # AC-3
        for path, pattern in (("*x", "[/**/-9]x"), ("a", "[/**/a]"), ("]b", "[]/**/]b"), ("cb", "[!/**/]b")):
            with self.subTest(path=path, pattern=pattern):
                self.assertTrue(glob_match(path, pattern))
        self.assertFalse(glob_match(".", "[/**/a]"))

    def test_ac_3_many_double_stars_stay_cheap(self):  # AC-3: the hooks match a project's own patterns on every edit
        start = time.monotonic()
        self.assertFalse(glob_match("a/" * 120 + "b", "**/" + "a/**/" * 8 + "zz"))
        self.assertLess(time.monotonic() - start, 2)

    def test_ac_3_windows_paths_match_as_before(self):  # AC-3
        with mock.patch("os.path", ntpath), mock.patch("os.sep", "\\"):
            self.assertTrue(glob_match(r"SRC\services\A.ts", "src/**/services/**"))

    def test_ac_4_init_puts_a_direct_folder_in_its_layer(self):  # AC-4
        self.write("package.json", '{"dependencies": {"express": "4"}}\n')
        self.write("tsconfig.json", "{}\n")
        self.write("src/services/a.ts", "export const a = 1;\n")
        init.propose(self.repo)
        layers = tomllib.loads((self.repo / ".harness/_proposal/harness.toml").read_text())["layers"]
        self.assertIn("src/**/services/**", layers["domain"]["paths"])


if __name__ == "__main__":
    unittest.main()
