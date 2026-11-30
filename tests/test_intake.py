import os
import unittest

from fakeserver import FakeServer
from helpers import TempRepoCase
from aiharness import feature, intake


class AdapterDetectionTest(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(intake.detect("https://x.atlassian.net/browse/PROJ-1"), "jira")
        self.assertEqual(intake.detect("https://x.atlassian.net/wiki/spaces/ENG/pages/1001/Title"), "confluence")
        self.assertEqual(intake.detect("https://github.com/o/r/issues/7"), "github")
        self.assertEqual(intake.detect("https://example.com/spec"), "url")
        self.assertEqual(intake.detect("docs/spec.md"), "file")

    def test_html_to_text(self):
        self.assertEqual(intake.html_to_text("<h1>T</h1><p>a&amp;b</p><ul><li>x</li></ul>").split(),
                         ["#", "T", "a&b", "-", "x"])


class IntakeFlowTest(TempRepoCase):
    def test_file_source_snapshots_and_skeleton(self):
        self.write("docs/spec.md", "Goal: receipts\n")
        feature.init_feature(self.repo, "PROJ-1")
        entries = intake.add_sources(self.repo, "PROJ-1", ["biz-spec=docs/spec.md"])
        self.assertEqual(entries[0]["adapter"], "file")
        snap = self.repo / entries[0]["snapshot"]
        self.assertIn("Goal: receipts", snap.read_text())
        self.assertTrue((feature.feature_dir(self.repo, "PROJ-1") / "biz-spec.md").exists())

    def test_jira_and_confluence_with_refresh_marks_stale(self):
        page = {"version": 3}
        issue = {"updated": "2026-11-30T10:00:00.000+0000"}

        def jira(method, body):
            return 200, {"key": "PROJ-1", "fields": {"summary": "Receipts", "issuetype": {"name": "Story"},
                         "description": "- AC-1: mail sent", "updated": issue["updated"]}}

        def conf(method, body):
            return 200, {"title": "Receipt rules", "version": {"number": page["version"]},
                         "body": {"storage": {"value": f"<p>Rule v{page['version']}</p>"}}}

        with FakeServer({"/rest/api/2/issue/": jira, "/wiki/rest/api/content/": conf}) as srv:
            os.environ.update(HARNESS_TRACKER_USER="u", HARNESS_TRACKER_TOKEN="t", HARNESS_TRACKER_URL=srv.url,
                              HARNESS_WIKI_USER="u", HARNESS_WIKI_TOKEN="t", HARNESS_WIKI_URL=srv.url)
            feature.init_feature(self.repo, "PROJ-1")
            entries = intake.add_sources(self.repo, "PROJ-1", [
                f"{srv.url}/wiki/spaces/ENG/pages/1001/Rules", f"{srv.url}/browse/PROJ-1"])
            self.assertEqual([e["stage"] for e in entries], ["biz-spec", "story"])
            self.assertEqual(entries[0]["revision"], "3")
            self.assertIn("Basic ", srv.requests[0]["headers"].get("Authorization", ""))
            # record biz-spec pinned to its snapshot, then the page changes upstream
            fdir = feature.feature_dir(self.repo, "PROJ-1")
            (fdir / "biz-spec.md").write_text("# B\n## Goal\ng\n## Rules\nr\n## Scope\ns\n")
            feature.record(self.repo, "PROJ-1", "biz-spec", confirm=True)
            page["version"] = 4
            changed = intake.refresh(self.repo, "PROJ-1")
            self.assertEqual(changed, ["biz-spec"])
            self.assertEqual(feature.load(self.repo, "PROJ-1")["stages"]["biz-spec"]["status"], "stale")

    def test_credentials_never_sent_to_other_hosts(self):
        def jira(method, body):
            return 200, {"fields": {"summary": "x", "updated": "1"}}
        with FakeServer({"/rest/api/2/issue/": jira}) as srv:
            os.environ.update(HARNESS_TRACKER_USER="u", HARNESS_TRACKER_TOKEN="secret",
                              HARNESS_TRACKER_URL="https://tracker.example.com")
            feature.init_feature(self.repo, "PROJ-1")
            intake.add_sources(self.repo, "PROJ-1", [f"{srv.url}/browse/PROJ-1"])
            self.assertNotIn("Authorization", srv.requests[0]["headers"])

    def test_file_source_must_stay_inside_repo(self):
        (self.tmp / "outside.md").write_text("secret")
        feature.init_feature(self.repo, "PROJ-1")
        with self.assertRaises(intake.IntakeError):
            intake.add_sources(self.repo, "PROJ-1", ["../outside.md"])

    def test_paste(self):
        feature.init_feature(self.repo, "PROJ-1")
        entry = intake.add_paste(self.repo, "PROJ-1", "story", "- AC-1: pasted")
        self.assertEqual(entry["adapter"], "paste")

    def test_fetch_error_suggests_paste(self):
        feature.init_feature(self.repo, "PROJ-1")
        with self.assertRaises(intake.IntakeError) as ctx:
            intake.add_sources(self.repo, "PROJ-1", ["http://127.0.0.1:9/browse/PROJ-9"])
        self.assertIn("--paste", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
