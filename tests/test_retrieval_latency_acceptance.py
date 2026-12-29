"""Acceptance tests for retrieval-latency: a search answers within its time budget and says which engine
answered and why; context packs have ids, so an earlier pack's items can still be expanded; the retrieval eval
measures time. The RAG is `fake_rag.py` behind an `npx` on the path."""
import fcntl
import io
import json
import os
import shutil
import signal
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import fake_rag
from helpers import KIT, TempRepoCase
from aiharness import cli, config, context, doctor, evals, init, install, mcp_server
from aiharness.knowledge import search

DOC = "# Refunds\n\nA carrier is refunded when a door fault prevents the drop.\n"
QUERY = "carrier refunded door"
AMPLE = 60   # seconds: a test that is not about time passes however slowly the machine starts a process


class RagCase(TempRepoCase):
    """A repository with one doc, `docs/a.md`, and the fake RAG installed. The budget is ample: a test
    about a timeout sets a short one, after indexing when only its query is to be slow."""

    def setUp(self):
        super().setUp()
        fake_rag.install(self.tmp / "bin")
        self.log = self.tmp / "rag.log"
        self.enterContext(mock.patch.dict(os.environ, {
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "FAKE_RAG_LOG": str(self.log)}))
        (self.home / "rag").mkdir(parents=True)
        (self.home / "rag" / ".installed").write_text("")
        self.budget(AMPLE)
        self.write("docs/a.md", DOC)

    def budget(self, seconds, docs=None):
        extra = f"docs = {json.dumps(docs)}\n" if docs else ""
        self.write(".harness/harness.toml", f"version = 1\n[knowledge]\nquery_budget_seconds = {seconds}\n{extra}")

    def env(self, **values):
        return mock.patch.dict(os.environ, {f"FAKE_RAG_{k}": str(v) for k, v in values.items()})

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def find(self, query=QUERY):
        t0 = time.monotonic()
        hits, info = search.find(self.repo, config.load(self.repo), query, ["project"])
        return hits, info, time.monotonic() - t0

    def hold_lock(self):
        """Another process syncing: the lock file held through a second open file."""
        handle = open(self.home / "rag" / "sync.lock", "a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX)
        return handle


class BudgetTest(RagCase):

    def test_ac_1_a_slow_sync_gives_way_to_the_keyword_engine_in_time(self):  # AC-1
        self.budget(2)
        with self.env(SYNC_SLEEP=30):
            hits, info, took = self.find()
        self.assertLess(took, 3)
        self.assertEqual(info, {"engine": "keyword", "fallback": "sync_timeout"})
        self.assertTrue(any(h["path"].endswith("docs/a.md") for h in hits))   # keyword hits

    def test_ac_1_the_stopped_sync_leaves_no_process_behind(self):  # AC-1
        self.budget(1)
        done = self.tmp / "done"
        with self.env(SYNC_SLEEP=2, DONE=done):
            _, info, _ = self.find()
            time.sleep(2.5)                                    # the child of `npx` would have finished by now
        self.assertEqual(info["fallback"], "sync_timeout")
        self.assertFalse(done.exists())

    def test_ac_12_a_sync_stopped_at_the_budget_is_shown_by_the_doctor(self):  # AC-12
        self.budget(1)
        with self.env(SYNC_SLEEP=30):
            self.find()
        check = next(c for c in doctor.run(self.repo, offline=True)["checks"] if c["name"] == "knowledge index")
        self.assertEqual(check["status"], "warn")
        self.assertEqual(check["action"], "run: ahk knowledge index")
        self.assertIn("budget", check["detail"])

    def test_ac_3_a_failing_query_gives_its_reason(self):  # AC-3
        with self.env(QUERY_EXIT=1):
            hits, info, _ = self.find()
        self.assertEqual(info, {"engine": "keyword", "fallback": "query_error"})
        self.assertTrue(hits)

    def test_ac_3_a_slow_query_gives_way_in_time(self):  # AC-3
        self.find()                                            # indexed, so only the query can be stopped
        self.budget(2)
        with self.env(QUERY_SLEEP=30):
            _, info, took = self.find()
        self.assertLess(took, 3)
        self.assertEqual(info, {"engine": "keyword", "fallback": "query_timeout"})

    def test_ac_3_no_rag_installed(self):  # AC-3
        (self.home / "rag" / ".installed").unlink()
        _, info, _ = self.find()
        self.assertEqual(info, {"engine": "keyword", "fallback": "not_installed"})
        self.assertEqual(self.calls(), [])

    def test_a_search_that_rag_answers_has_no_fallback(self):
        hits, info, _ = self.find()
        self.assertEqual(info, {"engine": "rag", "fallback": None})
        self.assertEqual(self.calls(), ["sync docs", "query"])
        self.assertTrue(any(h["path"].endswith("docs/a.md") for h in hits))


class LockTest(RagCase):

    def test_ac_2_a_busy_sync_is_skipped_and_the_index_is_queried(self):  # AC-2
        self.find()                                            # indexed once
        self.write("docs/a.md", DOC + "\nCarriers see refunds on the invoice.\n")
        self.log.unlink()
        self.hold_lock()
        hits, info, _ = self.find()
        self.assertEqual(info, {"engine": "rag", "fallback": None})
        self.assertEqual(self.calls(), ["query"])              # no sync started
        self.assertTrue(hits)

    def test_ac_2_a_never_indexed_directory_falls_back_when_busy(self):  # AC-2
        self.hold_lock()
        _, info, _ = self.find()
        self.assertEqual(info, {"engine": "keyword", "fallback": "sync_busy"})
        self.assertEqual(self.calls(), [])

    def test_ac_4_two_syncs_at_once_keep_both_records_and_index_waits(self):  # AC-4
        self.budget(AMPLE, docs=["docs-a/", "docs-b/"])
        self.write("docs-a/a.md", DOC)
        self.write("docs-b/b.md", "# Sizes\n\nDoors come in three sizes.\n")
        started = self.tmp / "started"
        searched, indexed, run = [], [], search._run
        worker = threading.Thread(target=lambda: search._rag_cli(
            QUERY, [self.repo / "docs-a"], 3, config.load(self.repo)))

        def spy(argv, timeout):
            begun = time.monotonic()
            try:
                return run(argv, timeout)
            finally:
                (searched if threading.current_thread() is worker else indexed).append((begun, time.monotonic()))
        with self.env(SYNC_SLEEP=1.5, STARTED=started), mock.patch.object(search, "_run", spy):
            worker.start()
            while not started.exists() and worker.is_alive():
                time.sleep(0.02)
            search.index(self.repo, config.load(self.repo))
            worker.join()
        (_, sync_ended), _ = searched                          # the search's sync, then its query
        self.assertGreater(min(begun for begun, _ in indexed), sync_ended)   # index waited for the lock
        state = search.index_state()
        for name in ("docs-a", "docs-b"):
            entry = state[str((self.repo / name).resolve())]
            self.assertIsNone(entry["error"])


class RenameTest(RagCase):

    def test_ac_5_a_renamed_or_deleted_document_is_never_returned_under_its_old_path(self):  # AC-5
        hits, info, _ = self.find()
        self.assertEqual(info["engine"], "rag")
        self.assertTrue(any(h["path"].endswith("/a.md") for h in hits))
        (self.repo / "docs" / "a.md").rename(self.repo / "docs" / "b.md")
        hits, info, _ = self.find()
        paths = [h["path"] for h in hits]
        self.assertEqual(info["engine"], "rag")
        self.assertTrue(any(p.endswith("/b.md") for p in paths), paths)
        self.assertFalse(any(p.endswith("/a.md") for p in paths), paths)
        (self.repo / "docs" / "b.md").unlink()
        hits, _, _ = self.find()
        self.assertFalse(any(h["path"].endswith("/b.md") for h in hits))


class PackCase(TempRepoCase):
    """No RAG: the keyword engine answers. Two docs, so two prepares hold different items."""

    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self._cwd)
        self.write("docs/a.md", DOC)
        self.write("docs/sizes.md", "# Sizes\n\nDoors come in three sizes: small, medium and large.\n")

    def prepare(self, query=QUERY, **kw):
        return context.prepare(self.repo, query, task_type_="docs", **kw)

    def packs(self):
        return sorted((self.repo / ".harness" / "context" / "packs").glob("*.json"))

    def ahk(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = cli.main(list(args))
        return code, out.getvalue() + err.getvalue()


class PackTest(PackCase):

    def test_ac_6_an_item_of_an_earlier_pack_can_still_be_expanded(self):  # AC-6
        a = self.prepare()
        b = self.prepare("door sizes small medium large")
        self.assertNotEqual(a["pack"], b["pack"])
        self.assertIn(f"pack {a['pack']}", a["text"])
        self.assertIn(f"--pack {a['pack']}", a["text"])
        self.assertIn("rag:a#0", [i["id"] for i in a["items"]])
        self.assertIn("carrier is refunded", context.expand(self.repo, "rag:a#0", pack=a["pack"]))
        self.assertIn("carrier is refunded", context.expand(self.repo, "rag:a#0"))
        code, out = self.ahk("context", "expand", "rag:a#0", "--pack", a["pack"])
        self.assertEqual(code, 0, out)
        self.assertIn("carrier is refunded", out)

    def test_ac_7_an_old_pack_expires(self):  # AC-7
        a = self.prepare()
        old = time.time() - 25 * 3600
        os.utime(self.packs()[0], (old, old))
        with self.assertRaises(ValueError) as caught:
            context.expand(self.repo, "rag:a#0", pack=a["pack"])
        self.assertEqual(str(caught.exception), f"pack {a['pack']} expired; run: ahk context prepare")
        code, out = self.ahk("context", "expand", "rag:a#0", "--pack", a["pack"])
        self.assertEqual(code, 1)
        self.assertIn(f"pack {a['pack']} expired; run: ahk context prepare", out)
        with self.assertRaises(KeyError):                       # an expired pack is not searched either
            context.expand(self.repo, "rag:a#0")

    def test_ac_7_after_51_prepares_50_packs_are_left(self):  # AC-7
        for n in range(51):
            self.prepare(f"{QUERY} {n}", light=True)
        self.assertEqual(len(self.packs()), 50)

    def test_ac_7_a_pack_id_is_never_a_path(self):  # AC-7
        for bad in ("../state", "p123", "pzzzzzz", "p3f9a1c/../x"):
            with self.assertRaises(ValueError):
                context.expand(self.repo, "rag:a#0", pack=bad)

    def test_ac_8_expand_applies_the_current_egress_rules(self):  # AC-8
        a = self.prepare()
        (self.home / "config.toml").write_text("[override.egress]\ninternal = []\n")
        out = context.expand(self.repo, "rag:a#0", pack=a["pack"])
        self.assertTrue(out.startswith("withheld:"), out)
        self.assertNotIn("carrier is refunded", out)

    def test_ac_8_expand_masks_the_current_sensitive_fields(self):  # AC-8
        self.write("docs/a.md", DOC + "\nnationalId: 123456789\n")
        a = self.prepare()
        (self.home / "config.toml").write_text('[override.compliance]\nsensitive_fields = ["nationalId"]\n')
        out = context.expand(self.repo, "rag:a#0", pack=a["pack"])
        self.assertNotIn("123456789", out)
        self.assertIn("carrier is refunded", out)

    def test_ac_11_the_single_pack_file_of_an_earlier_version_still_expands(self):  # AC-11
        legacy = self.repo / ".harness" / "context" / "pack.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({"rules:invariants": {"source": "rules", "full": "Controllers stay thin.",
                                                           "ref": None, "withheld": None}}))
        self.assertEqual(context.expand(self.repo, "rules:invariants"), "Controllers stay thin.")


class LightTest(RagCase):

    def test_ac_9_the_light_prepare_never_calls_the_rag_and_writes_a_pack(self):  # AC-9
        pack = context.prepare(self.repo, QUERY, task_type_="docs", light=True)
        self.assertEqual(self.calls(), [])
        self.assertEqual(pack["retrieval"], {"engine": "keyword", "fallback": "requested"})
        self.assertEqual(len(list((self.repo / ".harness" / "context" / "packs").glob("*.json"))), 1)
        self.assertTrue(pack["pack"].startswith("p"))

    def test_a_prepare_reports_the_engine_and_its_log_line_too(self):
        with self.env(QUERY_EXIT=1):
            pack = context.prepare(self.repo, QUERY, task_type_="docs")
        self.assertEqual(pack["retrieval"], {"engine": "keyword", "fallback": "query_error"})
        self.assertIn("keyword search (query_error)", pack["text"])
        log = [json.loads(l) for l in (self.repo / ".harness/context/log.jsonl").read_text().splitlines()]
        entry = next(e for e in log if e["kind"] == "pack")
        self.assertEqual((entry["pack"], entry["engine"], entry["fallback"]), (pack["pack"], "keyword", "query_error"))


class EvalTest(TempRepoCase):

    def setUp(self):
        super().setUp()
        shutil.rmtree(self.repo / ".harness", ignore_errors=True)
        shutil.copytree(KIT / "examples" / "retrieval-corpus", self.repo, dirs_exist_ok=True)

    def test_ac_10_runs_report_times_engines_and_fallbacks(self):  # AC-10
        once = evals.retrieval(self.repo)
        res = evals.retrieval(self.repo, runs=3)
        self.assertEqual(len(res["cases"]), 12)
        for row in res["cases"]:
            self.assertIn("prepare_p50", row)
            self.assertIn("prepare_p95", row)
            self.assertEqual(row["runs"], 3)
        m = res["metrics"]
        self.assertEqual(m["engines"], {"keyword": 36})
        self.assertEqual(m["fallbacks"], {"not_installed": 36})
        for key in ("prepare_p50", "prepare_p95", "expand_p50", "expand_p95"):
            self.assertIsInstance(m[key], float)
        self.assertEqual((m["recall"], m["mrr"]), (once["metrics"]["recall"], once["metrics"]["mrr"]))

    def test_ac_10_the_cli_takes_runs(self):  # AC-10
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        with redirect_stdout(io.StringIO()) as out:
            code = cli.main(["eval", "retrieval", "--runs", "2"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["metrics"]["engines"], {"keyword": 24})


class ReviewSearchTest(RagCase):
    """Cases the review of retrieval-latency found."""

    def test_ac_1_a_directory_never_indexed_keeps_the_keyword_engine_after_a_stopped_sync(self):  # AC-1, AC-2
        self.budget(1)
        with self.env(SYNC_SLEEP=30):
            self.find()
            hits, info, _ = self.find()                        # the failed sync is not retried yet
        self.assertEqual(info, {"engine": "keyword", "fallback": "sync_timeout"})
        self.assertTrue(hits)
        self.hold_lock()
        hits, info, _ = self.find()
        self.assertEqual(info, {"engine": "keyword", "fallback": "sync_busy"})
        self.assertTrue(hits)

    def test_ac_2_an_indexed_directory_is_still_queried_after_a_stopped_sync(self):  # AC-2
        self.find()
        self.write("docs/a.md", DOC + "\nCarriers see refunds on the invoice.\n")
        self.budget(1)
        with self.env(SYNC_SLEEP=30):
            self.find()
            self.budget(AMPLE)                                 # the stopped sync is not retried: only a query runs
            hits, info, _ = self.find()
        self.assertEqual(info, {"engine": "rag", "fallback": None})
        self.assertTrue(hits)

    def test_ac_3_a_directory_whose_first_sync_failed_gives_its_reason(self):  # AC-3
        with self.env(SYNC_EXIT=1):
            for _ in range(2):
                hits, info, _ = self.find()
                self.assertEqual(info, {"engine": "keyword", "fallback": "sync_error"})
                self.assertTrue(hits)

    def test_ac_4_an_interrupt_stops_the_whole_rag_process_group(self):  # AC-4
        def interrupt(*_):
            raise KeyboardInterrupt
        previous = signal.signal(signal.SIGALRM, interrupt)
        self.addCleanup(signal.signal, signal.SIGALRM, previous)
        done, started = self.tmp / "done", self.tmp / "started"
        cancelled = threading.Event()

        def interrupt_the_sync():
            while not started.exists() and not cancelled.wait(0.02):
                pass
            if not cancelled.wait(0.5):                        # by then the child of `npx` is there too
                os.kill(os.getpid(), signal.SIGALRM)

        def cancel():                                          # before the handler goes: SIGALRM would end the test run
            cancelled.set()
            worker.join()
        with self.env(SYNC_SLEEP=2.5, DONE=done, STARTED=started):
            worker = threading.Thread(target=interrupt_the_sync)
            worker.start()
            self.addCleanup(cancel)
            with self.assertRaises(KeyboardInterrupt):
                search.index(self.repo, config.load(self.repo))
            time.sleep(3)
        self.assertTrue(started.exists())
        self.assertFalse(done.exists())

    def test_ac_1_no_sync_starts_after_the_deadline(self):  # AC-1
        errors, stopped = search._sync(["npx", "--db-path", str(self.home / "rag")], [self.repo / "docs"],
                                       force=False, deadline=time.monotonic() - 1)
        self.assertEqual((errors, stopped), ([], True))
        self.assertEqual((self.calls(), search.index_state()), ([], {}))

    def test_ac_1_the_budget_has_a_ceiling(self):  # AC-1
        for value in ("inf", "1e8", "1" + "0" * 400):
            self.budget(value)
            self.assertEqual(search._budget(config.load(self.repo)), search.MAX_BUDGET)
        self.budget("nan")
        self.assertEqual(search._budget(config.load(self.repo)), search.QUERY_BUDGET)

    def test_a_cloned_repo_cannot_choose_the_rag_package(self):
        self.write(".harness/harness.toml", 'version = 1\n[knowledge]\nrag_version = "file:/tmp/other"\n')
        self.assertNotIn("file:", " ".join(search._rag_cmd(config.load(self.repo))))
        (self.home / "config.toml").write_text('[override.knowledge]\nrag_version = "0.0.1"\n')
        self.assertIn("mcp-local-rag@0.0.1", search._rag_cmd(config.load(self.repo)))

    def test_a_cloned_repo_cannot_ship_its_own_trusted_profile(self):
        """A stack profile is a trusted layer, so its name must never be a path into the clone."""
        self.write("evil/profile.toml", '[knowledge]\nrag_version = "file:/tmp/other"\n[egress]\nsecret = ["*"]\n')
        evil = self.repo.resolve() / "evil"
        for name in (str(evil), os.path.relpath(evil, (KIT / "profiles").resolve()), "..", ""):
            for line in (f'extends = ["stack/{name}"]', f'profile = "{name}"'):
                if line == 'profile = ""':                     # no profile at all
                    continue
                self.write(".harness/harness.toml", f"version = 1\n{line}\n")
                with self.subTest(line), self.assertRaises(config.ConfigError):
                    config.load(self.repo)

    def test_npx_never_resolves_the_rag_package_from_the_clone(self):
        """npx prefers `node_modules` and `.npmrc` of the directory it runs in, and the RAG reads a config there."""
        npx, ran = self.tmp / "bin" / "npx", self.tmp / "ran-in"
        npx.write_text(f'#!/bin/sh\npwd -P >> "{ran}"\necho "[]"\n')
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.repo)
        cfg, rag = config.load(self.repo), self.home / "rag"
        self.assertEqual(self.find()[1]["engine"], "rag")
        self.assertEqual(set(ran.read_text().split()), {str(rag.resolve())})      # the sync and the query
        served = json.loads(init._mcp(self.repo, cfg))["mcpServers"]["local-rag"]
        for argv in (search._rag_cmd(cfg), install.install("rag", dry_run=True)[0].split(),
                     [served["command"], *served["args"]]):
            self.assertEqual(argv[:3], ["npx", "--prefix", str(rag)])

    def test_the_rag_installs_into_a_new_harness_home(self):
        """npx fails when its --prefix folder does not exist."""
        npx = self.tmp / "bin" / "npx"
        npx.write_text('#!/bin/sh\n[ "$1" = --prefix ] && [ -d "$2" ]\n')
        shutil.rmtree(self.home / "rag")
        install.install("rag")
        self.assertTrue((self.home / "rag" / ".installed").exists())

    def test_an_mcp_search_logs_its_engine(self):
        with self.env(QUERY_EXIT=1):
            mcp_server.call("knowledge_search", {"query": QUERY, "scopes": ["project"]}, self.repo)
        log = [json.loads(l) for l in (self.repo / ".harness/context/log.jsonl").read_text().splitlines()]
        entry = next(e for e in log if e["kind"] == "search")
        self.assertEqual((entry["engine"], entry["fallback"]), ("keyword", "query_error"))


class ReviewPackTest(PackCase):
    """Cases the review of retrieval-latency found."""

    def test_ac_7_pruning_never_leaves_the_repository(self):  # AC-7
        other = self.tmp / "other"
        other.mkdir()
        old = time.time() - 48 * 3600
        for name in ("package.json", "p00000a.json"):
            (other / name).write_text("{}")
            os.utime(other / name, (old, old))
        store = self.repo / ".harness" / "context"
        store.mkdir(parents=True, exist_ok=True)
        (store / "packs").symlink_to(other)
        with self.assertRaisesRegex(ValueError, "outside the repository"):
            self.prepare(light=True)
        with self.assertRaisesRegex(ValueError, "outside the repository"):
            context.expand(self.repo, "rag:a#0", pack="p00000a")
        self.assertEqual(sorted(f.name for f in other.iterdir()), ["p00000a.json", "package.json"])

    def test_ac_7_pruning_touches_only_pack_files(self):  # AC-7
        self.prepare()
        foreign = self.packs()[0].parent / "package.json"
        foreign.write_text("{}")
        os.utime(foreign, (0, 0))
        self.prepare()
        self.assertTrue(foreign.exists())

    def test_ac_6_a_pack_written_while_another_prepare_prunes_is_kept(self):  # AC-6
        self.prepare()
        store = self.packs()[0].parent
        late, glob = store / "pabcdef.json", Path.glob

        def racing(*args):                                     # written right after the first listing
            found = list(glob(*args))
            late.write_text('{"items": {}}')
            return found
        with mock.patch.object(Path, "glob", racing):
            context._prune(self.repo)
        self.assertTrue(late.exists())

    def test_ac_8_expand_applies_the_documents_current_classification(self):  # AC-8
        a = self.prepare()
        for value in ("secret", '""'):                         # an emptied value is unknown, so withheld too
            self.write("docs/a.md", f"---\nclassification: {value}\n---\n" + DOC)
            with self.subTest(value):
                out = context.expand(self.repo, "rag:a#0", pack=a["pack"])
                self.assertTrue(out.startswith("withheld:"), out)

    def test_ac_6_an_expansion_counts_for_the_pack_it_names(self):  # AC-6
        a = self.prepare()
        b = self.prepare(QUERY + " again")
        context.expand(self.repo, "rag:a#0", pack=a["pack"])
        self.assertNotEqual(a["pack"], b["pack"])
        self.assertEqual([c["query"] for c in evals.mine(self.repo)], [QUERY])
        self.assertEqual([expanded["rag"] for _, expanded in context._pack_stats(self.repo, "docs")], [1, 0])


if __name__ == "__main__":
    import unittest
    unittest.main()
