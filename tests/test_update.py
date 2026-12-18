import datetime as dt
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from fakeserver import FakeServer
from helpers import TempRepoCase
from aiharness import components, context, hooks, release, update

VERSIONS = """# Pinned versions of optional components. Bump deliberately, after running the eval set.
[rag]
version = "0.23.3"           # npm: mcp-local-rag

[kev]
tag = "kev-1.0"              # github.com/jaredpalmer/kev release tag
weights_tag = "v1.0"         # Hugging Face revision tag of the weights

[graph]
version = "0.9.112"          # PyPI: graphifyy
"""


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


class ComponentsTest(TempRepoCase):
    def _registries(self, now):
        ago = lambda days: (now - dt.timedelta(days=days)).isoformat()
        return {
            "/mcp-local-rag": lambda m, b: (200, {"dist-tags": {"latest": "0.25.0-beta.1"}, "time": {
                "created": ago(400), "modified": ago(1), "0.23.3": ago(90), "0.24.0": ago(30), "0.25.0-beta.1": ago(20)}}),
            "/graphifyy/json": lambda m, b: (200, {"info": {"version": "0.10.0"}, "releases": {
                "0.9.112": [{"upload_time_iso_8601": ago(60), "yanked": False}],
                "0.9.120": [{"upload_time_iso_8601": ago(20), "yanked": False}],
                "0.9.121": [{"upload_time_iso_8601": ago(15), "yanked": True}],
                "0.10.0": [{"upload_time_iso_8601": ago(2), "yanked": False}]}}),
            "/repos/jaredpalmer/kev/releases": lambda m, b: (500, {"message": "boom"}),
        }

    def test_check_proposes_the_newest_aged_release_and_write_keeps_comments(self):
        path = self.tmp / "versions.toml"
        path.write_text(VERSIONS)
        now = dt.datetime.now(dt.timezone.utc)
        with FakeServer(self._registries(now)) as srv:
            urls = {"npm": srv.url, "pypi": srv.url, "github": srv.url}
            with mock.patch.dict(components.REGISTRY, urls):
                rows = {r["name"]: r for r in components.check(path, min_age_days=7)}
        self.assertEqual((rows["rag"]["status"], rows["rag"]["proposed"]), ("update", "0.24.0"))   # no pre-release
        self.assertEqual((rows["graph"]["status"], rows["graph"]["proposed"], rows["graph"]["newest"]),
                         ("update", "0.9.120", "0.10.0"))                    # aged, not yanked, not the 2-day-old one
        self.assertTrue(rows["kev"]["status"].startswith("error"))
        components.write(path, rows.values())
        text = path.read_text()
        self.assertIn('version = "0.24.0"           # npm: mcp-local-rag', text)
        self.assertIn('version = "0.9.120"', text)
        self.assertIn('weights_tag = "v1.0"', text)

    def test_nothing_aged_is_too_new(self):
        path = self.tmp / "versions.toml"
        path.write_text(VERSIONS)
        now = dt.datetime.now(dt.timezone.utc)
        fresh = {"/mcp-local-rag": lambda m, b: (200, {"dist-tags": {"latest": "0.24.0"}, "time": {
            "0.23.3": (now - dt.timedelta(days=90)).isoformat(), "0.24.0": (now - dt.timedelta(days=1)).isoformat()}})}
        with FakeServer(fresh) as srv:
            with mock.patch.dict(components.REGISTRY, {"npm": srv.url, "pypi": srv.url, "github": srv.url}):
                rows = {r["name"]: r for r in components.check(path, min_age_days=7)}
        self.assertEqual(rows["rag"]["status"], "too new")


class KitUpdateTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.remote = self.tmp / "remote.git"
        _git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.kit = self.tmp / "kit"
        _git(self.tmp, "clone", "-q", str(self.remote), str(self.kit))
        _git(self.kit, "config", "user.email", "t@example.com")
        _git(self.kit, "config", "user.name", "T")
        (self.kit / "a.txt").write_text("1\n")
        _git(self.kit, "add", "-A")
        _git(self.kit, "commit", "-qm", "one")
        _git(self.kit, "push", "-q", "origin", "main")
        self.other = self.tmp / "other"                     # someone publishes a new version
        _git(self.tmp, "clone", "-q", str(self.remote), str(self.other))
        _git(self.other, "config", "user.email", "t@example.com")
        _git(self.other, "config", "user.name", "T")
        (self.other / "a.txt").write_text("2\n")
        _git(self.other, "commit", "-qam", "two")
        _git(self.other, "push", "-q", "origin", "main")

    def test_check_then_fast_forward(self):
        self.assertEqual(update.status(self.kit)["behind"], 1)
        with mock.patch("shutil.which", return_value=None):
            result = update.apply(self.kit)
        self.assertTrue(result["updated"])
        self.assertEqual((self.kit / "a.txt").read_text(), "2\n")
        self.assertIn("two", "\n".join(result["log"]))
        self.assertEqual(result["plugin"]["status"], "skipped")
        self.assertIn("claude not found", result["plugin"]["detail"])
        self.assertFalse(update.apply(self.kit)["updated"])  # already current

    def test_refuses_local_changes_and_local_commits(self):
        (self.kit / "a.txt").write_text("local edit\n")
        with self.assertRaises(update.UpdateError):
            update.apply(self.kit)
        _git(self.kit, "commit", "-qam", "mine")
        with self.assertRaises(update.UpdateError):
            update.apply(self.kit)

    def test_daily_notice_and_background_check(self):
        update.refresh_cache(self.kit)
        self.write(".harness/harness.toml", "version = 1\n")
        self.assertIn("ahk update", context.l0(self.repo))
        (self.home / "config.toml").write_text("[update]\ncheck = false\n")
        self.assertNotIn("ahk update", context.l0(self.repo))
        (self.home / "config.toml").write_text("")
        with mock.patch("subprocess.Popen") as spawn:
            update.maybe_check_in_background()                # the cache is fresh: no new check
            self.assertFalse(spawn.called)
            cache = update.cache_path()
            data = json.loads(cache.read_text())
            data["checked_at"] = "2000-01-01T00:00:00+00:00"
            cache.write_text(json.dumps(data))
            update.maybe_check_in_background()
            self.assertTrue(spawn.called)

    def test_session_start_never_waits_for_the_network(self):
        self.write(".harness/harness.toml", "version = 1\n")
        with mock.patch.object(update, "maybe_check_in_background") as check:
            hooks.handle("session-start", {"cwd": str(self.repo)})
        self.assertTrue(check.called)


class ReleaseGuardTest(TempRepoCase):
    def _commit(self, version, plugin_text):
        manifest = self.repo / "plugin" / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({"name": "ai-harness", "version": version}))
        (self.repo / "plugin" / "skill.md").write_text(plugin_text)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", version)
        return _git(self.repo, "rev-parse", "HEAD")

    def test_plugin_changes_need_a_version_bump(self):
        base = self._commit("0.1.0", "a")
        same = self._commit("0.1.0", "b")
        self.assertFalse(release.check(self.repo, base, same)[0])
        bumped = self._commit("0.2.0", "c")
        self.assertTrue(release.check(self.repo, same, bumped)[0])
        self.assertTrue(release.check(self.repo, "0" * 40, bumped)[0])   # new branch: nothing to compare


if __name__ == "__main__":
    unittest.main()
