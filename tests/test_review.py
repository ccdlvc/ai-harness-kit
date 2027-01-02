import json
import os
import subprocess
import unittest
from unittest import mock

from helpers import TempRepoCase
from aiharness import checks, events, evidence, feature, review
from aiharness.judge import ledger


class ReviewCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write("README.md", "# service\n")
        self._git("add", "-A")
        self._git("commit", "-qm", "base")
        feature.init_feature(self.repo, "PROJ-1")
        self.fdir = feature.feature_dir(self.repo, "PROJ-1")

    def _git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def roles(self):
        return {r["role"]: r["why"] for r in review.required(self.repo, "PROJ-1")}

    def verdict(self, role, verdict, findings=(), evidence=()):
        path = self.fdir / "review" / f"{role}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"verdict": verdict, "findings": list(findings), "evidence": list(evidence)}))


class RequiredReviewersTest(ReviewCase):
    def test_code_reviewer_always_and_triggers_by_path(self):
        self.assertEqual(set(self.roles()), {"code-reviewer"})
        self.write("db/migration/V2__add_column.sql", "alter table t add c int;\n")   # untracked counts
        self.write("src/auth/LoginController.java", "class LoginController {}\n")
        roles = self.roles()
        self.assertIn("migration", roles["architecture-reviewer"])
        self.assertIn("auth", roles["security-reviewer"])

    def test_sensitive_field_in_the_diff_and_sensitive_domain_call_security(self):
        (self.home / "config.toml").write_text('[override.compliance]\nsensitive_fields = ["nationalId"]\n')
        self.write("src/Customer.java", "class Customer { String nationalId; }\n")
        self.assertIn("nationalId", self.roles()["security-reviewer"])
        (self.home / "config.toml").write_text('[override.compliance]\nsensitive_domain = true\n')
        self.write("src/Customer.java", "class Customer {}\n")
        self.assertIn("sensitive", self.roles()["security-reviewer"])

    def test_stack_reviewers_follow_the_mode(self):
        self.write(".harness/harness.toml", 'version = 1\nprofile = "spring-gradle"\n')
        self.assertIn("java-reviewer", self.roles())
        self.write(".harness/harness.toml", 'version = 1\nprofile = "spring-gradle"\nmode = "indie"\n')
        self.assertNotIn("java-reviewer", self.roles())

    def _graph(self, relation):
        self.write("graphify-out/graph.json", json.dumps({
            "nodes": [{"id": "hash", "source_file": "src/util/Hash.java"},
                      {"id": "login", "source_file": "src/auth/LoginController.java"}],
            "links": [{"source": "login", "target": "hash", "relation": relation}]}))

    def test_the_code_graph_extends_triggers_to_linked_files(self):
        self.write("src/util/Hash.java", "class Hash {}\n")              # no trigger path; auth code calls it
        self.assertNotIn("security-reviewer", self.roles())
        self._graph("calls")
        why = self.roles()["security-reviewer"]
        self.assertIn("auth: src/auth/LoginController.java", why)
        self.assertIn("code graph", why)
        self.assertIn("src/util/Hash.java", why)

    def test_only_code_links_count_and_a_broken_graph_changes_nothing(self):
        self.write("src/util/Hash.java", "class Hash {}\n")
        self._graph("contains")
        self.assertNotIn("security-reviewer", self.roles())
        for broken in ('{"nodes": [[]], "links": "nope"', "[" * 200_000, '{"nodes": [{"id": [], "source_file": "a"}]}'):
            self.write("graphify-out/graph.json", broken)
            self.assertEqual(set(self.roles()), {"code-reviewer"})

    def test_features_without_a_base_fall_back(self):
        state = feature.load(self.repo, "PROJ-1")
        state.pop("base", None)
        feature.save(self.repo, state)
        self.write("db/migration/V3__x.sql", "select 1;\n")
        self.assertIn("architecture-reviewer", self.roles())

    def test_a_project_can_add_triggers_but_never_remove_them(self):
        self.write(".harness/harness.toml", 'version = 1\n[review]\nstack_reviewers = false\n'
                   '[review.triggers]\nauth = []\ncontract = ["**/api/**"]\n[roles.security-reviewer]\ntrigger = []\n'
                   'profile = "spring-gradle"\n')
        self.write("src/auth/Login.java", "class Login {}\n")
        self.write("src/api/Orders.java", "class Orders {}\n")
        roles = self.roles()
        self.assertIn("auth", roles["security-reviewer"])          # removal ignored
        self.assertIn("contract: src/api/Orders.java", roles["architecture-reviewer"])  # addition kept

    def test_a_tampered_or_unknown_base_fails_closed(self):
        state = feature.load(self.repo, "PROJ-1")
        state["base"] = "0" * 40                                      # not a commit
        feature.save(self.repo, state)
        self.write("src/Harmless.java", "class Harmless {}\n")
        self._git("add", "-A")
        self._git("commit", "-qm", "on main")
        state["base"] = None                                          # main-branch fallback would equal HEAD
        feature.save(self.repo, state)
        (self.fdir / "evidence" / "base.json").unlink()               # no signed base either
        roles = self.roles()
        self.assertIn("security-reviewer", roles)
        self.assertIn("diff base unknown", roles["security-reviewer"])

    def test_renames_and_staged_files_in_a_fresh_repo_still_trigger(self):
        self.write("src/auth/Login.java", "class Login {}\n")
        self._git("add", "-A")
        self._git("commit", "-qm", "auth")
        state = feature.load(self.repo, "PROJ-1")
        state["base"] = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                       text=True).stdout.strip()
        feature.save(self.repo, state)
        evidence.pin_base(self.repo, "PROJ-1", state["base"])
        (self.repo / "src" / "util").mkdir()
        self._git("mv", "src/auth/Login.java", "src/util/Helper.java")
        self.assertIn("security-reviewer", self.roles())

    def test_camel_case_sensitive_fields_are_found(self):
        (self.home / "config.toml").write_text('[override.compliance]\nsensitive_fields = ["nationalId"]\n')
        self.write("src/Customer.java", "class Customer { String customerNationalId; }\n")
        self.assertIn("nationalId", self.roles()["security-reviewer"])

    def test_exit_check_names_missing_reviewers(self):
        self.write("db/migration/V2__add_column.sql", "alter table t add c int;\n")
        read = [{"file": "db/migration/V2__add_column.sql", "line": 1, "quote": "alter table t add c int;"}]
        self.verdict("code-reviewer", "approve", evidence=read)
        ok, msg = checks.run("all_active_reviewers_approve", {"feature_dir": self.fdir, "repo": self.repo})
        self.assertFalse(ok)
        self.assertIn("architecture-reviewer", msg)
        self.verdict("architecture-reviewer", "approve", evidence=read)
        self.assertTrue(checks.run("all_active_reviewers_approve", {"feature_dir": self.fdir, "repo": self.repo})[0])


class RoundsTest(ReviewCase):
    FINDING = {"severity": "major", "file": "src/A.java", "line": 3, "problem": "field injection instead of constructor injection",
               "fix": "inject through the constructor", "owner": "domain-engineer"}

    def test_rounds_are_kept_and_a_resolved_finding_is_learned(self):
        self.verdict("code-reviewer", "changes_requested", [self.FINDING])
        review.sync(self.repo, "PROJ-1")
        self.assertTrue(any(e["type"] == "review_changes_requested" for e in events.read(self.repo)))
        self.verdict("code-reviewer", "approve")
        review.sync(self.repo, "PROJ-1")
        self.assertEqual(len(list((self.fdir / "review" / "history").glob("code-reviewer-*.json"))), 2)
        [cand] = (self.fdir / "experience").glob("*.md")
        self.assertIn("field injection", cand.read_text())
        from aiharness import feedback
        recorded = (feedback._dir() / "events.jsonl").read_text()
        self.assertIn("review_finding", recorded)

    def test_rewriting_the_same_findings_is_not_a_new_round(self):
        self.verdict("code-reviewer", "changes_requested", [self.FINDING])
        review.sync(self.repo, "PROJ-1")
        path = self.fdir / "review" / "code-reviewer.json"
        path.write_text(json.dumps({"verdict": "changes_requested", "findings": [self.FINDING], "at": "later"}))
        review.sync(self.repo, "PROJ-1")
        self.assertEqual(review.status(self.repo, "PROJ-1")["required"][0]["rounds"], 1)

    def test_decide_validates_role_and_needs_something_to_decide(self):
        with self.assertRaises(ValueError):
            review.decide(self.repo, "PROJ-1", "../../x", "accept", "because")
        self.verdict("code-reviewer", "approve")
        with self.assertRaises(ValueError):
            review.decide(self.repo, "PROJ-1", "code-reviewer", "accept", "because")

    def test_two_rounds_escalate_and_the_user_decides(self):
        for _ in range(2):
            self.verdict("code-reviewer", "changes_requested", [self.FINDING])
            review.sync(self.repo, "PROJ-1")
            self.verdict("code-reviewer", "changes_requested", [{**self.FINDING, "line": 4}])
            review.sync(self.repo, "PROJ-1")
        open_q = [q for q in feature.load(self.repo, "PROJ-1")["questions"] if q["status"] == "open"]
        self.assertEqual(len(open_q), 1)
        self.assertIn("code-reviewer", open_q[0]["text"])
        review.decide(self.repo, "PROJ-1", "code-reviewer", "accept", "risk accepted for the release")
        verdict = json.loads((self.fdir / "review" / "code-reviewer.json").read_text())
        self.assertEqual((verdict["verdict"], verdict["decided_by"]), ("approve", "user"))
        self.assertEqual(ledger.read(self.repo)[-1]["kind"], "decision")
        self.assertFalse([q for q in feature.load(self.repo, "PROJ-1")["questions"] if q["status"] == "open"])


    def test_a_decision_before_the_round_was_counted_closes_the_question_of_that_round(self):
        for fid, choice in (("PROJ-1", "rework"), ("PROJ-2", "accept")):
            if fid != "PROJ-1":
                feature.init_feature(self.repo, fid)
            path = feature.feature_dir(self.repo, fid) / "review" / "code-reviewer.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps({"verdict": "changes_requested", "findings": [self.FINDING]}))
            review.sync(self.repo, fid)
            path.write_text(json.dumps({"verdict": "changes_requested", "findings": [{**self.FINDING, "line": 4}]}))
            lock, real, held = str(path.parent.parent / "state.lock"), review.worktree_digest, []

            def asked(repo):  # whether this thread holds the feature's lock when git is asked
                held.append(lock in feature._HELD.__dict__.get("paths", ()))
                return real(repo)

            with mock.patch.object(review, "worktree_digest", side_effect=asked):
                review.decide(self.repo, fid, "code-reviewer", choice, "fix the injection")  # round 2, not yet counted
            self.assertEqual(held, [False])  # git is asked once, before the feature's lock is taken
            questions = feature.load(self.repo, fid)["questions"]
            self.assertEqual([(q["status"], q.get("answer")) for q in questions],
                             [("resolved", f"{choice}: fix the injection")])
            self.assertEqual(review.status(self.repo, fid)["required"][0]["rounds"], 2)


class DocDriftNoiseTest(ReviewCase):
    def test_generic_file_names_do_not_flag_docs(self):
        self.write("docs/guide.md", "# Guide\nSee the util helpers and the main entry.\n")
        self._git("add", "-A")
        self._git("commit", "-qm", "docs")
        state = feature.load(self.repo, "PROJ-1")
        state["base"] = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                       text=True).stdout.strip()
        feature.save(self.repo, state)
        evidence.pin_base(self.repo, "PROJ-1", state["base"])
        self.write("src/util.py", "x = 1\n")
        self.write("src/main.py", "x = 1\n")
        self.assertEqual(review.status(self.repo, "PROJ-1")["drift"], [])


class DocDriftTest(ReviewCase):
    def test_docs_that_mention_a_changed_file_are_flagged_until_updated(self):
        self.write("docs/orders.md", "# Orders\nOrderService charges the card.\n")
        self.write("src/OrderService.java", "class OrderService {}\n")
        self._git("add", "-A")
        self._git("commit", "-qm", "docs")
        state = feature.load(self.repo, "PROJ-1")
        state["base"] = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                       text=True).stdout.strip()
        feature.save(self.repo, state)
        evidence.pin_base(self.repo, "PROJ-1", state["base"])
        self.write("src/OrderService.java", "class OrderService { void refund() {} }\n")
        drift = review.status(self.repo, "PROJ-1")["drift"]
        self.assertEqual([d["doc"] for d in drift], ["docs/orders.md"])
        self.write("docs/orders.md", "# Orders\nOrderService charges and refunds the card.\n")
        self.assertEqual(review.status(self.repo, "PROJ-1")["drift"], [])


if __name__ == "__main__":
    unittest.main()
