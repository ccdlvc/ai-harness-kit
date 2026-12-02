import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from helpers import TempRepoCase
from aiharness import events, feature, init, monitor, usage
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
        (worktree / ".git").write_text("gitdir: elsewhere\n")
        nested = self.repo / "addons" / "billing"
        nested.mkdir(parents=True)
        (nested / ".git").write_text("gitdir: elsewhere\n")          # a submodule
        self.transcript("repo", [_assistant(self.repo / "src" / "ui", "2026-12-02T10:00:00Z", "a"),
                                 _assistant(worktree, "2026-12-02T10:01:00Z", "b"),
                                 _assistant(nested, "2026-12-02T10:02:00Z", "c")])
        paths = [p["path"] for p in monitor.projects_list()]
        self.assertEqual(paths, [str(self.repo)])

    def test_tokens_are_attributed_to_the_stage_they_produced(self):
        feature.init_feature(self.repo, "F1")
        events.emit(self.repo, "stage_recorded", feature="F1", stage="story")
        log = events.read(self.repo)
        story_at = log[-1]["at"]
        self.transcript("repo", [_assistant(self.repo, "2000-01-01T00:00:00Z", "early", out=7)])
        messages = usage.collect(self.claude)
        by_stage = monitor.attribute(self.repo, messages)
        self.assertEqual(by_stage[("F1", "story")]["output"], 7)
        late = [{**messages[0], "id": "late", "at": "2999-01-01T00:00:00Z"}]
        self.assertIn(("F1", feature.load(self.repo, "F1")["stage"]), monitor.attribute(self.repo, late))
        self.assertTrue(story_at)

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
        self.addCleanup(server.shutdown)
        status, body = self._get(server, "/api/summary")
        self.assertEqual(status, 200)
        projects = json.loads(body)["projects"]
        self.assertTrue(any(p["path"] == str(self.repo) for p in projects))
        self.assertEqual(self._get(server, "/api/project?id=999")[0], 404)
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


if __name__ == "__main__":
    unittest.main()
