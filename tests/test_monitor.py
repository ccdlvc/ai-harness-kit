import json
import os
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from helpers import TempRepoCase
from aiharness import events, feature, init, monitor, projects, usage
from aiharness.judge import ledger


def _assistant(cwd, at, mid, out=100, inp=10, cw=1000, cr=500, model="claude-opus-5-5", sidechain=False):
    return json.dumps({"type": "assistant", "cwd": str(cwd), "timestamp": at, "sessionId": "s1",
                       "isSidechain": sidechain,
                       "message": {"id": mid, "model": model, "usage": {
                           "input_tokens": inp, "output_tokens": out, "cache_creation_input_tokens": cw,
                           "cache_read_input_tokens": cr}}})


class MonitorCase(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.claude = self.tmp / "claude-projects"
        os.environ["AHK_CLAUDE_PROJECTS"] = str(self.claude)
        self.addCleanup(os.environ.pop, "AHK_CLAUDE_PROJECTS", None)
        self.write(".harness/harness.toml", 'version = 1\nmode = "indie"\n')
        self.other = self.tmp / "scratch-project"
        self.other.mkdir()

    def transcript(self, name, lines, subagent=None):
        folder = self.claude / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "s1.jsonl").write_text("\n".join(lines) + "\n")
        if subagent:
            (folder / "s1" / "subagents").mkdir(parents=True, exist_ok=True)
            (folder / "s1" / "subagents" / "agent-1.jsonl").write_text("\n".join(subagent) + "\n")


class UsageTest(MonitorCase):
    def test_each_message_counts_once_and_subagents_count_too(self):
        line = _assistant(self.repo, "2026-12-02T10:00:00Z", "m1")
        self.transcript("repo", [line, line, _assistant(self.repo, "2026-12-02T11:00:00Z", "m2")],
                        subagent=[_assistant(self.repo / "src", "2026-12-02T10:30:00Z", "m3", sidechain=True)])
        messages = usage.collect(self.claude)
        self.assertEqual(sorted(m["id"] for m in messages), ["m1", "m2", "m3"])
        agg = usage.aggregate(messages)
        self.assertEqual(agg["total"]["output"], 300)
        self.assertEqual(agg["days"]["2026-12-02"]["cache_write"], 3000)
        self.assertEqual(agg["models"]["claude-opus-5-5"]["input"], 30)
        self.assertIsNone(agg["cost"])                      # no prices configured

    def test_parsed_files_are_cached(self):
        self.transcript("repo", [_assistant(self.repo, "2026-12-02T10:00:00Z", "m1")])
        usage.collect(self.claude)
        with mock.patch.object(usage, "_parse", wraps=usage._parse) as parse:
            usage.collect(self.claude)
        self.assertFalse(parse.called)

    def test_cost_only_with_configured_prices(self):
        messages = [{"id": "m", "cwd": "/x", "at": "2026-12-02T10:00:00Z", "model": "claude-opus-5-5",
                     "session": "s", "sidechain": False, "input": 1_000_000, "output": 1_000_000,
                     "cache_write": 0, "cache_read": 0}]
        prices = {"claude-opus": {"input": 5, "output": 25, "cache_write": 6.25, "cache_read": 0.5}}
        self.assertEqual(usage.aggregate(messages, prices)["cost"], 30.0)


class FlowTest(MonitorCase):
    def test_projects_come_from_the_registry_and_transcripts(self):
        init.render(self.repo)                               # registers the project
        self.transcript("other", [_assistant(self.other, "2026-12-02T10:00:00Z", "o1")])
        found = {p["path"]: p for p in monitor.projects_list()}
        self.assertTrue(found[str(self.repo)]["harness"])
        self.assertFalse(found[str(self.other)]["harness"])

    def test_subdirectories_and_agent_worktrees_belong_to_their_repository(self):
        (self.repo / "src" / "ui").mkdir(parents=True)
        worktree = self.repo / ".claude" / "worktrees" / "agent-1"
        worktree.mkdir(parents=True)
        (worktree / ".git").write_text(f"gitdir: {self.repo}/.git/worktrees/agent-1\n")
        nested = self.repo / "addons" / "billing"
        nested.mkdir(parents=True)
        (nested / ".git").write_text("gitdir: ../../.git/modules/addons/billing\n")   # a submodule
        self.transcript("repo", [_assistant(self.repo / "src" / "ui", "2026-12-02T10:00:00Z", "a"),
                                 _assistant(worktree, "2026-12-02T10:01:00Z", "b"),
                                 _assistant(nested, "2026-12-02T10:02:00Z", "c")])
        paths = [p["path"] for p in monitor.projects_list()]
        self.assertEqual(paths, [str(self.repo)])

    def test_tokens_are_attributed_to_the_stage_they_produced(self):
        feature.init_feature(self.repo, "F1")
        events.emit(self.repo, "stage_recorded", feature="F1", stage="story")
        created = next(e["at"] for e in events.read(self.repo) if e["type"] == "feature_init")
        self.transcript("repo", [_assistant(self.repo, created, "during", out=7),
                                 _assistant(self.repo, "2000-01-01T00:00:00Z", "before", out=5)])
        by_stage = monitor.attribute(self.repo, usage.collect(self.claude))
        self.assertEqual(by_stage[("F1", "story")]["output"], 7)
        self.assertEqual(by_stage[("", "")]["output"], 5)            # before the feature existed
        late = [{**usage.collect(self.claude)[0], "id": "late", "at": "2999-01-01T00:00:00+00:00"}]
        self.assertIn(("F1", feature.load(self.repo, "F1")["stage"]), monitor.attribute(self.repo, late))

    def test_records_without_a_feature_do_not_break_attribution(self):
        events.emit(self.repo, "stage_recorded", feature=None, stage="story")
        events.emit(self.repo, "stage_recorded", feature="F2", stage="story")
        msg = {"id": "m", "at": "2000-01-01T00:00:00+00:00", **{k: 1 for k in usage.FIELDS}}
        self.assertTrue(monitor.attribute(self.repo, [msg]))

    def test_summary_holds_flow_goal_ledger_and_events(self):
        init.greenfield(self.repo, "indie")
        feature.init_feature(self.repo, "F1", title="Invoices")
        feature.add_question(self.repo, "F1", "Which currency?")
        events.emit(self.repo, "verify_failed", feature="F1")
        ledger.record(self.repo, feature="F1", stage="story", kind="rank", task="t")
        monitor.remember(self.repo)
        project = next(p for p in monitor.summary()["projects"] if p["path"] == str(self.repo))
        [f1] = project["features"]
        self.assertEqual((f1["id"], f1["title"], f1["open_questions"]), ("F1", "Invoices", 1))
        self.assertEqual(project["mode"], "indie")
        self.assertEqual(project["events"].get("verify_failed"), 1)
        self.assertEqual(project["ledger"].get("unknown"), 1)


    def test_gate_decisions_and_context_savings_are_summarised(self):
        for decision in ("allow", "ask_user", "ask_user", "block"):
            ledger.record(self.repo, feature=None, stage=None, kind="gate", task="t",
                          result={"backend": "policy", "decision": decision})
        ledger.record(self.repo, feature=None, stage="review", kind="decision", task="t")
        events.emit(self.repo, "gate_ask", action_name="deploy")
        log = self.repo / ".harness" / "context" / "log.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("\n".join(json.dumps(e) for e in [
            {"at": "2026-12-01T10:00:00+00:00", "kind": "pack", "tokens": 100, "full_tokens": 1100},
            {"at": "2026-12-01T11:00:00+00:00", "kind": "pack", "tokens": 50},           # before measuring
            {"at": "2026-12-02T10:00:00+00:00", "kind": "expand", "id": "x", "tokens": 200},
            {"at": "2026-12-02T10:00:00+00:00", "kind": "pack", "tokens": 80, "full_tokens": 40}]) + "\n{torn")
        monitor.remember(self.repo)
        project = next(p for p in monitor.summary()["projects"] if p["path"] == str(self.repo))
        gates = project["gates"]
        self.assertEqual(gates["decisions"], {"allow": 1, "ask_user": 2, "block": 1})
        self.assertEqual(gates["kinds"], {"gate": 4, "decision": 1})
        self.assertEqual(gates["actions"], {"deploy": 1})
        self.assertEqual(sum(gates["days"][d]["ask_user"] for d in gates["days"]), 2)
        saved = project["context"]
        self.assertEqual((saved["packs"], saved["measured"], saved["expands"]), (3, 2, 1))
        self.assertEqual((saved["pointer_tokens"], saved["body_tokens"], saved["expanded_tokens"]), (180, 1140, 200))
        self.assertEqual(saved["days"], {"2026-12-01": {"body": 1100, "pointer": 100, "expanded": 0},
                                         "2026-12-02": {"body": 40, "pointer": 80, "expanded": 200}})


class ServerTest(MonitorCase):
    def _get(self, server, path, host=None):
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        req = urllib.request.Request(url, headers={"Host": host} if host else {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def test_local_read_only_api_and_page(self):
        monitor.remember(self.repo)
        server = monitor.make_server(0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        status, body = self._get(server, "/api/summary")
        self.assertEqual(status, 200)
        projects = json.loads(body)["projects"]
        self.assertTrue(any(p["path"] == str(self.repo) for p in projects))
        self.assertEqual(self._get(server, "/api/project?id=0")[0], 404)
        self.assertEqual(self._get(server, "/api/summary", host="evil.example")[0], 403)
        status, page = self._get(server, "/")
        self.assertEqual(status, 200)
        self.assertIn("<title>", page)

    def test_the_page_loads_nothing_from_the_network(self):
        page = monitor._page()
        self.assertNotRegex(page, r'(src|href)\s*=\s*"https?:')
        self.assertIn("textContent", page)

    def test_html_snapshot_embeds_the_data(self):
        monitor.remember(self.repo)
        out = self.tmp / "monitor.html"
        monitor.snapshot(out)
        self.assertIn(self.repo.name, out.read_text())


class RobustnessTest(MonitorCase):
    def test_a_corrupt_registry_never_breaks_init(self):
        projects.registry_path().parent.mkdir(parents=True, exist_ok=True)
        projects.registry_path().write_text('{"truncated": ')
        init.render(self.repo)                                # must not raise
        self.assertEqual(projects.known(), [self.repo])

    def test_one_broken_project_does_not_blank_the_page(self):
        broken = self.tmp / "broken"
        (broken / ".harness" / "features" / "F9").mkdir(parents=True)
        (broken / ".harness" / "harness.toml").write_text("version = 1\n")
        (broken / ".harness" / "features" / "F9" / "state.json").write_text("{nope")
        bad_cfg = self.tmp / "bad-config"
        (bad_cfg / ".harness").mkdir(parents=True)
        (bad_cfg / ".harness" / "harness.toml").write_text("version = = 1\n")
        for repo in (self.repo, broken, bad_cfg):
            monitor.remember(repo)
        rows = {p["path"]: p for p in monitor.summary()["projects"]}
        self.assertNotIn("error", rows[str(self.repo)])
        self.assertIn("error", rows[str(broken)]["features"][0])
        self.assertIn("error", rows[str(bad_cfg)])

    def test_bad_transcript_values_and_corrupt_cache_are_skipped(self):
        odd = json.dumps({"cwd": 42, "timestamp": "nope", "message": {"id": ["x"], "usage": {"output_tokens": 1}}})
        bad_numbers = _assistant(self.repo, "2026-12-02T10:00:00Z", "m1").replace('"output_tokens": 100',
                                                                                 '"output_tokens": "lots"')
        self.transcript("repo", [odd, bad_numbers, "{torn"])
        [message] = usage.collect(self.claude)
        self.assertEqual(message["output"], 0)
        usage._MEMO.clear()
        for cache in (usage._cache(p) for p in self.claude.rglob("*.jsonl")):
            cache.write_text('{"v": ')
        self.assertEqual(len(usage.collect(self.claude)), 1)  # re-parsed, cache rewritten

    def test_files_are_parsed_once_per_process_and_once_on_disk(self):
        self.transcript("repo", [_assistant(self.repo, "2026-12-02T10:00:00Z", "m1")])
        usage.collect(self.claude)
        with mock.patch.object(usage, "_parse", wraps=usage._parse) as parse, \
                mock.patch.object(usage, "_cache", wraps=usage._cache) as cache:
            usage.collect(self.claude)
        self.assertFalse(parse.called or cache.called)        # in-process memo
        usage._MEMO.clear()
        with mock.patch.object(usage, "_parse", wraps=usage._parse) as parse:
            usage.collect(self.claude)
        self.assertFalse(parse.called)                        # on-disk cache

    def test_days_are_local_days(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Ho_Chi_Minh"
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(lambda: os.environ.__setitem__("TZ", old) if old else os.environ.pop("TZ", None))
        self.transcript("repo", [_assistant(self.repo, "2026-12-02T20:00:00Z", "m1")])
        self.assertEqual(list(usage.aggregate(usage.collect(self.claude))["days"]), ["2026-12-03"])

    def test_nested_independent_repositories_stay_apart(self):
        child = self.repo / "vendor" / "tool"
        child.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(child)], check=True)
        self.transcript("repo", [_assistant(child / "src", "2026-12-02T10:00:00Z", "c"),
                                 _assistant(self.repo, "2026-12-02T10:01:00Z", "r")])
        self.assertEqual(sorted(p["path"] for p in monitor.projects_list()), sorted([str(self.repo), str(child)]))

    def test_snapshot_data_cannot_end_the_script_early(self):
        feature.init_feature(self.repo, "F1", title="<!--<script> </script>")
        monitor.remember(self.repo)
        out = self.tmp / "monitor.html"
        monitor.snapshot(out)
        data = out.read_text().split("window.__AHK_DATA__ = ", 1)[1].split(";</script>", 1)[0]
        self.assertNotIn("<", data)
        self.assertIn("<!--<script>", json.dumps(json.loads(data), ensure_ascii=False))

    def test_server_answers_errors_without_details_and_caches_summaries(self):
        server = monitor.make_server(0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        get = ServerTest._get
        with mock.patch.object(monitor, "summary", side_effect=RuntimeError("secret path")), \
                mock.patch("traceback.print_exc"):
            status, body = get(self, server, "/api/summary")
        self.assertEqual(status, 500)
        self.assertNotIn("secret", body)
        with mock.patch.object(monitor, "summary", return_value={"projects": []}) as made:
            get(self, server, "/api/summary")
            get(self, server, "/api/summary")
        self.assertEqual(made.call_count, 1)

    def test_page_is_sent_with_a_strict_content_security_policy(self):
        server = monitor.make_server(0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        with urllib.request.urlopen(url, timeout=5) as resp:
            policy = resp.headers["Content-Security-Policy"]
        self.assertIn("default-src 'none'", policy)
        self.assertIn("connect-src 'self'", policy)


if __name__ == "__main__":
    unittest.main()
