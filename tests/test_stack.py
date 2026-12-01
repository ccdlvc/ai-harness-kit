import unittest

from helpers import TempRepoCase
from aiharness import init, stack
from aiharness.util import kit_root, load_toml


class ProfileChooseTest(unittest.TestCase):
    def test_every_profile_says_when_to_choose_it(self):
        for name in init.profile_names():
            choose = load_toml(kit_root() / "profiles" / name / "profile.toml").get("choose")
            with self.subTest(profile=name):
                self.assertIsNotNone(choose, "missing [choose]")
                self.assertTrue(choose["platforms"])
                self.assertLessEqual(set(choose["platforms"]), set(stack.PLATFORMS))
                self.assertTrue(choose["good_for"])
                self.assertTrue(choose["avoid_when"])
                self.assertIsInstance(choose["bootstrap"], str)


class CatalogTest(TempRepoCase):
    def test_catalog_lists_every_profile_and_the_mode(self):
        init.greenfield(self.repo, "indie")
        cat = stack.catalog(self.repo)
        self.assertEqual(cat["mode"], "indie")
        self.assertEqual({p["name"] for p in cat["profiles"]}, set(init.profile_names()))
        text = stack.catalog_text(cat)
        self.assertIn("web-frontend", text)
        self.assertIn("good for:", text)


if __name__ == "__main__":
    unittest.main()
