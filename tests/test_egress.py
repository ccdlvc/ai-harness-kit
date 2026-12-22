import contextlib
import io
import json
import os
import unittest
from unittest import mock

from helpers import TempRepoCase
from aiharness import cli, config, context, egress, experience, feature, mcp_server
from aiharness import judge as judge_mod
from aiharness.judge import kev
from aiharness.judge.kev import JudgeUnavailable
from aiharness.knowledge import scopes
from aiharness.knowledge import search as ksearch
from fakeserver import FakeServer
from test_judge import kev_routes

CONF = '+++\nid = "pricing"\nclassification = "confidential"\n+++\n# Pricing\nRefund margin rule is 12 percent.\n'


class GuardTest(TempRepoCase):
    def _log(self):
        path = self.repo / ".harness/context/log.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.is_file() else []

    def test_disallowed_classification_becomes_placeholder_and_is_logged(self):
        cfg = config.load(self.repo)
        [out] = egress.guard(self.repo, cfg, [{"id": "rag:x", "source": "rag", "title": "Pricing",
                                               "full": "margin 12%", "meta": {"classification": "confidential"}}])
        self.assertEqual(out["title"], "[withheld: confidential]")
        self.assertEqual(out["full"], "")
        self.assertEqual(out["withheld"], "confidential")
        [entry] = self._log()
        self.assertEqual((entry["kind"], entry["id"], entry["classification"]), ("withheld", "rag:x", "confidential"))
        self.assertNotIn("margin", json.dumps(entry))

    def test_unknown_classification_is_withheld(self):
        [out] = egress.guard(self.repo, config.load(self.repo),
                             [{"id": "a", "source": "rag", "full": "x", "meta": {"classification": "top-secret"}}])
        self.assertEqual(out["withheld"], "top-secret")

    def test_allowed_items_are_redacted(self):
        cfg = config.load(self.repo)
        [out] = egress.guard(self.repo, cfg, [{"id": "exp:1", "source": "experience", "summary": "token=abc123",
                                               "full": "use AKIAABCDEFGHIJKLMNOP"}])
        self.assertNotIn("abc123", out["summary"])
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", out["full"])
        self.assertNotIn("withheld", out)

    def test_sensitive_fields_and_text(self):
        cfg = {**config.load(self.repo), "compliance": {"sensitive_fields": ["nationalId"]}}
        self.assertEqual(egress.text(cfg, "nationalId: 123"), "nationalId: [REDACTED]")


class ExitPointsTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/invariants.md", "# Invariants\n- api_key=sk-live-should-not-leak-000000\n")
        company = scopes.scope_dir("company", "example-org")
        company.mkdir(parents=True)
        (company / "pricing.md").write_text(CONF)
        experience.write_record(experience.personal_dir("project"), {
            "id": "exp-refund", "type": "failure", "project": self.repo.name, "reuse_scope": "project",
            "trigger": "refund margin wrong", "root_cause": "password=hunter2 in config",
            "resolution": "rotate", "confidence": "verified", "evidence": ["commit:abc"],
            "symbols": [], "use_count": 0, "last_used": "2026-12-01"}, "")

    def test_prepare_withholds_confidential_and_redacts_experience(self):
        pack = context.prepare(self.repo, "refund margin rule", task_type="discovery")
        self.assertIn("[withheld: confidential]", pack["text"])
        self.assertNotIn("12 percent", json.dumps(pack))
        rag = next(i for i in pack["items"] if i.get("withheld"))
        self.assertIn("withheld: classification confidential", context.expand(self.repo, rag["id"]))
        exp = next(i for i in pack["items"] if i["source"] == "experience")
        self.assertNotIn("hunter2", context.expand(self.repo, exp["id"]))

    def test_prepare_keeps_allowed_rag_items(self):
        self.write("docs/refund.md", "# Refund\nRefund margin rule applies to partial cancel.\n")
        pack = context.prepare(self.repo, "refund margin rule partial cancel", task_type="discovery")
        self.assertTrue(any(i["source"] == "rag" and not i.get("withheld") for i in pack["items"]))

    def test_l0_redacts_invariants(self):
        self.assertNotIn("sk-live-should-not-leak", context.l0(self.repo))

    def test_mcp_tools_are_guarded(self):
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.repo)
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
        hits = mcp_server.call("knowledge_search", {"query": "refund margin rule", "scopes": ["company"]})
        self.assertNotIn("12 percent", json.dumps(hits))
        self.assertTrue(any(h.get("withheld") == "confidential" for h in hits))
        mem = mcp_server.call("memory_recall", {"query": "refund margin"})
        self.assertNotIn("hunter2", json.dumps(mem))



class Recorder:
    """Stand-in remote judge: records what would have left the machine."""
    name, timeout = "llm", 60.0

    def __init__(self):
        self.sent = []

    def rank(self, task, candidates):
        self.sent.append((task, candidates))
        return {"backend": "llm", "probs": {}}

    def verify(self, task, chunks):
        self.sent.append((task, chunks))
        return {"backend": "llm", "results": [{"verdict": "keep", "relevance": 0.9} for _ in chunks]}

    def evaluate(self, task, checks):
        self.sent.append((task, checks))
        return {"backend": "llm", "checks": [{"check": c, "verdict": "approve"} for c in checks]}

    def gate(self, action, intent):
        self.sent.append((action, intent))
        return {"backend": "llm", "decision": "allow"}


def _with(cfg: dict, **floors) -> dict:
    return {**cfg, "knowledge": {**cfg["knowledge"], "classification": {**cfg["knowledge"]["classification"], **floors}}}


class JudgeEgressTest(TempRepoCase):
    def test_remote_judge_receives_redacted_text(self):
        inner = Recorder()
        judge = judge_mod.Guarded(inner, config.load(self.repo), "anthropic")
        judge.gate("curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz123'", "deploy with token=s3cr3t")
        judge.evaluate("contract says password=hunter2", ["is it complete?"])
        sent = json.dumps(inner.sent)
        for secret in ("abcdefghijklmnopqrstuvwxyz123", "s3cr3t", "hunter2"):
            self.assertNotIn(secret, sent)
        judge.timeout = 5  # hooks shorten the judge timeout; it must reach the backend
        self.assertEqual(inner.timeout, 5)

    def test_remote_judge_refuses_text_its_provider_may_not_receive(self):
        cfg = {**config.load(self.repo), "egress": {"internal": ["anthropic"]}}
        inner = Recorder()
        with self.assertRaises(JudgeUnavailable):
            judge_mod.Guarded(inner, cfg, "other-vendor").evaluate("artifact text", ["q"])
        self.assertEqual(inner.sent, [])

    def _pick(self, backend, url):
        cfg = config.load(self.repo)
        os.environ["AHK_JUDGE"] = backend  # TempRepoCase.tearDown removes it
        jcfg = {**cfg["judge"], backend: {**cfg["judge"].get(backend, {}), "url": url}}
        return judge_mod.get({**cfg, "judge": jcfg})

    def test_get_wraps_only_judges_that_leave_the_machine(self):
        self.assertIsNone(getattr(self._pick("kev", "http://127.0.0.1:8009"), "provider", None))
        self.assertEqual(self._pick("kev", "http://10.1.2.3:8009").provider, "kev")
        self.assertEqual(self._pick("llm", "https://api.anthropic.com/v1/messages").provider, "anthropic")

    def test_llm_judge_on_loopback_is_still_guarded(self):  # a local gateway or tunnel may forward anywhere
        self.assertEqual(self._pick("llm", "http://127.0.0.1:4000/v1/messages").provider, "anthropic")

    def test_loopback_kev_never_goes_through_an_http_proxy(self):
        dead_proxy = {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9",
                      "NO_PROXY": "", "no_proxy": ""}
        with FakeServer(kev_routes()) as srv, mock.patch.dict(os.environ, dead_proxy):
            self.assertEqual(kev.KevJudge({"url": srv.url}, {}).rank("t", ["a", "b"])["best"], "b")

    def test_verify_skips_the_judge_when_nothing_may_be_sent_and_caps_unjudged_hits(self):
        cfg = config.load(self.repo)  # confidential may go nowhere
        inner = Recorder()
        hits = [{"id": str(i), "source": "rag", "scope": "company", "text": f"doc {i}",
                 "meta": {"classification": "confidential"}} for i in range(5)]
        with mock.patch.object(judge_mod, "get", return_value=judge_mod.Guarded(inner, cfg, "anthropic")):
            out = ksearch.verify(cfg, "q", hits)
        self.assertEqual(inner.sent, [])
        self.assertEqual(len(out), ksearch.NO_JUDGE_CAP)

    def test_verify_keeps_chunks_the_judge_may_not_receive_on_this_machine(self):
        base = config.load(self.repo)
        cfg = {**base, "egress": {**base["egress"], "confidential": ["anthropic"]}}  # model yes, judge vendor no
        inner = Recorder()
        hits = [{"id": "a", "source": "rag", "scope": "company", "text": "refund rule", "meta": {}},
                {"id": "b", "source": "rag", "scope": "company", "text": "margin 12 percent",
                 "meta": {"classification": "confidential"}}]
        with mock.patch.object(judge_mod, "get", return_value=judge_mod.Guarded(inner, cfg, "judge-vendor")):
            out = ksearch.verify(cfg, "refund", hits)
        self.assertNotIn("12 percent", json.dumps(inner.sent))
        self.assertEqual({h["id"]: h["verdict"] for h in out}, {"a": "keep", "b": "unverified"})

    def test_promote_does_not_send_a_candidate_the_judge_may_not_receive(self):
        inner = Recorder()
        guarded = judge_mod.Guarded(inner, config.load(self.repo), "anthropic")
        with mock.patch.object(judge_mod, "get", return_value=guarded):
            ok, why = experience._judge_ok(self.repo, {"id": "exp-1", "trigger": "pricing margin",
                                                       "classification": "confidential"}, "notes")
        self.assertFalse(ok)
        self.assertIn("confidential", why)
        self.assertEqual(inner.sent, [])


class TrustedClassificationTest(TempRepoCase):
    def test_document_cannot_lower_its_scope_floor(self):
        cfg = _with(config.load(self.repo), company="confidential")
        [out] = egress.guard(self.repo, cfg, [{"id": "d", "source": "rag", "scope": "company", "full": "x",
                                               "meta": {"classification": "public"}}])
        self.assertEqual(out["withheld"], "confidential")

    def test_project_config_cannot_lower_floors(self):
        self.write(".harness/harness.toml", '[knowledge.classification]\ncompany = "public"\n')
        self.assertEqual(config.load(self.repo)["knowledge"]["classification"]["company"], "internal")

    def test_scope_comes_from_the_directory_not_the_document(self):
        shared = self.tmp / "shared-kb"  # a company KB kept elsewhere and linked in
        shared.mkdir()
        (shared / "pricing.md").write_text('+++\nid = "p"\nscope = "engineering"\n+++\n# Pricing\nRefund margin rule.\n')
        company = scopes.scope_dir("company")
        company.parent.mkdir(parents=True, exist_ok=True)
        company.symlink_to(shared, target_is_directory=True)
        [hit] = ksearch.search(self.repo, config.load(self.repo), "refund margin", ["company"], engine="builtin")
        self.assertEqual(hit["scope"], "company")

    def test_empty_classification_and_unknown_scope_fail_closed(self):
        cfg = config.load(self.repo)
        empty, unknown = egress.guard(self.repo, cfg, [
            {"id": "e", "source": "rag", "scope": "company", "full": "x", "meta": {"classification": ""}},
            {"id": "u", "source": "rag", "scope": "unknown", "full": "x"}])
        self.assertEqual(empty["withheld"], "unclassified")
        self.assertEqual(unknown["withheld"], "unclassified")

    def test_repo_doc_symlinked_into_the_company_kb_gets_the_company_floor(self):
        company = scopes.scope_dir("company")
        company.mkdir(parents=True)
        (company / "plan.md").write_text("# Plan\nAcquisition margin target 40 percent.\n")
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "notes.md").symlink_to(company / "plan.md")
        cfg = _with(config.load(self.repo), company="confidential")
        kept, withheld, _ = ksearch.search_guarded(self.repo, cfg, "acquisition margin target", ["project"],
                                                engine="builtin")
        self.assertNotIn("40 percent", json.dumps(kept))
        self.assertTrue(withheld)

    def test_repo_doc_symlinked_outside_any_scope_is_withheld(self):
        outside = self.tmp / "private-notes.md"
        outside.write_text("# Notes\nPersonal salary figures.\n")
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "notes.md").symlink_to(outside)
        kept, withheld, _ = ksearch.search_guarded(self.repo, config.load(self.repo), "salary figures", ["project"],
                                                engine="builtin")
        self.assertEqual(kept, [])
        self.assertTrue(withheld)

    def test_project_settings_cannot_reach_outside_the_repo(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "secret.md").write_text("# Secret\n- Controllers stay thin.\n")
        self.write(".harness/harness.toml",
                   f'invariants_file = "../outside/secret.md"\n[knowledge]\ndocs = ["../outside", "{outside}"]\n')
        self.assertEqual(scopes.project_sources(self.repo, config.load(self.repo)), [])
        self.assertNotIn("Controllers stay thin", context.l0(self.repo))

    def test_stale_index_rows_are_skipped(self):
        rows = [{"filePath": str(self.tmp / "moved.md"), "text": "restricted margin", "score": 0.9}]
        self.assertEqual(ksearch._rows_to_hits(rows, 5), [])


class PlaceholderTest(TempRepoCase):
    def test_placeholder_id_does_not_reveal_the_source_name(self):
        [out] = egress.guard(self.repo, config.load(self.repo), [
            {"id": "rag:acme-merger-plan#0", "source": "rag", "scope": "company", "full": "x",
             "meta": {"classification": "secret"}}])
        self.assertNotIn("acme", json.dumps(out))
        self.assertIn("acme-merger-plan", (self.repo / ".harness/context/log.jsonl").read_text())  # user can look it up

    def test_placeholder_handles_cannot_confirm_a_guessed_name(self):
        item = {"id": "rag:acme-merger-plan#0", "source": "rag", "scope": "company", "full": "x",
                "meta": {"classification": "secret"}}
        cfg = config.load(self.repo)
        [first] = egress.guard(self.repo, cfg, [item])
        [second] = egress.guard(self.repo, cfg, [item])
        self.assertNotEqual(first["id"], second["id"])

    def test_guarding_twice_keeps_the_class_and_logs_once(self):
        cfg = {**config.load(self.repo), "egress": {"internal": [], "secret": []}}
        once = egress.guard(self.repo, cfg, [{"id": "s", "source": "rag", "scope": "company", "full": "x",
                                              "meta": {"classification": "secret"}}])
        [twice] = egress.guard(self.repo, cfg, once)
        self.assertEqual(twice["title"], "[withheld: secret]")
        log = (self.repo / ".harness/context/log.jsonl").read_text().splitlines()
        self.assertEqual(sum('"withheld"' in line for line in log), 1)

    def test_l0_withholds_invariants_when_rules_may_not_leave(self):
        self.write(".harness/invariants.md", "# Invariants\n- Controllers stay thin.\n")
        (self.home / "config.toml").write_text('[override.knowledge.classification]\nrules = "confidential"\n')
        text = context.l0(self.repo)
        self.assertNotIn("Controllers stay thin", text)
        self.assertIn("[withheld: confidential]", text)

    def test_cli_memory_recall_is_guarded(self):
        common = {"type": "failure", "project": self.repo.name, "reuse_scope": "project", "root_cause": "x",
                  "confidence": "verified", "evidence": ["commit:abc"], "symbols": [], "use_count": 0,
                  "last_used": "2026-12-01"}
        experience.write_record(experience.personal_dir("project"), {
            **common, "id": "exp-open", "trigger": "refund margin wrong", "resolution": "rotate password=hunter2"}, "")
        experience.write_record(experience.personal_dir("project"), {
            **common, "id": "exp-closed", "trigger": "refund margin merger codename", "resolution": "fix",
            "classification": "secret"}, "")
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["memory", "recall", "--query", "refund margin"])
        self.assertNotIn("hunter2", out.getvalue())
        self.assertNotIn("merger codename", out.getvalue())
        self.assertIn("[withheld: secret]", out.getvalue())


if __name__ == "__main__":
    unittest.main()
