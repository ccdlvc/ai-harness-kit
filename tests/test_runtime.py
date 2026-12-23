import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout

from fakeserver import FakeServer
from helpers import KIT, TempRepoCase
from aiharness import cli, config, doctor, evals, events, feature, hooks, init, install, notify, verify


class VerifyTest(TempRepoCase):
    def _cfg(self, commands, suites):
        body = "[verify]\nsuites = [" + ", ".join(f'"{s}"' for s in suites) + "]\n[verify.commands]\n"
        body += "".join(f'{k} = "{v}"\n' for k, v in commands.items())
        body += '[matrix]\ntenant = ["a", "b"]\n'
        self.write(".harness/harness.toml", body)

    def test_pass_fail_blocked_and_matrix(self):
        feature.init_feature(self.repo, "PROJ-1")
        self._cfg({"unit": "true", "component": "test $AHK_MATRIX_TENANT = a"}, ["unit", "component:${matrix.tenant}"])
        res = verify.run(self.repo, "PROJ-1")
        self.assertEqual([s["name"] for s in res["suites"]], ["unit", "component:a", "component:b"])
        self.assertEqual(res["outcome"], "fail")
        self._cfg({"unit": "echo 'Cannot connect to the Docker daemon'; exit 1"}, ["unit"])
        self.assertEqual(verify.run(self.repo, "PROJ-1")["outcome"], "blocked")
        self._cfg({"unit": "true"}, ["unit"])
        res = verify.run(self.repo, "PROJ-1")
        self.assertEqual(res["outcome"], "pass")
        # fail → pass transition leaves an experience candidate with both results as evidence
        cands = list((feature.feature_dir(self.repo, "PROJ-1") / "experience").glob("*.md"))
        self.assertTrue(cands)


class VerifyProgressTest(TempRepoCase):
    def test_log_is_written_while_the_suite_runs(self):
        import threading
        import time
        feature.init_feature(self.repo, "PROJ-1")
        self.write(".harness/harness.toml", '[verify]\nsuites = ["slow"]\n[verify.commands]\nslow = "echo first; sleep 2; echo second"\n')
        started = []
        worker = threading.Thread(target=lambda: verify.run(self.repo, "PROJ-1", on_start=started.append))
        worker.start()
        time.sleep(1.0)
        log = feature.feature_dir(self.repo, "PROJ-1") / "verify" / "001" / "slow.log"
        body = lambda: log.read_text().split("\n", 1)[1]   # skip the "$ command" header line
        try:
            self.assertIn("first", body())                 # visible before the suite ends
            self.assertNotIn("second", body())
        finally:
            worker.join()
        self.assertIn("second", body())
        self.assertEqual(started[0]["name"], "slow")

    def test_per_suite_timeout_from_config(self):
        feature.init_feature(self.repo, "PROJ-1")
        self.write(".harness/harness.toml", '[verify]\nsuites = ["slow"]\ntimeouts = { slow = 1 }\n'
                   '[verify.commands]\nslow = "sleep 5"\n')
        res = verify.run(self.repo, "PROJ-1")
        self.assertEqual(res["suites"][0]["rc"], 124)
        self.assertLess(res["suites"][0]["seconds"], 4)

    def test_interrupt_kills_the_suite_and_records_a_blocked_run(self):
        import signal
        import time
        feature.init_feature(self.repo, "PROJ-1")
        pidfile = self.tmp / "child.pid"
        self.write(".harness/harness.toml", '[verify]\nsuites = ["slow"]\n[verify.commands]\n'
                   f'slow = "sh -c \'echo $$ > {pidfile}; sleep 30\'"\n')
        env = {**os.environ, "PYTHONPATH": str(KIT)}
        proc = subprocess.Popen([sys.executable, "-m", "aiharness", "verify", "PROJ-1"], cwd=self.repo, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(50):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=20)
        child = int(pidfile.read_text())
        time.sleep(0.3)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)                           # the whole suite tree is gone, no orphan
        result = json.loads((feature.feature_dir(self.repo, "PROJ-1") / "verify" / "001" / "result.json").read_text())
        self.assertEqual(result["outcome"], "blocked")
        self.assertTrue(result["interrupted"])
        self.assertIn("slow", out)                      # progress line was printed


class InitRenderTest(TempRepoCase):
    def test_detect_propose_accept_render_idempotent(self):
        self.write("build.gradle", "plugins {}\n")
        self.write("src/main/java/x/controller/A.java", "class A {}\n")
        self.write("src/main/java/x/service/B.java", "class B {}\n")
        self.assertEqual(init.detect_profile(self.repo), "spring-gradle")
        paths = init.propose(self.repo)
        proposal = (self.repo / ".harness/_proposal/harness.toml").read_text()
        self.assertIn('profile = "spring-gradle"', proposal)
        self.assertIn("api", proposal)
        self.assertNotIn("[layers.test]", proposal)  # no matching files → layer left out
        init.accept(self.repo)
        first = init.render(self.repo)
        self.assertTrue((self.repo / ".claude/agents/api-engineer.md").exists())
        agents_md = (self.repo / "AGENTS.md").read_text()
        self.assertIn("harness:begin", agents_md)
        mcp = json.loads((self.repo / ".mcp.json").read_text())
        self.assertIn("ahk", mcp["mcpServers"])
        self.assertIn(".harness/features/", (self.repo / ".gitignore").read_text())
        second = init.render(self.repo)
        self.assertTrue(all(action == "unchanged" for _, action in second))
        self.assertTrue(any(action != "unchanged" for _, action in first))

    def test_render_keeps_user_content_outside_markers_and_other_mcp_servers(self):
        self.write("AGENTS.md", "# My notes\nkeep me\n")
        self.write(".mcp.json", json.dumps({"mcpServers": {"other": {"command": "x"}}}))
        self.write(".harness/harness.toml", 'profile = "generic"\n')
        init.render(self.repo)
        self.assertIn("keep me", (self.repo / "AGENTS.md").read_text())
        self.assertIn("other", json.loads((self.repo / ".mcp.json").read_text())["mcpServers"])

    def test_render_replaces_block_whose_begin_marker_text_changed(self):
        old = "<!-- harness:begin (older wording) -->\nold block\n<!-- harness:end -->"
        self.write("AGENTS.md", f"# Notes\n\n{old}\n\ntail\n")
        self.write(".harness/harness.toml", 'profile = "generic"\n')
        init.render(self.repo)
        text = (self.repo / "AGENTS.md").read_text()
        self.assertEqual(text.count("harness:begin"), 1)
        self.assertNotIn("old block", text)
        self.assertIn("tail", text)

    def test_render_keeps_hand_written_agents(self):
        self.write("src/main/java/x/controller/A.java", "class A {}\n")
        self.write(".harness/harness.toml", 'profile = "spring-gradle"\n')
        self.write(".claude/agents/api-engineer.md", "hand written\n")
        actions = dict(init.render(self.repo))
        self.assertEqual(actions[self.repo / ".claude/agents/api-engineer.md"], "kept (not generated)")
        self.assertEqual((self.repo / ".claude/agents/api-engineer.md").read_text(), "hand written\n")

    def test_render_skips_broken_agent_symlink_instead_of_crashing(self):
        self.write("src/main/java/x/controller/A.java", "class A {}\n")
        self.write(".harness/harness.toml", 'profile = "spring-gradle"\n')
        link = self.repo / ".claude/agents/api-engineer.md"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to("../../.agents/agents/api-engineer.md")  # target removed with an old harness
        actions = dict(init.render(self.repo))
        self.assertTrue(actions[link].startswith("skipped (broken symlink"))
        self.assertTrue(link.is_symlink())  # left for the user to fix, not replaced

    def test_local_only_writes_git_exclude_not_gitignore(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.write(".gitignore", "build/\n")
        self.write(".harness/harness.toml", 'profile = "generic"\n[render]\nlocal_only = true\n')
        init.render(self.repo)
        self.assertEqual((self.repo / ".gitignore").read_text(), "build/\n")
        exclude = (self.repo / ".git/info/exclude").read_text()
        self.assertIn("/.harness/", exclude)
        self.assertIn("/AGENTS.md", exclude)
        init.render(self.repo)  # idempotent
        self.assertEqual((self.repo / ".git/info/exclude").read_text(), exclude)


class DoctorInstallTest(TempRepoCase):
    def test_doctor_reports_tier(self):
        report = doctor.run(self.repo)
        self.assertIn("tier", report)
        self.assertTrue(any(c["name"] == "git" and c["ok"] for c in report["checks"]))

    def test_doctor_says_when_the_rag_index_is_empty(self):
        check = lambda: next(c for c in doctor.run(self.repo)["checks"] if c["name"] == "knowledge index")
        (self.home / "rag").mkdir()
        (self.home / "rag" / ".installed").write_text("")
        self.assertFalse(check()["ok"])
        self.assertIn("ahk knowledge index", check()["detail"])
        (self.home / "rag" / "lancedb" / "chunks.lance").mkdir(parents=True)
        self.assertTrue(check()["ok"])

    def test_knowledge_index_syncs_every_scope_directory_that_exists(self):
        from unittest import mock
        from aiharness.knowledge import search
        cfg = config.load(self.repo)
        with mock.patch.object(search.shutil, "which", return_value=None):
            self.assertIn("ahk install rag", search.index(self.repo, cfg))   # not installed: says so, runs nothing
        self.write("docs/a.md", "# A\n")
        (self.home / "rag" / "engineering").mkdir(parents=True)
        (self.home / "rag" / ".installed").write_text("")
        done = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(search.shutil, "which", return_value="/usr/bin/npx"), \
                mock.patch.object(search, "_run", return_value=done) as run:
            report = search.index(self.repo, cfg)
        synced = [c.args[0] for c in run.call_args_list]
        docs, eng = str((self.repo / "docs").resolve()), str((self.home / "rag" / "engineering").resolve())
        self.assertEqual(sorted(c[-1] for c in synced), sorted([docs, eng]))
        for cmd in synced:    # each directory is its own root: a sync never prunes another repository's entries
            self.assertEqual(cmd[cmd.index("sync"):], ["sync", "--base-dir", cmd[-1], cmd[-1]])
        self.assertIn("2 directories", report)
        with mock.patch.object(search.shutil, "which", return_value="/usr/bin/npx"), \
                mock.patch.object(search, "_run", return_value=mock.Mock(returncode=1, stdout="", stderr="boom")):
            with self.assertRaises(ValueError):
                search.index(self.repo, cfg)

    def _rag(self, fail=False):
        """Patch npx: records 'sync <dir>' / 'query' calls; a sync exits 1 when `fail`."""
        from unittest import mock
        from aiharness.knowledge import search
        calls = []

        def fake(cmd, timeout):
            if "sync" in cmd:
                calls.append("sync " + cmd[-1].rsplit("/", 1)[-1])
                if fail:
                    return mock.Mock(returncode=1, stdout="", stderr="boom")
            else:
                calls.append("query")
            return mock.Mock(returncode=0, stdout="[]", stderr="")
        self.enterContext(mock.patch.object(search.shutil, "which", return_value="/usr/bin/npx"))
        self.enterContext(mock.patch.object(search, "_run", side_effect=fake))
        return search, calls

    def test_a_search_syncs_only_directories_whose_files_changed(self):
        import os
        from unittest import mock
        search, calls = self._rag()
        cfg = config.load(self.repo)
        doc = self.write("docs/a.md", "# A\n")
        self.write("notes/n.md", "# N\n")
        (self.home / "rag" / ".installed").parent.mkdir(parents=True)
        (self.home / "rag" / ".installed").write_text("")           # installed, never indexed: the search starts it
        dirs = [self.repo / "docs", self.repo / "notes"]

        def searched():
            del calls[:]
            search._rag_cli("a", dirs, 3, cfg)
            return list(calls)
        self.assertEqual(searched(), ["sync docs", "sync notes", "query"])
        self.assertEqual(searched(), ["query"])                      # nothing changed
        stamp = doc.stat()
        doc.write_text("# B\n")                                      # same size, change time put back (cp -p)…
        os.utime(doc, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(searched(), ["query"])                      # …is the one edit that goes unseen
        doc.write_text("# A longer\n")
        os.utime(doc, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(searched(), ["sync docs", "query"])         # only the directory that changed
        doc.rename(doc.with_name("renamed.md"))
        self.assertEqual(searched(), ["sync docs", "query"])
        (self.repo / "docs" / "renamed.md").unlink()
        self.assertEqual(searched(), ["sync docs", "query"])
        self.write("docs/b.md", "# B\n")
        with mock.patch.dict(os.environ, {"AHK_EVAL": "1"}):         # a replay never touches the shared index
            self.assertEqual(searched(), ["query"])
        del calls[:]
        search._rag_cli("a", [self.repo], 3, cfg)                    # a repository root is never synced unasked
        self.assertEqual(calls, ["query"])

    def test_a_failed_sync_does_not_stop_the_search_is_reported_and_backs_off(self):
        from unittest import mock
        search, calls = self._rag(fail=True)
        cfg = config.load(self.repo)
        doc = self.write("docs/a.md", "# A\n")
        (self.home / "rag" / "lancedb").mkdir(parents=True)
        dirs = [self.repo / "docs"]
        for _ in range(2):                                           # never indexed: the keyword engine answers
            self.assertEqual(search._rag_cli("a", dirs, 3, cfg), (None, "sync_error"))
        self.assertEqual(calls, ["sync docs"])                       # no retry right away
        check = next(c for c in doctor.run(self.repo)["checks"] if c["name"] == "knowledge index")
        self.assertFalse(check["ok"])
        self.assertIn("last sync failed", check["detail"])
        del calls[:]                                                 # doctor ran its own commands
        with mock.patch.object(search.time, "time", return_value=search.time.time() + search.RETRY_AFTER + 1):
            search._rag_cli("a", dirs, 3, cfg)                       # later: tried again
        doc.write_text("# A changed, longer\n")
        search._rag_cli("a", dirs, 3, cfg)                           # the files changed: tried again
        self.assertEqual(calls, ["sync docs", "sync docs"])

    def test_broken_index_state_is_treated_as_none(self):
        search, calls = self._rag()
        cfg = config.load(self.repo)
        self.write("docs/a.md", "# A\n")
        (self.home / "rag" / "lancedb").mkdir(parents=True)
        for junk in ("{trunc", "[1]", '{"x": 3}'):
            (self.home / "rag" / "indexed.json").write_text(junk)
            del calls[:]
            self.assertEqual(search._rag_cli("a", [self.repo / "docs"], 3, cfg), ([], None))
            self.assertEqual(calls, ["sync docs", "query"])

    def test_install_dry_run_lists_steps(self):
        for comp in ("rag", "kev", "graph"):
            steps = install.install(comp, dry_run=True)
            self.assertTrue(steps)
        self.assertIn("kev-0.8b", " ".join(install.kev_serve_cmd(16)))
        self.assertIn("kev-4b", " ".join(install.kev_serve_cmd(32)))


class NotifyTest(TempRepoCase):
    def test_metadata_only_and_flush(self):
        got = []

        def hook(method, body):
            got.append(body)
            return 200, {}

        with FakeServer({"/hook": hook}) as srv:
            os.environ["AHK_SLACK_WEBHOOK"] = f"{srv.url}/hook"
            (self.home / "config.toml").write_text('[override.notify]\ntype = "slack"\n')
            events.emit(self.repo, "verify_failed", feature="PROJ-1", detail="customer email a@b.com in log")
            events.emit(self.repo, "stage_recorded", feature="PROJ-1", stage="story")
            sent = notify.flush(self.repo)
            self.assertEqual(sent, 1)
            self.assertNotIn("a@b.com", json.dumps(got))
            self.assertEqual(notify.flush(self.repo), 0)  # offset remembered
            os.environ.pop("AHK_SLACK_WEBHOOK")


class EvalTest(TempRepoCase):
    def test_metrics_and_regression_run(self):
        events.emit(self.repo, "verify_pass", feature="PROJ-1")
        m = evals.metrics(self.repo)
        self.assertIn("first_pass_verify_rate", m)
        self.write(".harness/evals/tasks.toml", '[[tasks]]\nid = "ok"\ncommand = "true"\n[[tasks]]\nid = "bad"\ncommand = "false"\n')
        result = evals.run(self.repo)
        self.assertEqual({t["id"]: t["passed"] for t in result["tasks"]}, {"ok": True, "bad": False})
        evals.save_baseline(self.repo, result)
        self.write(".harness/evals/tasks.toml", '[[tasks]]\nid = "ok"\ncommand = "false"\n')
        self.assertEqual(evals.run(self.repo)["regressions"], ["ok"])


class HooksTest(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write(".harness/harness.toml", 'profile = "spring-gradle"\n')

    def _call(self, event, payload):
        return hooks.handle(event, {"cwd": str(self.repo), **payload})

    def test_gate_asks_without_judge(self):
        out = self._call("pre-tool", {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}})
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")
        self.assertIsNone(self._call("pre-tool", {"tool_name": "Bash", "tool_input": {"command": "ls"}}))

    def test_protected_path_and_layer_scope(self):
        out = self._call("pre-tool", {"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / ".harness/invariants.md")}})
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        out = self._call("pre-tool", {"tool_name": "Write", "agent_type": "api-engineer",
                                      "tool_input": {"file_path": str(self.repo / "src/main/java/x/service/S.java")}})
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("domain-engineer", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_harness_state_files_are_protected_but_verdicts_are_not(self):
        deny = lambda rel: (self._call("pre-tool", {"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / rel)}})
                            or {}).get("hookSpecificOutput", {}).get("permissionDecision")
        for rel in (".harness/features/PROJ-1/state.json", ".harness/features/PROJ-1/review/history/code-reviewer-001.json",
                    ".harness/ledger.jsonl"):
            self.assertEqual(deny(rel), "deny", rel)
        self.assertIsNone(deny(".harness/features/PROJ-1/review/code-reviewer.json"))

    def test_session_start_and_prompt_signal(self):
        feature.init_feature(self.repo, "PROJ-1")
        out = self._call("session-start", {})
        self.assertIn("PROJ-1", out["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(self._call("prompt-submit", {"prompt": "thanks"}))

    def test_uninitialized_repo_is_noop_and_errors_never_raise(self):
        os.remove(self.repo / ".harness/harness.toml")
        self.assertIsNone(self._call("session-start", {}))
        self.assertIsNone(hooks.handle("pre-tool", {"cwd": "/nonexistent"}))


class McpAndCliTest(TempRepoCase):
    def test_mcp_handshake_and_tool_call(self):
        self.write(".harness/harness.toml", 'profile = "generic"\n')
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "judge_gate", "arguments": {"action": "rm -rf build", "intent": "clean"}}}]
        env = {**os.environ, "PYTHONPATH": str(KIT), "CLAUDE_PROJECT_DIR": str(self.repo)}
        out = subprocess.run([sys.executable, "-m", "aiharness", "mcp"], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                             capture_output=True, text=True, env=env, timeout=30, cwd=self.repo).stdout.splitlines()
        replies = [json.loads(l) for l in out]
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "ai-harness")
        names = {t["name"] for t in replies[1]["result"]["tools"]}
        self.assertTrue({"context_prepare", "knowledge_search", "memory_recall", "judge_gate"} <= names)
        self.assertIn("ask_user", replies[2]["result"]["content"][0]["text"])

    def test_cli_feature_flow(self):
        old_cwd = os.getcwd()
        os.chdir(self.repo)
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                self.assertEqual(cli.main(["init", "--profile", "generic", "--yes"]), 0)
                self.assertEqual(cli.main(["feature-init", "PROJ-1", "--title", "Receipts", "--size", "small"]), 0)
                self.assertEqual(cli.main(["status"]), 0)
                self.assertEqual(cli.main(["record", "PROJ-1", "--stage", "biz-spec"]), 1)  # empty section
        finally:
            os.chdir(old_cwd)
        self.assertIn("PROJ-1", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
