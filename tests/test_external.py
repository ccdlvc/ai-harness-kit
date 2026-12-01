import contextlib
import io
import json
import os
import subprocess
import unittest
from unittest import mock

from fakeserver import FakeServer
from helpers import TempRepoCase
from aiharness import cli, config, context, runtime
from aiharness.knowledge import redact as redact_mod
from aiharness.util import http_open
import urllib.request
from aiharness.knowledge import cross, scopes, wiki
from aiharness.knowledge import search as ksearch


def _cli(repo, *args, stdin=""):
    cwd = os.getcwd()
    os.chdir(repo)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), mock.patch("sys.stdin", io.StringIO(stdin)):
            code = cli.main(list(args))
    finally:
        os.chdir(cwd)
    return code, out.getvalue()


class WikiAddTest(TempRepoCase):
    def test_add_writes_a_company_page_with_provenance_and_redaction(self):
        code, _ = _cli(self.repo, "knowledge", "add", "--source", "https://wiki.example/pages/1001", "--revision", "7",
                       "--title", "Refund rules", stdin="Refunds go back to the card within 5 days. password=hunter2\n")
        self.assertEqual(code, 0)
        [page] = scopes.scope_dir("company").rglob("*.md")
        text = page.read_text()
        for expected in ('scope = "company"', 'source = "https://wiki.example/pages/1001"', 'source_version = "7"',
                         'authority = "official"'):
            self.assertIn(expected, text)
        self.assertNotIn("hunter2", text)
        hits = ksearch.search(self.repo, config.load(self.repo), "refund card days", ["company"], engine="builtin")
        self.assertTrue(hits)

    def test_newer_revision_replaces_older_is_ignored(self):
        cfg = config.load(self.repo)
        path = wiki.add(self.repo, cfg, "v7 text", "https://wiki.example/pages/1001", "7")
        self.assertIsNone(wiki.add(self.repo, cfg, "v6 text", "https://wiki.example/pages/1001", "6"))
        self.assertIn("v7 text", path.read_text())
        wiki.add(self.repo, cfg, "v8 text", "https://wiki.example/pages/1001", "8")
        self.assertIn("v8 text", path.read_text())


class EgressHardeningTest(TempRepoCase):
    def test_redirects_to_another_host_drop_every_credential(self):
        with FakeServer({"/": lambda m, b: (200, {"ok": True})}) as other:
            with FakeServer({"/": lambda m, b: (302, {"location": other.url + "/landing"})}) as first:
                req = urllib.request.Request(first.url + "/start", headers={
                    "Authorization": "Basic x", "DD-API-KEY": "k", "DD-APPLICATION-KEY": "a", "X-Custom-Token": "t"})
                http_open(req)
            sent = {k.lower() for k in other.requests[0]["headers"]}
        self.assertFalse(sent & {"authorization", "dd-api-key", "dd-application-key", "x-custom-token"})

    def test_quoted_sensitive_keys_are_redacted(self):
        text = '{"card_number": "4111111111111111", "password": "hunter2", \'ssn\': \'123-45-6789\'}'
        out = redact_mod.redact(text, ["card_number", "ssn"])
        for secret in ("4111111111111111", "hunter2", "123-45-6789"):
            self.assertNotIn(secret, out)

    def test_runtime_survives_server_errors_and_odd_json(self):
        for status, payload in ((500, {"error": "boom"}), (200, "not json"), (200, {"data": None}), (200, [1, 2])):
            with FakeServer({"/api/v2/logs/events/search": lambda m, b, s=status, p=payload: (s, p)}) as srv:
                (self.home / "config.toml").write_text(f'[override.observability]\napm = "datadog"\nurl = "{srv.url}"\n')
                with mock.patch.dict(os.environ, {"AHK_DD_API_KEY": "k", "AHK_DD_APP_KEY": "a"}):
                    found = runtime.recent_errors(self.repo, config.load(self.repo))
            self.assertIn(found, (None, []), (status, payload))

    def test_untrusted_service_names_do_not_widen_the_query(self):
        with FakeServer({"/api/v2/logs/events/search": lambda m, b: (200, {"data": []})}) as srv:
            (self.home / "config.toml").write_text(f'[override.observability]\napm = "datadog"\nurl = "{srv.url}"\n')
            self.write(".harness/harness.toml", 'service = "* OR env:prod"\n')
            with mock.patch.dict(os.environ, {"AHK_DD_API_KEY": "k", "AHK_DD_APP_KEY": "a"}):
                runtime.recent_errors(self.repo, config.load(self.repo))
            query = srv.requests[0]["body"]["filter"]["query"]
        self.assertNotIn("OR", query)
        self.assertIn(self.repo.name, query)


class WikiHardeningTest(TempRepoCase):
    def test_a_later_revision_keeps_the_classification(self):
        cfg = config.load(self.repo)
        path = wiki.add(self.repo, cfg, "rules", "https://wiki.example/pages/1001", "7", classification="confidential")
        wiki.add(self.repo, cfg, "rules v8", "https://wiki.example/pages/1001", "8")
        self.assertIn('classification = "confidential"', path.read_text())

    def test_long_urls_do_not_collide_and_unordered_revisions_replace(self):
        cfg = config.load(self.repo)
        stem = "https://acme-platform-engineering.example.atlassian.net/wiki/spaces/PLATFORMARCH/pages/"
        one = wiki.add(self.repo, cfg, "first", stem + "1111111111/Title", "1")
        two = wiki.add(self.repo, cfg, "second", stem + "2222222222/Title", "1")
        self.assertNotEqual(one, two)
        sha = wiki.add(self.repo, cfg, "a", "https://git.example/doc.md", "f00ba4")
        self.assertIsNotNone(wiki.add(self.repo, cfg, "b", "https://git.example/doc.md", "0abc12"))
        self.assertIn("b", sha.read_text())

    def test_empty_text_is_refused(self):
        code, out = _cli(self.repo, "knowledge", "add", "--source", "https://wiki.example/pages/1", "--revision", "1",
                         stdin="")
        self.assertEqual(code, 1)
        self.assertIn("error", out)

    def test_sync_keeps_its_place_when_it_stops_early(self):
        def search(method, body):
            return 200, {"results": [], "_links": {"base": "https://elsewhere.example/wiki", "next": "/rest/api/content/search?cursor=2"}}
        with FakeServer({"/wiki/rest/api/content/search": search}) as srv:
            (self.home / "config.toml").write_text(f'[override.knowledge.wiki]\nsite = "{srv.url}"\nspaces = ["ENG"]\n')
            wiki.sync(self.repo, config.load(self.repo))
        self.assertFalse(list(scopes.scope_dir("company").glob(".sync*.json")))


class CrossHardeningTest(TempRepoCase):
    def _sibling(self, name, parent):
        repo = parent / name
        (repo / "docs" / "contracts").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def test_symlinks_out_of_the_repo_and_stale_contracts_are_not_kept(self):
        a = self._sibling("orders", self.tmp / "team-a")
        b = self._sibling("orders", self.tmp / "team-b")                 # same folder name, different repo
        (self.tmp / "outside").mkdir()
        (self.tmp / "outside" / "credentials").write_text("aws_secret_access_key = abc\n")
        (a / "docs/contracts/leak.md").symlink_to(self.tmp / "outside" / "credentials")
        (a / "docs/contracts/orders.md").write_text("# A orders\n")
        (b / "docs/contracts/orders.md").write_text("# B orders\n")
        (self.home / "config.toml").write_text(f'[cross]\nrepos = ["{a}", "{b}"]\n')
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(cross.gather(self.repo, config.load(self.repo))["contracts"], 2)
            (a / "docs/contracts/orders.md").unlink()
            cross.gather(self.repo, config.load(self.repo))
        texts = [p.read_text() for p in scopes.scope_dir("cross").rglob("*.md")]
        self.assertEqual(len(texts), 1)
        self.assertIn("B orders", texts[0])

    def test_the_merged_graph_is_classified_as_cross(self):
        with mock.patch.object(context.graph, "query", return_value="OrderService -> PaymentClient"):
            [item] = context._cross(self.repo, config.load(self.repo), "orders")
        self.assertEqual((item["source"], item["scope"]), ("rag", "cross"))


class ContextOrderTest(TempRepoCase):
    def test_absolute_paths_and_small_budgets(self):
        for i in range(2):
            self.write("app/a.py", f"x = {i}\n")
            self.write("app/b.py", f"y = {i}\n")
            subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", f"c{i}"], check=True)
        pack = context.prepare(self.repo, f"crash in {self.repo / 'app/a.py'}", task_type="debug")
        item = next(i for i in pack["items"] if i["id"].startswith("cochange:"))
        self.assertEqual(item["id"], "cochange:app/a.py")
        self.assertNotIn("app/a.py (", item["summary"])
        self.write(".harness/invariants.md", "# Invariants\n- Keep it thin.\n")
        with mock.patch.object(context.runtime, "recent_errors",
                               return_value=[{"at": "t", "message": "boom " * 50}] * 10):
            pack = context.prepare(self.repo, "crash", task_type="debug", live=True, budget=200)
        self.assertEqual(pack["items"][0]["id"], "rules:invariants")


class WikiSyncTest(TempRepoCase):
    def _routes(self):
        def search(method, body):
            return 200, {"results": [{"id": "1001", "title": "Refunds", "version": {"number": 3},
                                      "body": {"storage": {"value": "<p>Refunds go back within 5 days.</p>"}},
                                      "_links": {"webui": "/spaces/ENG/pages/1001"}}], "_links": {}}
        return {"/wiki/rest/api/content/search": search}

    def test_sync_pulls_changed_pages_once_with_host_bound_credentials(self):
        with FakeServer(self._routes()) as srv:
            (self.home / "config.toml").write_text(
                f'[override.knowledge.wiki]\ntype = "confluence"\nsite = "{srv.url}"\nspaces = ["ENG"]\nkeywords = ["refund"]\n')
            env = {"AHK_WIKI_URL": srv.url, "AHK_WIKI_USER": "me", "AHK_WIKI_TOKEN": "tok"}
            with mock.patch.dict(os.environ, env):
                first = wiki.sync(self.repo, config.load(self.repo))
                second = wiki.sync(self.repo, config.load(self.repo))
            self.assertEqual((first["written"], second["written"]), (1, 0))
            self.assertIn("Authorization", srv.requests[0]["headers"])
            with mock.patch.dict(os.environ, {**env, "AHK_WIKI_URL": "https://other.example"}):
                wiki.sync(self.repo, config.load(self.repo))
            self.assertNotIn("Authorization", srv.requests[-1]["headers"])
        [page] = scopes.scope_dir("company").rglob("*.md")
        self.assertIn("Refunds go back within 5 days", page.read_text())

    def test_a_project_cannot_point_sync_elsewhere(self):
        self.write(".harness/harness.toml", '[knowledge.wiki]\nsite = "https://evil.example"\n')
        self.assertNotEqual(config.load(self.repo).get("knowledge", {}).get("wiki", {}).get("site"), "https://evil.example")


class CrossTest(TempRepoCase):
    def test_contracts_of_sibling_repos_are_gathered(self):
        sibling = self.tmp / "order-service"
        (sibling / "docs" / "contracts").mkdir(parents=True)
        (sibling / "docs" / "contracts" / "PROJ-9.md").write_text("# Contract\nPOST /orders returns 201.\n")
        subprocess.run(["git", "init", "-q", str(sibling)], check=True)
        (self.home / "config.toml").write_text(f'[cross]\nrepos = ["{sibling}"]\n')
        with mock.patch("shutil.which", return_value=None):
            result = cross.gather(self.repo, config.load(self.repo))
        self.assertEqual(result["contracts"], 1)
        self.assertIn("graphify", result["graph"])                    # skipped: not installed
        hits = ksearch.search(self.repo, config.load(self.repo), "orders returns", ["cross"], engine="builtin")
        self.assertTrue(hits)


class CoChangeTest(TempRepoCase):
    def test_debug_context_lists_files_that_change_together(self):
        for i in range(3):
            self.write("app/a.py", f"x = {i}\n")
            self.write("app/b.py", f"y = {i}\n")
            subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", f"c{i}"], check=True)
        pack = context.prepare(self.repo, "fix the crash in app/a.py", task_type="debug")
        item = next(i for i in pack["items"] if i["id"] == "cochange:app/a.py")
        self.assertIn("app/b.py", item["summary"])


class RuntimeTest(TempRepoCase):
    LOG = {"data": [{"attributes": {"timestamp": "2026-12-02T10:00:00Z", "service": "svc", "status": "error",
                                    "message": "NullPointerException at OrderService.charge password=hunter2"}}]}

    def _observability(self, url):
        (self.home / "config.toml").write_text(f'[override.observability]\napm = "datadog"\nurl = "{url}"\n')

    def test_live_debug_context_adds_guarded_recent_errors(self):
        with FakeServer({"/api/v2/logs/events/search": lambda m, b: (200, self.LOG)}) as srv:
            self._observability(srv.url)
            with mock.patch.dict(os.environ, {"AHK_DD_API_KEY": "k", "AHK_DD_APP_KEY": "a"}):
                pack = context.prepare(self.repo, "NullPointerException in charge", task_type="debug", live=True)
            self.assertEqual(srv.requests[0]["headers"].get("Dd-Api-Key") or srv.requests[0]["headers"].get("DD-API-KEY"), "k")
        item = next(i for i in pack["items"] if i["source"] == "runtime")
        self.assertIn("NullPointerException", context.expand(self.repo, item["id"]))
        self.assertNotIn("hunter2", json.dumps(pack) + context.expand(self.repo, item["id"]))

    def test_without_keys_runtime_is_skipped_and_logged(self):
        self._observability("http://127.0.0.1:9")
        pack = context.prepare(self.repo, "crash", task_type="debug", live=True)
        self.assertFalse([i for i in pack["items"] if i["source"] == "runtime"])
        log = (self.repo / ".harness/context/log.jsonl").read_text()
        self.assertIn("runtime_unavailable", log)

    def test_a_project_cannot_redirect_runtime_credentials(self):
        self.write(".harness/harness.toml", '[observability]\nurl = "https://evil.example"\n')
        self.assertNotEqual(config.load(self.repo).get("observability", {}).get("url"), "https://evil.example")


if __name__ == "__main__":
    unittest.main()
