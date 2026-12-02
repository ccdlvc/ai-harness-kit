"""Proof over claims, part 1: signed evidence and the claims check (docs/superpowers/specs/2026-12-02-proof-over-claims-design.md)."""
import json
import os
import stat
import subprocess

from helpers import TempRepoCase
from aiharness import checks, claims, config, evidence, feature, hooks, review, verify
from aiharness.util import worktree_digest

APP = "def add(a, b):\n    return a + b\n\n\ndef refund(amount, fee):\n    if amount < fee:\n        return 0\n    return amount - fee\n"


class ProofCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/harness.toml", 'version = 1\n[verify]\nsuites = ["unit"]\n[verify.commands]\nunit = "true"\n')
        self.write("README.md", "# service\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        feature.init_feature(self.repo, "F1")
        self.fdir = feature.feature_dir(self.repo, "F1")
        self.write("src/app.py", APP)                                     # the feature's change (untracked)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)


class EvidenceTest(ProofCase):
    def test_signed_records_are_fresh_until_the_code_changes(self):
        evidence.write(self.repo, "F1", "redgreen", {"red": "fail", "green": "pass"})
        record, why = evidence.latest(self.repo, "F1", "redgreen")
        self.assertEqual((record["red"], why), ("fail", ""))
        key = self.home / "keys" / "evidence.key"
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.write("src/app.py", APP + "# changed\n")                     # an untracked file changes
        record, why = evidence.latest(self.repo, "F1", "redgreen")
        self.assertIn("changed", why)

    def test_hand_written_or_edited_records_prove_nothing(self):
        path = evidence.write(self.repo, "F1", "redgreen", {"red": "fail", "green": "pass"})
        data = json.loads(path.read_text())
        path.write_text(json.dumps({**data, "red": "pass"}))
        forged = path.parent / "99999999-forged.json"
        forged.write_text(json.dumps({"kind": "redgreen", "red": "fail", "green": "pass",
                                      "worktree": worktree_digest(self.repo)}))
        record, why = evidence.latest(self.repo, "F1", "redgreen")
        self.assertIsNone(record)
        self.assertIn("no signed", why)

    def test_untracked_content_is_part_of_the_worktree_digest(self):
        before = worktree_digest(self.repo)
        self.write("src/app.py", APP + "x = 1\n")
        self.assertNotEqual(before, worktree_digest(self.repo))

    def test_verify_signs_and_the_gate_rejects_an_edited_result(self):
        verify.run(self.repo, "F1")
        ctx = {"feature_dir": self.fdir, "repo": self.repo}
        self.assertTrue(checks.run("verification_passed", ctx)[0])
        [result] = list((self.fdir / "verify").glob("*/result.json"))
        data = json.loads(result.read_text())
        result.write_text(json.dumps({**data, "partial": False, "note": "edited"}))
        ok, why = checks.run("verification_passed", ctx)
        self.assertFalse(ok)
        self.assertIn("signed", why)

    def test_agents_cannot_write_evidence_or_verification_results(self):
        cfg = config.load(self.repo)
        for rel in (".harness/features/F1/evidence/redgreen/1.json", ".harness/features/F1/verify/r/result.json"):
            payload = {"tool_name": "Write", "tool_input": {"file_path": str(self.repo / rel)}}
            decision = hooks.pre_tool(self.repo, cfg, payload)
            self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny", rel)


class VerdictClaimsTest(ProofCase):
    def verdict(self, data):
        path = self.fdir / "review" / "code-reviewer.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data))

    def quote(self, line, text):
        return {"file": "src/app.py", "line": line, "quote": text}

    def test_a_verdict_citing_what_does_not_exist_is_unverified(self):
        self.verdict({"verdict": "changes_requested", "findings": [
            {"severity": "major", "file": "src/missing.py", "line": 3, "problem": "x"},
            {"severity": "major", "file": "src/app.py", "line": 400, "problem": "y"}]})
        problems = claims.verdict_problems(self.repo, "F1", "code-reviewer")
        self.assertTrue(any("src/missing.py" in p for p in problems))
        self.assertTrue(any("400" in p for p in problems))

    def test_an_approval_must_quote_what_it_read(self):
        self.verdict({"verdict": "approve", "findings": [], "evidence": [self.quote(6, "if amount < fee: return 99")]})
        problems = claims.verdict_problems(self.repo, "F1", "code-reviewer")
        self.assertTrue(any("not found" in p for p in problems))
        ok, why = checks.run("all_active_reviewers_approve", {"repo": self.repo, "feature_dir": self.fdir})
        self.assertFalse(ok)
        self.assertIn("unverified", why)
        self.verdict({"verdict": "approve", "findings": [], "evidence": [self.quote(6, "if amount < fee:")]})
        self.assertEqual(claims.verdict_problems(self.repo, "F1", "code-reviewer"), [])
        self.assertTrue(checks.run("all_active_reviewers_approve", {"repo": self.repo, "feature_dir": self.fdir})[0])

    def test_quotes_must_come_from_the_change_and_be_substantial(self):
        self.verdict({"verdict": "approve", "findings": [], "evidence": [
            {"file": "README.md", "line": 1, "quote": "# service"}, self.quote(2, "return")]})
        problems = " ".join(claims.verdict_problems(self.repo, "F1", "code-reviewer"))
        self.assertIn("did not change", problems)
        self.assertIn("too short", problems)

    def test_a_hand_written_user_decision_is_not_trusted(self):
        self.verdict({"verdict": "approve", "decided_by": "user", "findings": []})
        self.assertTrue(any("signed" in p for p in claims.verdict_problems(self.repo, "F1", "code-reviewer")))


class CitationsTest(ProofCase):
    def check(self, text):
        return checks.run("citations_resolve", {"repo": self.repo, "feature_dir": self.fdir, "text": text})

    def test_cited_paths_and_lines_must_exist(self):
        ok, why = self.check("Change `src/app.py:6` and `src/billing/fees.py`.\nSee https://x.io/a/b.py\n")
        self.assertFalse(ok)
        self.assertIn("src/billing/fees.py", why)
        ok, why = self.check("Broken: `src/app.py:99`\n")
        self.assertFalse(ok)
        self.assertIn("99", why)

    def test_new_and_external_paths_are_marked(self):
        text = ("- `src/billing/fees.py` (new)\n- `other-repo/lib/x.py` (external)\n- `src/app.py:5-8`\n"
                "- generic `settings.json` mention\n")
        self.assertEqual(self.check(text), (True, "every cited path resolves"))
