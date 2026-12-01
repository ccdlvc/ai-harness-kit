"""The CI 'parse every TOML and JSON file' step, run locally so a broken file never reaches CI."""
import json
import subprocess
import tomllib
import unittest

from helpers import KIT


class RepoFilesTest(unittest.TestCase):
    def test_every_tracked_toml_and_json_file_parses(self):
        tracked = subprocess.run(["git", "-C", str(KIT), "ls-files", "*.toml", "*.json", "**/*.toml", "**/*.json"],
                                 capture_output=True, text=True, check=True).stdout.split()
        self.assertTrue(tracked)
        for rel in sorted(set(tracked)):
            with self.subTest(file=rel):
                text = (KIT / rel).read_text()
                tomllib.loads(text) if rel.endswith(".toml") else json.loads(text)


if __name__ == "__main__":
    unittest.main()
