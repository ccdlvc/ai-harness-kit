import contextlib
import datetime as dt
import io
import os
import unittest

from helpers import TempRepoCase
from aiharness import cli, context, feature, init, plan

IDEA = """# Idea
## Problem
Freelancers lose a day a month chasing invoices.
## Target User
Solo designers in their first year.
## Alternatives
Spreadsheets and email reminders.
## Unique Value
Invoice sent from a chat message in under two minutes.
## MVP Scope
- invoice-create
- client-list
- pdf-export
## Non-goals
Accounting, taxes.
## Goal
Fifty weekly active invoicers.
## Riskiest Assumptions
Designers will connect their bank.
## Revenue
none yet
"""

GOAL = """[goal]
outcome = "Freelancers send an invoice in under two minutes"
metric = "weekly active invoicers"
target = 50
deadline = 2027-02-28
start = 2026-12-01

[[milestones]]
id = "M1"
title = "MVP launch"
due = 2027-01-10
features = ["invoice-create", "client-list", "pdf-export"]

[[milestones]]
id = "M2"
title = "Growth"
due = 2027-02-20
features = ["reminders"]
"""


class PlanCheckTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        init.greenfield(self.repo, "indie")

    def _write(self, idea=IDEA, goal=GOAL):
        (self.repo / ".harness/idea.md").write_text(idea)
        (self.repo / ".harness/goal.toml").write_text(goal)

    def test_fresh_templates_are_not_a_plan_yet(self):
        errors, _ = plan.check(self.repo)
        joined = "\n".join(errors)
        for expected in ("Problem", "MVP Scope", "outcome", "metric", "target", "M1"):
            self.assertIn(expected, joined)

    def test_a_filled_plan_passes(self):
        self._write()
        self.assertEqual(plan.check(self.repo), ([], []))

    def test_mvp_limited_to_five_features(self):
        self._write(idea=IDEA.replace("- pdf-export\n", "- pdf-export\n- a\n- b\n- c\n"))
        self.assertTrue(any("MVP Scope" in e for e in plan.check(self.repo)[0]))

    def test_missing_section_metric_and_duplicate_milestone(self):
        self._write(idea=IDEA.replace("## Non-goals\nAccounting, taxes.\n", ""),
                    goal=GOAL.replace('metric = "weekly active invoicers"\n', "").replace('id = "M2"', 'id = "M1"'))
        errors = "\n".join(plan.check(self.repo)[0])
        self.assertIn("Non-goals", errors)
        self.assertIn("metric", errors)
        self.assertIn("duplicate milestone id M1", errors)

    def test_milestone_after_the_deadline_is_a_warning(self):
        self._write(goal=GOAL.replace("due = 2027-02-20", "due = 2027-03-20"))
        errors, warnings = plan.check(self.repo)
        self.assertEqual(errors, [])
        self.assertTrue(any("M2" in w for w in warnings))


class ProgressTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        init.greenfield(self.repo, "indie")
        (self.repo / ".harness/idea.md").write_text(IDEA)
        (self.repo / ".harness/goal.toml").write_text(GOAL)

    def _ship(self, fid, on):
        feature.init_feature(self.repo, fid)
        state = feature.load(self.repo, fid)
        state["stages"]["release"] = {"status": "recorded", "recorded_at": f"{on}T10:00:00Z"}
        feature.save(self.repo, state)

    def test_progress_velocity_and_scope_cut_when_late(self):
        self._ship("invoice-create", "2026-12-21")  # one feature in 20 days
        p = plan.progress(self.repo, today=dt.date(2026, 12, 21))
        m1 = p["milestones"][0]
        self.assertEqual((m1["done"], m1["remaining"]), (["invoice-create"], ["client-list", "pdf-export"]))
        self.assertAlmostEqual(p["velocity"], 1 / 20)
        # one feature in 21 days: in 85% of simulated futures nothing more ships in the 20 days left
        self.assertEqual(p["advice"], {"milestone": "M1", "keep": [], "move": ["client-list", "pdf-export"],
                                       "to": "M2"})
        self.assertLess(p["forecast"]["on_time"], 0.4)
        text = plan.progress_text(p)
        self.assertIn("1/3 shipped", text)
        self.assertIn("move client-list, pdf-export to M2", text)
        self.assertIn("Forecast (21 days, 1 shipped): M1 on time", text)

    def test_on_track_has_no_advice_and_unknown_velocity_says_so(self):
        p = plan.progress(self.repo, today=dt.date(2026, 12, 5))
        self.assertIsNone(p["velocity"])
        self.assertIsNone(p["advice"])
        self.assertIn("no feature shipped yet", plan.progress_text(p))

    def test_an_unfilled_goal_is_not_tracked_or_pinned(self):
        init.greenfield(self.repo, "indie")
        (self.repo / ".harness/goal.toml").unlink()
        init.greenfield(self.repo, "indie")  # fresh template: outcome empty, no features
        self.assertIsNone(plan.progress(self.repo))
        self.assertNotIn("Goal:", context.l0(self.repo))

    def test_a_milestone_without_features_is_not_done(self):
        (self.repo / ".harness/goal.toml").write_text(GOAL.replace('features = ["reminders"]', "features = []"))
        text = plan.progress_text(plan.progress(self.repo, today=dt.date(2026, 12, 5)))
        self.assertIn("M2 Growth (due 2027-02-20): no features listed", text)

    def test_progress_never_crashes_on_a_malformed_goal(self):
        broken = [GOAL.replace("due = 2027-01-10", "due = 2027-01-10T10:00:00"),       # datetime, not date
                  'goal = "x"\n',
                  GOAL.replace("[[milestones]]", "[milestones]", 1).split("[[milestones]]")[0],
                  GOAL.replace('"invoice-create"', '"../../x"')]
        self._ship("invoice-create", "2026-12-10")
        state = feature.load(self.repo, "invoice-create")
        state["stages"]["release"]["recorded_at"] = "garbage"
        feature.save(self.repo, state)
        for text in broken:
            with self.subTest(goal=text[:40]):
                (self.repo / ".harness/goal.toml").write_text(text)
                plan.progress(self.repo, today=dt.date(2026, 12, 21))  # must not raise
                context.l0(self.repo)                                  # the session-start hook neither

    def test_check_rejects_datetimes_where_dates_are_expected(self):
        (self.repo / ".harness/goal.toml").write_text(GOAL.replace("deadline = 2027-02-28", "deadline = 2027-02-28T09:00:00"))
        self.assertTrue(any("deadline" in e for e in plan.check(self.repo)[0]))

    def test_steady_shipping_forecasts_on_time_and_is_repeatable(self):
        for day in range(1, 11):                                   # one feature a day, outside the milestones
            self._ship(f"chore-{day}", f"2026-12-{day:02d}")
        p = plan.progress(self.repo, today=dt.date(2026, 12, 10))
        self.assertEqual(p["forecast"]["on_time"], 1.0)
        self.assertLessEqual(p["forecast"]["p85"], dt.date(2026, 12, 14))
        self.assertIsNone(p["advice"])
        self.assertEqual(plan.progress(self.repo, today=dt.date(2026, 12, 10))["forecast"], p["forecast"])

    def test_forecast_edges(self):
        self.assertIsNone(plan.forecast([1] * 10, 3, 0, 3, 30, "x"))            # due today: nothing to forecast
        far = plan.forecast([1] * 10, 3, 400, 400, 450, "x")                  # beyond a year is still simulated
        self.assertEqual((far["on_time"], far["goal"]), (1.0, 1.0))

    def test_no_forecast_from_too_little_history(self):
        self._ship("invoice-create", "2026-12-02")
        p = plan.progress(self.repo, today=dt.date(2026, 12, 3))
        self.assertIsNone(p["forecast"])
        self.assertIsNone(p["advice"])
        self.assertIn("too early to forecast", plan.progress_text(p))

    def test_velocity_counts_features_shipped_outside_the_milestones(self):
        self._ship("hotfix-login", "2026-12-11")
        self.assertIsNotNone(plan.progress(self.repo, today=dt.date(2026, 12, 21))["velocity"])

    def test_an_overdue_milestone_is_reported_not_emptied(self):
        self._ship("invoice-create", "2026-12-21")
        p = plan.progress(self.repo, today=dt.date(2027, 1, 20))  # M1 was due 2027-01-10
        self.assertIsNone(p["advice"])
        self.assertIn("Overdue: M1 was due 2027-01-10", plan.progress_text(p))

    def test_goal_is_pinned_in_the_session_digest(self):
        self.assertIn("Goal: Freelancers send an invoice in under two minutes", context.l0(self.repo))

    def test_status_without_an_active_feature_shows_the_goal(self):
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["status"]), 0)
        self.assertIn("M1 MVP launch", out.getvalue())


if __name__ == "__main__":
    unittest.main()
