import json
import os
import shutil
import unittest

from fakeserver import FakeServer
from helpers import TempRepoCase
from aiharness import config, feature, graph
from aiharness.knowledge import frontmatter, harvest, publish, redact, scopes, search

DOC = """+++
id = "order-payment-flow"
scope = "company"
status = "active"
authority = "official"
classification = "internal"
last_synced_at = 2026-11-30
+++
# Payment flow
Orders are paid by card. Refunds go back to the card within 5 days.
## Guarantee
A guarantee holds the room until 18:00.
"""


class SlugifyTest(unittest.TestCase):
    def test_strips_accents_instead_of_dropping_letters(self):
        from aiharness.util import slugify
        self.assertEqual(slugify("R1/R2 cùng một deploy (Q8)"), "r1-r2-cung-mot-deploy-q8")
        self.assertEqual(slugify("Đường đi"), "duong-di")
        self.assertEqual(slugify("Ça déjà"), "ca-deja")

    def test_limit_and_fallback(self):
        from aiharness.util import slugify
        self.assertEqual(slugify("a" * 60, 40), "a" * 40)
        self.assertEqual(slugify("日本語", fallback="item"), "item")


class FrontmatterEscapeTest(unittest.TestCase):
    def test_multiline_and_control_chars_roundtrip(self):
        meta = {"id": "x", "root_cause": 'line one\nline "two"\t\x01 done'}
        self.assertEqual(frontmatter.parse(frontmatter.dump(meta, "b"))[0]["root_cause"], meta["root_cause"])


class FrontmatterTest(unittest.TestCase):
    def test_roundtrip_toml(self):
        meta, body = frontmatter.parse(DOC)
        self.assertEqual(meta["id"], "order-payment-flow")
        self.assertTrue(body.startswith("# Payment flow"))
        meta2, body2 = frontmatter.parse(frontmatter.dump(meta, body))
        self.assertEqual(meta2["status"], "active")
        self.assertEqual(body2, body)

    def test_yaml_and_plain(self):
        meta, _ = frontmatter.parse("---\nstatus: deprecated\nservices: [a, b]\n---\nx")
        self.assertEqual(meta["status"], "deprecated")
        self.assertEqual(frontmatter.parse("plain")[0], {})


class SearchTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        company = scopes.scope_dir("company", "example-org")
        company.mkdir(parents=True)
        (company / "payment.md").write_text(DOC)
        (company / "old.md").write_text(DOC.replace('status = "active"', 'status = "deprecated"').replace(
            "order-payment-flow", "old-flow"))
        (company / "secret.md").write_text(DOC.replace('"internal"', '"confidential"').replace(
            "order-payment-flow", "secret-flow"))
        self.write("docs/arch.md", "# Architecture\nThe order service calls the payment service over HTTP.\n")

    def test_builtin_search_filters_status_and_egress(self):
        cfg = config.load(self.repo)
        hits = search.search(self.repo, cfg, "refund card guarantee", ["company"], top=5, engine="builtin")
        ids = {h["meta"].get("id") for h in hits}
        self.assertIn("order-payment-flow", ids)
        self.assertNotIn("old-flow", ids)        # deprecated dropped
        kept, withheld, _ = search.search_guarded(self.repo, cfg, "refund card guarantee", ["company"], top=5,
                                               engine="builtin")
        self.assertNotIn("secret-flow", {h["meta"].get("id") for h in kept})
        self.assertEqual({w["withheld"] for w in withheld}, {"confidential"})  # not allowed to the provider

    def test_project_scope_reads_repo_docs(self):
        hits = search.search(self.repo, config.load(self.repo), "payment service HTTP", ["project"],
                             top=3, engine="builtin")
        self.assertTrue(hits and hits[0]["path"].endswith("arch.md"))

    def test_verify_with_none_judge_caps_and_marks_unverified(self):
        hits = [{"text": f"t{i}", "id": str(i)} for i in range(6)]
        kept = search.verify(config.load(self.repo), "task", hits)
        self.assertEqual(len(kept), 3)
        self.assertTrue(all(h["verdict"] == "unverified" for h in kept))


class RedactTest(unittest.TestCase):
    def test_secrets_and_fields(self):
        text = "password=hunter2\nAKIAABCDEFGHIJKLMNOP\nuser email a.b@example.com\nnationalId: 123456\n"
        out = redact.redact(text, ["nationalId"])
        self.assertNotIn("hunter2", out)
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", out)
        self.assertNotIn("a.b@example.com", out)
        self.assertNotIn("123456", out)


class HarvestTest(TempRepoCase):
    def test_harvest_lists_items_and_writes_project_docs(self):
        feature.init_feature(self.repo, "PROJ-1")
        fdir = feature.feature_dir(self.repo, "PROJ-1")
        (fdir / "technical-solution.md").write_text("# TS\n## Options\nA or B\n## Decision\nB because simpler\n")
        (fdir / "contract.md").write_text("# C\n## Interfaces\nPOST /receipts\n")
        state = feature.load(self.repo, "PROJ-1")
        for sid in ("technical-solution", "contract"):
            state["stages"][sid]["status"] = "recorded"
        feature.save(self.repo, state)
        feature.add_question(self.repo, "PROJ-1", "Refund rule undocumented", owner="product", affects=[])
        delta = harvest.harvest(self.repo, "PROJ-1")
        text = delta.read_text()
        self.assertIn("[project] docs/adr/", text)
        self.assertIn("[project] docs/contracts/PROJ-1.md", text)
        self.assertIn("[question] Q1", text)
        self.assertTrue(list((self.repo / "docs" / "adr").glob("*-proj-1*.md")))
        # second run does not duplicate the ADR
        harvest.harvest(self.repo, "PROJ-1")
        self.assertEqual(len(list((self.repo / "docs" / "adr").glob("*.md"))), 1)
        for name in ("docs/adr", "docs/contracts"):  # a linked folder: nothing is written outside the repository
            shutil.rmtree(self.repo / name)
            (self.tmp / "outside").mkdir(exist_ok=True)
            (self.repo / name).symlink_to(self.tmp / "outside")
            with self.subTest(name), self.assertRaises(ValueError):
                harvest.harvest(self.repo, "PROJ-1")
            self.assertEqual(list((self.tmp / "outside").iterdir()), [])
            (self.repo / name).unlink()
            harvest.harvest(self.repo, "PROJ-1")

    def test_adr_is_named_after_the_feature_not_its_first_decision_bullet(self):
        feature.init_feature(self.repo, "PROJ-2", title="Receipt refunds")
        fdir = feature.feature_dir(self.repo, "PROJ-2")
        (fdir / "technical-solution.md").write_text("# TS\n## Decision\n- Ship R1 and R2 together.\n- Rule table.\n")
        state = feature.load(self.repo, "PROJ-2")
        state["stages"]["technical-solution"]["status"] = "recorded"
        feature.save(self.repo, state)
        harvest.harvest(self.repo, "PROJ-2")
        [adr] = (self.repo / "docs" / "adr").glob("*-proj-2-*.md")
        self.assertTrue(adr.name.endswith("-proj-2-receipt-refunds.md"), adr.name)
        self.assertTrue(adr.read_text().startswith("# ADR: Receipt refunds\n"))


class PublishTest(TempRepoCase):
    def test_publish_creates_then_updates_child_page(self):
        pages = {}

        def content(method, body):
            if method == "GET":
                return 200, {"id": "500", "space": {"key": "~me"}, "version": {"number": 1}}
            if method == "POST":
                pages["id"] = "900"
                pages["title"] = body["title"]
                return 200, {"id": "900", "version": {"number": 1}}
            return 200, {"id": "900", "version": {"number": body["version"]["number"]}}

        def labels(method, body):
            return 200, {}

        def page(method, body):
            if method == "GET":
                # a wiki may store a title without its extra spaces
                return 200, {"id": "900", "title": " ".join(pages["title"].split()), "ancestors": [{"id": "1"}, {"id": "500"}]}
            return content(method, body)

        def runbook(method, body):
            return 200, {"id": "777", "title": pages["title"] if pages.get("same title") else "Runbook",
                         "ancestors": [{"id": "1"}] if pages.get("same title") else [{"id": "500"}]}

        with FakeServer({"/wiki/rest/api/content/900/label": labels, "/wiki/rest/api/content/900": page,
                         "/wiki/rest/api/content/777": runbook, "/wiki/rest/api/content": content}) as srv:
            os.environ.update(AHK_WIKI_USER="u", AHK_WIKI_TOKEN="t", AHK_WIKI_URL=srv.url)
            (self.home / "config.toml").write_text(
                f'[override.knowledge.publish]\nparent_page = "{srv.url}/wiki/spaces/~me/pages/500/Proposals"\n')
            feature.init_feature(self.repo, "PROJ-1")
            item = {"topic": "Refund  rule ", "body": "Refunds in 5 days. password=x"}
            first = publish.publish(self.repo, "PROJ-1", [item])
            self.assertEqual(first[0]["page_id"], "900")
            self.assertTrue(pages["title"].startswith("[harness] PROJ-1"))
            posted = [r for r in srv.requests if r["method"] == "POST" and r["path"] == "/wiki/rest/api/content"]
            self.assertNotIn("password=x", json.dumps(posted[0]["body"]))
            second = publish.publish(self.repo, "PROJ-1", [item])
            self.assertEqual(second[0]["action"], "updated")
            known = feature.feature_dir(self.repo, "PROJ-1") / "harvest" / "pages.json"
            for page_id, same_title in (("777", False), ("777", True), ("900/../777", False)):
                pages["same title"] = same_title  # a clone can bring pages.json along and name another page in it
                known.write_text(json.dumps({pages["title"]: {"id": page_id, "version": 1}}))
                sent = len([r for r in srv.requests if r["method"] == "PUT"])
                with self.subTest(page_id, same_title=same_title), self.assertRaises(publish.PublishError):
                    publish.publish(self.repo, "PROJ-1", [item])
                self.assertEqual(len([r for r in srv.requests if r["method"] == "PUT"]), sent)


class GraphTest(TempRepoCase):
    def test_symbol_exists_from_graph_json(self):
        self.write("graphify-out/graph.json", json.dumps({"nodes": [{"id": "a", "label": "OrderService"}], "links": []}))
        self.assertTrue(graph.symbol_exists(self.repo, "OrderService.charge"))
        self.assertFalse(graph.symbol_exists(self.repo, "Ghost"))
        self.assertIsNone(graph.symbol_exists(self.tmp, "X"))  # no graph → unknown


if __name__ == "__main__":
    unittest.main()
