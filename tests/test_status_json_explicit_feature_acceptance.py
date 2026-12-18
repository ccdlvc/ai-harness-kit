"""Acceptance tests for status-json-explicit-feature: `ahk status [ID] --json` says where a repository or a
feature stands in a form a program reads, and the plugin names the feature in every command."""
import io
import json
import os
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import KIT, TempRepoCase
from test_plan import GOAL
from aiharness import cli, config, feature
from aiharness import stages as stages_mod
from aiharness.util import sha256_file

PLUGIN = KIT / "plugin"
INTAKE = ("biz-spec", "epic", "story")


class StatusCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self._cwd)
        super().tearDown()

    def harness(self, mode=None):
        self.write(".harness/harness.toml", "version = 1\n" + (f'mode = "{mode}"\n' if mode else ""))

    def ahk(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def report(self, *args):
        code, out, err = self.ahk("status", *args, "--json")
        self.assertEqual(code, 0, out + err)
        return json.loads(out)                               # stdout is the object and nothing else

    def mark(self, fid, *sids, status="recorded"):
        state = feature.load(self.repo, fid)
        for sid in sids:
            state["stages"][sid] = {"status": status}
        feature.save(self.repo, state)

    def stage_ids(self):
        return [s["id"] for s in stages_mod.load(config.load(self.repo))]


class StatusJsonAcceptance(StatusCase):

    def test_ac_1_repository_without_the_harness(self):  # AC-1
        report = self.report()
        self.assertEqual(report["state"], "not_initialized")
        self.assertIsNone(report["feature"])
        self.assertEqual(report["next"]["command"], "ahk init")
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual((report["stage"], report["stages"], report["blockers"]), (None, [], []))

    def test_ac_2_waiting_proposal(self):  # AC-2
        self.write(".harness/_proposal/harness.toml", "version = 1\n")
        report = self.report()
        self.assertEqual(report["state"], "proposal")
        self.assertEqual(report["next"]["command"], "ahk init --accept")

    def test_ac_3_set_up_without_a_feature(self):  # AC-3
        self.harness()
        report = self.report()
        self.assertEqual(report["state"], "no_feature")
        self.assertTrue(report["next"]["command"].startswith("ahk feature-init"), report["next"])
        self.assertEqual(report["features"], [])
        code, out, _ = self.ahk("status")
        self.assertEqual(code, 1, out)                       # the text form keeps its exit code
        self.assertIn("no feature yet: ahk feature-init", out)
        feature.init_feature(self.repo, "F1")
        (self.repo / ".harness" / "active").unlink()         # features exist, none is selected
        report = self.report()
        self.assertEqual(report["state"], "no_feature")
        self.assertEqual(report["features"], [{"id": "F1", "stage": "biz-spec"}])
        self.assertEqual(report["next"]["command"], "ahk status <ID> --json")

    def test_ac_4_feature_in_progress(self):  # AC-4
        self.harness()
        feature.init_feature(self.repo, "F1", title="Receipt total")
        self.mark("F1", *INTAKE)
        report = self.report("F1")
        self.assertEqual(report["state"], "in_progress")
        self.assertEqual(report["feature"], {"id": "F1", "title": "Receipt total", "size": "standard", "mode": "company"})
        self.assertEqual(report["stages"][0], {"id": "biz-spec", "status": "recorded"})
        self.assertEqual([s["id"] for s in report["stages"]], self.stage_ids())
        self.assertEqual(report["stage"], "impact")
        self.assertEqual(report["next"]["command"], "ahk record F1 --stage impact")
        self.assertEqual(report["next"]["stage"], "impact")
        self.assertEqual(report["next"]["verb"], "produce")
        self.assertEqual(report["next"]["roles"], ["architect"])
        self.assertEqual(report["next"]["artifact"], ".harness/features/F1/impact.md")
        self.assertEqual(report["blockers"], [])
        self.assertEqual(self.report("F1"), json.loads(self.ahk("resume", "F1", "--json")[1]))

    def test_ac_5_stale_stage(self):  # AC-5
        self.harness()
        feature.init_feature(self.repo, "F1")
        spec = self.write("spec.md", "the total is the sum\n")
        self.mark("F1", *INTAKE)
        state = feature.load(self.repo, "F1")
        state["stages"]["biz-spec"]["artifacts"] = [{"path": "spec.md", "sha256": sha256_file(spec)}]
        feature.save(self.repo, state)
        self.assertEqual(self.report("F1")["state"], "in_progress")
        spec.write_text("the total is the sum, rounded\n")
        report = self.report("F1")
        statuses = {s["id"]: s["status"] for s in report["stages"]}
        self.assertEqual((statuses["biz-spec"], statuses["epic"], statuses["story"]), ("stale", "stale", "stale"))
        self.assertEqual(report["state"], "stale")
        self.assertEqual(report["stage"], "biz-spec")
        self.assertEqual([(b["code"], b["stage"]) for b in report["blockers"]],
                         [("stage_stale", "biz-spec"), ("stage_stale", "epic"), ("stage_stale", "story")])
        self.assertEqual(report["blockers"][0]["action"], "ahk record F1 --stage biz-spec")
        self.assertEqual(report["blockers"][0]["owner"], "analyst")
        text = self.ahk("status", "F1")[1].splitlines()
        self.assertEqual(text[1], "  ! biz-spec             stale")
        self.assertEqual(text[-1], "Next: biz-spec (Business specification): re-check .harness/features/F1/biz-spec.md — "
                                   "roles: analyst; then: ahk record F1 --stage biz-spec")
        self.assertEqual(report["next"]["verb"], "re-check")
        self.assertEqual(report["next"]["command"], "ahk record F1 --stage biz-spec")
        feature.add_question(self.repo, "F1", "Which currency?", "product", ["biz-spec"])
        report = self.report("F1")                           # a question on a stale stage: blocked comes first
        self.assertEqual(report["state"], "blocked")
        self.assertEqual([b["code"] for b in report["blockers"]],
                         ["question_open", "stage_stale", "stage_stale", "stage_stale"])

    def test_ac_6_blocking_question_until_assumed(self):  # AC-6
        self.harness()
        feature.init_feature(self.repo, "F1")
        self.mark("F1", *INTAKE)
        self.assertEqual(self.ahk("question", "add", "F1", "--text", "Which currency?", "--affects", "impact")[0], 0)
        report = self.report("F1")
        self.assertEqual(report["state"], "blocked")
        blocker = report["blockers"][0]
        self.assertEqual((blocker["code"], blocker["id"], blocker["owner"], blocker["stage"]),
                         ("question_open", "Q1", "product", "impact"))
        self.assertEqual(blocker["text"], "Which currency?")
        self.assertIn("ahk question resolve F1 --qid Q1", blocker["action"])
        self.assertEqual(report["next"]["command"], blocker["action"])
        self.assertEqual(self.ahk("question", "assume", "F1", "--qid", "Q1", "--text", "EUR")[0], 0)
        report = self.report("F1")
        self.assertEqual(report["state"], "in_progress")
        self.assertEqual(report["blockers"], [])
        self.assertEqual([(q["id"], q["assumption"]) for q in report["questions"]], [("Q1", "EUR")])
        self.assertIn("  ? Q1 (product → impact): Which currency? [assumed: EUR]", self.ahk("status", "F1")[1].splitlines())
        self.assertEqual(report["next"]["command"], "ahk record F1 --stage impact")

    def test_ac_6_a_question_on_a_later_stage_does_not_block_this_one(self):  # AC-6
        self.harness()
        feature.init_feature(self.repo, "F1")
        self.mark("F1", *INTAKE)
        feature.add_question(self.repo, "F1", "Which gateway?", "architect", ["contract"])
        report = self.report("F1")
        self.assertEqual(report["state"], "in_progress")
        self.assertEqual([q["id"] for q in report["questions"]], ["Q1"])

    def test_ac_7_finished_feature(self):  # AC-7
        self.harness()
        feature.init_feature(self.repo, "F1")
        self.mark("F1", *self.stage_ids())
        report = self.report("F1")
        self.assertEqual(report["state"], "done")
        self.assertIsNone(report["stage"])
        self.assertIsNone(report["next"]["command"])

    def test_ac_8_explicit_id_wins_over_the_active_feature(self):  # AC-8
        self.harness()
        feature.init_feature(self.repo, "A")
        feature.init_feature(self.repo, "B")
        self.assertEqual(self.ahk("use", "B")[0], 0)
        other = feature.state_path(self.repo, "B").read_bytes()
        self.assertEqual(self.report("A")["feature"]["id"], "A")
        self.assertEqual(self.report()["feature"]["id"], "B")
        self.assertEqual(self.ahk("question", "add", "A", "--text", "x", "--affects", "impact")[0], 0)
        self.assertEqual(feature.state_path(self.repo, "B").read_bytes(), other)
        self.assertEqual(len(feature.load(self.repo, "A")["questions"]), 1)
        self.assertEqual((self.repo / ".harness" / "active").read_text().strip(), "B")

    def test_ac_9_unknown_id_is_an_error_on_stderr(self):  # AC-9
        self.harness()
        code, out, err = self.ahk("status", "NOPE", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("NOPE", err)
        code, out, err = self.ahk("status", "NOPE")           # the text form keeps the message on stdout
        self.assertEqual((code, err), (1, ""))
        self.assertIn("NOPE", out)
        code, out, err = self.ahk("resume", "NOPE", "--json")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("NOPE", err)

    def test_ac_9_configuration_that_does_not_load_is_an_error(self):  # AC-9
        self.write(".harness/harness.toml", "version = [\n")
        code, out, err = self.ahk("status", "--json")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("error:", err)

    def test_ac_10_text_form_says_the_same_next_command(self):  # AC-10
        self.harness()
        feature.init_feature(self.repo, "F1", title="Receipt total")
        self.mark("F1", *INTAKE)
        feature.add_question(self.repo, "F1", "Which gateway?", "architect", ["contract"])
        code, out, _ = self.ahk("status", "F1")
        self.assertEqual(code, 0, out)
        lines = out.splitlines()
        self.assertEqual(lines[0], "F1 — Receipt total (size: standard)")
        self.assertEqual(lines[1], "  ✔ biz-spec             recorded")
        self.assertEqual(lines[4], "  · impact               pending")
        self.assertIn("  ? Q1 (architect → contract): Which gateway?", lines)
        self.assertEqual(lines[-1], "Next: impact (Impact analysis): produce .harness/features/F1/impact.md — "
                                    "roles: architect; then: ahk record F1 --stage impact")
        self.assertIn(self.report("F1")["next"]["command"], lines[-1])
        self.mark("F1", *self.stage_ids())
        self.assertEqual(self.ahk("status", "F1")[1].splitlines()[-1], "Next: all stages recorded — feature done")

    def test_ac_11_mode_and_goal(self):  # AC-11
        self.harness()
        feature.init_feature(self.repo, "F1")
        report = self.report("F1")
        self.assertEqual(report["stages"][0]["id"], "biz-spec")
        self.assertNotIn("goal", report)
        self.harness("indie")
        self.write(".harness/goal.toml", GOAL)
        feature.init_feature(self.repo, "invoice-create")
        report = self.report("invoice-create")
        self.assertEqual(report["stages"][0]["id"], "story")
        self.assertEqual(report["feature"]["mode"], "indie")
        self.assertEqual(report["goal"]["goal"]["outcome"], "Freelancers send an invoice in under two minutes")
        (self.repo / ".harness" / "active").unlink()         # a goal and no selected feature: still one object
        report = self.report()
        self.assertEqual(report["state"], "no_feature")
        self.assertEqual(report["goal"]["goal"]["target"], 50)
        self.assertEqual(self.ahk("status")[0], 0)           # the text form shows the goal and exits 0, as before


class PluginCarriesTheId(unittest.TestCase):
    CHANGING = r"ahk (?:record|check|verify|intake|question (?:add|assume|resolve)|review (?:status|decide))"

    def test_ac_12_state_changing_commands_have_an_id(self):  # AC-12
        seen = 0
        for path in sorted(PLUGIN.rglob("*.md")):
            for found in re.finditer(self.CHANGING + r" ([^\s`]+)", path.read_text()):
                seen += 1
                self.assertIn(found.group(1), ("<ID>", "$ARGUMENTS"), f"{path.relative_to(KIT)}: {found.group(0)}")
        self.assertGreater(seen, 10)

    def test_ac_12_status_names_the_feature(self):  # AC-12
        for rel in ("commands/feature.md", "skills/sdd-harness/SKILL.md"):
            text = (PLUGIN / rel).read_text()
            self.assertIn("ahk status <ID> --json", text, rel)
            self.assertIn("blocked", text, rel)              # a blocked feature is the user's turn
            for found in re.finditer(r"ahk status([^`\n]{0,12})", text):   # the one without an ID settles it
                self.assertRegex(found.group(1), r"^ (<ID>|--json)", f"{rel}: {found.group(0)}")
        for rel in ("skills/brainstorm/SKILL.md", "agents/architect.md"):
            self.assertIn("ahk status <ID>", (PLUGIN / rel).read_text(), rel)
        skill = (PLUGIN / "skills/sdd-harness/SKILL.md").read_text()
        self.assertIn("ahk tests prove <ID>", skill)
        self.assertIn("ahk tests audit <ID>", skill)


if __name__ == "__main__":
    unittest.main()
