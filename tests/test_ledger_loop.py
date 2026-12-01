import contextlib
import io
import json
import os
import unittest
from unittest import mock

from helpers import TempRepoCase
from aiharness import cli, config, experience, feature, mcp_server, verify
from aiharness import judge as judge_mod
from aiharness.judge import ledger
from aiharness.knowledge import search as ksearch
from test_egress import Recorder


def _cli(repo, *args):
    cwd = os.getcwd()
    os.chdir(repo)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = cli.main(list(args))
    finally:
        os.chdir(cwd)
    return code, out.getvalue()


class LedgerCompletenessTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        feature.init_feature(self.repo, "PROJ-1")
        feature.set_active(self.repo, "PROJ-1")
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.repo)
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)

    def test_mcp_judge_calls_are_recorded_with_refs_and_redaction(self):
        mcp_server.call("judge_rank", {"task": "pick an approach, token=abc123", "candidates": ["a", "b"],
                                       "refs": ["wiki:1001@v3"]})
        entry = ledger.read(self.repo)[-1]
        self.assertEqual((entry["kind"], entry["feature"], entry["stage"]), ("rank", "PROJ-1", "biz-spec"))
        self.assertEqual(entry["state"]["context_refs"], ["wiki:1001@v3"])
        self.assertNotIn("abc123", json.dumps(entry))

    def test_ledger_keeps_references_not_content(self):
        mcp_server.call("judge_gate", {"action": "curl -H 'Authorization: Bearer abcdefghijklmnop1234'",
                                       "intent": "call the API"})
        mcp_server.call("judge_verify", {"task": "refunds", "chunks": ["Refund margin rule is 12 percent"],
                                         "refs": ["wiki:1001@v3", "free text with spaces\nand lines"]})
        dump = json.dumps(ledger.read(self.repo))
        self.assertNotIn("abcdefghijklmnop1234", dump)
        self.assertNotIn("12 percent", dump)
        self.assertEqual(ledger.read(self.repo)[-1]["state"]["context_refs"], ["wiki:1001@v3"])

    def test_concurrent_appends_survive_labelling_and_ids_stay_unique(self):
        import threading
        first = ledger.record(self.repo, feature=None, stage=None, kind="rank", task="t", candidates=["a"])
        writers = [threading.Thread(target=ledger.record, args=(self.repo,),
                                    kwargs={"feature": None, "stage": None, "kind": "gate", "task": f"t{i}"})
                   for i in range(20)]
        for w in writers:
            w.start()
        for _ in range(10):
            ledger.label_outcome(self.repo, first["id"], "good", "x")
        for w in writers:
            w.join()
        entries = ledger.read(self.repo)
        self.assertEqual(len(entries), 21)
        self.assertEqual(len({e["id"] for e in entries}), 21)

    def test_cli_judge_calls_are_recorded(self):
        _cli(self.repo, "judge", "rank", "which cache", "redis", "memcached")
        self.assertEqual(ledger.read(self.repo)[-1]["kind"], "rank")

    def test_exit_check_evaluations_reference_the_artifact_revision(self):
        fdir = feature.feature_dir(self.repo, "PROJ-1")
        (fdir / "biz-spec.md").write_text("# Spec\n## Goal\nRefunds in a day.\n## Rules\nNone.\n## Scope\nCards.\n")
        feature.record(self.repo, "PROJ-1", "biz-spec", confirm=True)
        judged = [e for e in ledger.read(self.repo) if e["kind"] == "evaluate" and e["jev"]]
        self.assertTrue(any(r.split("@")[0].endswith("biz-spec.md") for r in judged[-1]["state"]["context_refs"]))


class OutcomeTest(TempRepoCase):
    def _shipping_feature(self):
        self.write(".harness/harness.toml", 'version = 1\nmode = "indie"\n' + "".join(
            f'[[stage_overrides]]\nid = "{s}"\nenabled = false\n' for s in ("story", "implementation", "review", "verification")))
        feature.init_feature(self.repo, "F1")
        rec = lambda **kw: ledger.record(self.repo, feature="F1", **kw)
        rec(stage="story", kind="evaluate", task="exit checks for story", candidates=["q"],
            result={"backend": "kev", "checks": [{"check": "q", "verdict": "reject"}]})
        rec(stage="story", kind="evaluate", task="user confirmation for story",
            human={"choice": "approve", "override": True, "reason": "confirmed by user"})
        rec(stage="implementation", kind="evaluate", task="exit checks for implementation", candidates=["q"],
            result={"backend": "kev", "checks": [{"check": "q", "verdict": "approve"}]})
        rec(stage="story", kind="gate", task="npm install x", result={"backend": "kev", "decision": "allow"})
        rec(stage="story", kind="rank", task="choose cache strategy for orders", candidates=["redis", "memory"],
            result={"backend": "kev", "best": "redis"})
        path = feature.feature_dir(self.repo, "F1") / "feature.md"
        path.write_text(path.read_text().replace("<!-- release -->", "Shipped v1 to production."))

    def test_finishing_a_feature_labels_its_decisions(self):
        self._shipping_feature()
        feature.record(self.repo, "F1", "release")
        labels = [(e["stage"], e["kind"], e["outcome"]["label"]) for e in ledger.read(self.repo)]
        self.assertEqual(labels, [("story", "evaluate", "bad"), ("story", "evaluate", "good"),
                                  ("implementation", "evaluate", "good"), ("story", "gate", "unknown"),
                                  ("story", "rank", "good")])
        self.assertTrue(ledger.read(self.repo)[0]["outcome"]["evidence"].startswith("shipped:F1@"))

    def test_a_judge_catch_that_was_fixed_is_good_not_bad(self):
        self._shipping_feature()
        ledger.record(self.repo, feature="F1", stage="implementation", kind="evaluate", task="exit checks",
                      candidates=["q"], result={"backend": "kev", "checks": [{"check": "q", "verdict": "reject"}]})
        feature.record(self.repo, "F1", "release")
        impl = [e for e in ledger.read(self.repo) if e["stage"] == "implementation"]
        self.assertEqual([e["outcome"]["label"] for e in impl], ["good", "good"])  # no override followed

    def test_finishing_survives_a_malformed_ledger_and_verify_result(self):
        self._shipping_feature()
        with ledger.path(self.repo).open("a") as f:
            f.write('{"feature": "F1", "outcome": {"label": "unknown"}}\n')
        bad = feature.feature_dir(self.repo, "F1") / "verify" / "001"
        bad.mkdir(parents=True)
        (bad / "result.json").write_text("[]")
        feature.record(self.repo, "F1", "release")
        self.assertEqual(feature.load(self.repo, "F1")["stage"], "done")

    def test_decisions_stay_with_their_repo_and_hide_reasons(self):
        self._shipping_feature()
        ledger.record(self.repo, feature="F1", stage="story", kind="decision", task="choose cache strategy",
                      human={"choice": "redis", "reason": "token=s3cr3tvalue chosen by lead"})
        feature.record(self.repo, "F1", "release")
        self.assertNotIn("s3cr3tvalue", "".join(p.read_text() for p in ledger.decisions_dir(self.repo).glob("*.md")))
        other = self.tmp / "other-repo"
        other.mkdir()
        hits = ksearch.search(other, config.load(other), "cache strategy orders", ["experience"], engine="builtin")
        self.assertEqual(hits, [])

    def test_labelled_decisions_become_experience_records(self):
        self._shipping_feature()
        feature.record(self.repo, "F1", "release")
        hits = ksearch.search(self.repo, config.load(self.repo), "cache strategy orders", ["experience"],
                              engine="builtin")
        self.assertTrue(any("redis" in h["text"] for h in hits))

    def test_manual_label_and_export(self):
        entry = ledger.record(self.repo, feature=None, stage=None, kind="rank", task="t", candidates=["a"])
        code, _ = _cli(self.repo, "ledger", "label", entry["id"], "bad", "--evidence", "incident 42")
        self.assertEqual(code, 0)
        self.assertEqual(ledger.read(self.repo)[-1]["outcome"]["label"], "bad")
        out = self.tmp / "train.jsonl"
        _cli(self.repo, "ledger", "export", "--out", str(out))
        rows = [json.loads(l) for l in out.read_text().splitlines()]
        self.assertEqual([r["id"] for r in rows], [entry["id"]])

    def test_rank_reads_similar_labelled_precedents(self):
        self._shipping_feature()
        feature.record(self.repo, "F1", "release")
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.repo)
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
        inner = Recorder()
        guarded = judge_mod.Guarded(inner, config.load(self.repo), "anthropic")
        with mock.patch.object(judge_mod, "get", return_value=guarded):
            result = mcp_server.call("judge_rank", {"task": "choose cache strategy for invoices",
                                                    "candidates": ["redis", "memory"]})
        self.assertTrue(result["precedents"])
        self.assertIn("Precedents:", inner.sent[0][0])


class ExperienceLoopTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        feature.init_feature(self.repo, "PROJ-1")
        self.fdir = feature.feature_dir(self.repo, "PROJ-1")
        (self.fdir / "evidence.json").write_text("{}")

    def _candidate(self, trigger="token rejected by gateway", **kw):
        rec = {"type": "failure", "trigger": trigger, "root_cause": "context mapping", "resolution": "validate keys",
               "evidence": ["evidence.json"], "reuse_scope": "project", **kw}
        return experience.capture(self.repo, "PROJ-1", rec).stem

    def test_merging_counts_reuse(self):
        first = self._candidate()
        experience.promote(self.repo, "PROJ-1", first, approve=True)
        second = self._candidate()
        path = experience.promote(self.repo, "PROJ-1", second, approve=True)
        meta, _ = experience.read_record(path)
        self.assertEqual(meta["use_count"], 1)

    def test_recall_prefers_reused_lessons_and_says_why(self):
        for rid, uses in (("exp-a", 0), ("exp-b", 5)):
            experience.write_record(experience.personal_dir("project"), {
                "id": rid, "type": "failure", "project": self.repo.name, "reuse_scope": "project",
                "trigger": "refund rounding wrong", "root_cause": "x", "resolution": "round half even",
                "confidence": "verified", "evidence": ["commit:abc", "verify/1"], "symbols": [], "use_count": uses,
                "last_used": "2026-11-01"}, "")
        hits = experience.recall(self.repo, "refund rounding")
        self.assertEqual(hits[0]["id"], "exp-b")
        self.assertIn("used 5×", hits[0]["summary"])
        self.assertIn("2 evidence", hits[0]["summary"])

    def test_fail_then_pass_keeps_the_fix_as_evidence(self):
        self.write("app.txt", "broken\n")
        self.write(".harness/harness.toml", '[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "grep -q fixed app.txt"\n')
        os.system(f"cd {self.repo} && git add -A >/dev/null && git commit -qm init >/dev/null")
        self.assertEqual(verify.run(self.repo, "PROJ-1")["outcome"], "fail")
        self.write("app.txt", "fixed\n")
        res = verify.run(self.repo, "PROJ-1")
        patch = feature.feature_dir(self.repo, "PROJ-1") / "verify" / "002" / "fix.patch"
        self.assertTrue(patch.is_file())
        self.assertIn("+fixed", patch.read_text())
        [cand] = (self.fdir / "experience").glob("*.md")
        self.assertIn("verify/002/fix.patch", cand.read_text())
        self.assertEqual(res["outcome"], "pass")

    def test_fix_patch_has_new_files_and_no_secrets(self):
        self.write("app.txt", "broken\n")
        self.write(".harness/harness.toml", '[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "test -f fix.txt"\n')
        os.system(f"cd {self.repo} && git add -A >/dev/null && git commit -qm init >/dev/null")
        verify.run(self.repo, "PROJ-1")
        self.write("fix.txt", "password=hunter2\n")
        verify.run(self.repo, "PROJ-1")
        patch = (feature.feature_dir(self.repo, "PROJ-1") / "verify" / "002" / "fix.patch").read_text()
        self.assertIn("fix.txt", patch)
        self.assertNotIn("hunter2", patch)

    def test_placeholder_candidates_expire_and_expired_ones_cannot_be_promoted(self):
        name = self._candidate(root_cause="fill in: why it failed")
        experience.expire_candidates(self.repo, "PROJ-1")
        with self.assertRaises(experience.ExperienceError):
            experience.promote(self.repo, "PROJ-1", name, approve=True)

    def test_recall_tolerates_odd_metadata(self):
        experience.write_record(experience.personal_dir("project"), {
            "id": "exp-odd", "type": "failure", "project": self.repo.name, "reuse_scope": "project",
            "trigger": "refund rounding wrong", "resolution": "round", "confidence": "verified",
            "evidence": ["x"], "symbols": [], "use_count": "many", "last_used": "2999-01-01"}, "")
        self.assertEqual(experience.recall(self.repo, "refund rounding")[0]["id"], "exp-odd")

    def test_batch_promote_reports_failures_and_continues(self):
        good = self._candidate("a lesson about retries")
        code, out = _cli(self.repo, "memory", "promote", "--id", "PROJ-1", "--name", "missing-one",
                         "--name", good, "--approve")
        self.assertEqual(code, 1)
        self.assertIn("missing-one", out)
        self.assertFalse((self.fdir / "experience" / f"{good}.md").exists())  # the second one still went through

    def test_candidates_without_evidence_expire_when_the_feature_finishes(self):
        name = self._candidate(evidence=[])
        experience.expire_candidates(self.repo, "PROJ-1")
        meta, _ = experience.read_record(self.fdir / "experience" / f"{name}.md")
        self.assertEqual(meta["status"], "expired")

    def test_harvest_skips_expired_candidates_and_shows_the_right_command(self):
        from aiharness.knowledge import harvest
        expired = self._candidate("old lesson without proof", evidence=[])
        experience.expire_candidates(self.repo, "PROJ-1")
        kept = self._candidate("lesson with proof")
        text = harvest.harvest(self.repo, "PROJ-1").read_text()
        self.assertNotIn(expired, text)
        self.assertIn(f"ahk memory promote --id PROJ-1 --name {kept}", text)

    def test_batch_promote(self):
        a = self._candidate("first lesson about retries")
        b = self._candidate("second lesson about caching keys")
        code, out = _cli(self.repo, "memory", "promote", "--id", "PROJ-1", "--name", a, "--name", b, "--approve")
        self.assertEqual(code, 0)
        self.assertEqual(list((self.fdir / "experience").glob("*.md")), [])

    def test_a_contradiction_becomes_an_owner_question(self):
        name = self._candidate()
        verdicts = {"backend": "kev", "checks": [
            {"check": experience.PROMOTE_CHECKS[0], "verdict": "approve"},
            {"check": experience.PROMOTE_CHECKS[1], "verdict": "approve"},
            {"check": experience.PROMOTE_CHECKS[2], "verdict": "reject"}]}
        fake = mock.Mock(evaluate=mock.Mock(return_value=verdicts), provider=None)
        with mock.patch.object(judge_mod, "get", return_value=fake):
            with self.assertRaises(experience.ExperienceError):
                experience.promote(self.repo, "PROJ-1", name)
        questions = feature.load(self.repo, "PROJ-1").get("questions", [])
        self.assertTrue(any("contradicts official" in q["text"] for q in questions))


if __name__ == "__main__":
    unittest.main()
