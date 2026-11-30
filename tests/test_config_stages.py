import unittest

from helpers import TempRepoCase
from aiharness import config, stages, util


class UtilTest(unittest.TestCase):
    def test_deep_merge_returns_new_dict_and_overrides(self):
        a = {"x": 1, "t": {"a": 1, "b": 2}, "l": [1]}
        b = {"t": {"b": 3}, "l": [2]}
        merged = util.deep_merge(a, b)
        self.assertEqual(merged, {"x": 1, "t": {"a": 1, "b": 3}, "l": [2]})
        self.assertEqual(a["t"]["b"], 2)  # original untouched

    def test_estimate_tokens(self):
        self.assertEqual(util.estimate_tokens("a" * 40), 10)


class ConfigTest(TempRepoCase):
    def test_defaults_without_project_file(self):
        cfg = config.load(self.repo)
        self.assertEqual(cfg["judge"]["backend"], "auto")
        self.assertIn("gate_actions", cfg)

    def test_profile_and_project_layering(self):
        self.write(".harness/harness.toml", 'version = 1\nprofile = "spring-gradle"\n[verify]\ncoverage_min = 0.9\n')
        cfg = config.load(self.repo)
        self.assertEqual(cfg["verify"]["coverage_min"], 0.9)      # project wins
        self.assertIn("build", cfg["verify"]["commands"])        # from profile
        self.assertIn("stack/spring-gradle", cfg["_extends"])

    def test_org_pack_resolved_from_user_config(self):
        pack = self.tmp / "orgpack"
        pack.mkdir()
        (pack / "org.toml").write_text('name = "example-org"\n[ticket]\npattern = "PROJ-\\\\d+"\n')
        (self.home / "config.toml").write_text(f'[orgs]\nexample-org = "{pack}"\n')
        self.write(".harness/harness.toml", 'profile = "generic"\norg = "example-org"\n')
        cfg = config.load(self.repo)
        self.assertEqual(cfg["ticket"]["pattern"], "PROJ-\\d+")

    def test_unknown_org_is_an_error(self):
        self.write(".harness/harness.toml", 'org = "missing"\n')
        with self.assertRaises(config.ConfigError):
            config.load(self.repo)


class StagesTest(TempRepoCase):
    def test_default_order(self):
        ids = [s["id"] for s in stages.load(config.load(self.repo))]
        self.assertEqual(ids[:3], ["biz-spec", "epic", "story"])
        self.assertLess(ids.index("contract"), ids.index("implementation"))
        self.assertEqual(ids[-1], "release")

    def test_downstream_and_upstream(self):
        st = stages.load(config.load(self.repo))
        self.assertIn("release", stages.downstream(st, "impact"))
        self.assertNotIn("story", stages.downstream(st, "impact"))
        self.assertIn("story", stages.upstream(st, "impact"))

    def test_override_disables_stage(self):
        self.write(".harness/harness.toml", '[[stage_overrides]]\nid = "epic"\nenabled = false\n')
        ids = [s["id"] for s in stages.load(config.load(self.repo))]
        self.assertNotIn("epic", ids)
        story = next(s for s in stages.load(config.load(self.repo)) if s["id"] == "story")
        self.assertNotIn("epic", story["after"])


if __name__ == "__main__":
    unittest.main()
