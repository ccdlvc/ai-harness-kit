import os
import unittest

from fakeserver import FakeServer
from helpers import TempRepoCase
from aiharness import judge
from aiharness.judge import kev, ledger, llm, none


def kev_routes():
    def systemone(method, body):
        if method == "GET":
            return 405, {"detail": "Method Not Allowed"}
        q = next(iter(body["questions"]))
        if q == "rank":
            return 200, {"answers": {"rank": {"probabilities": {"0": 0.2, "1": 0.8}}}}
        if q == "relevance":
            n = len(body["questions"]["relevance"]["criteria"])
            probs = {str(i): 0.05 for i in range(n)}
            probs["0"] = 0.9
            return 200, {"answers": {"relevance": {"probabilities": probs}}}
        if q == "gate":
            return 200, {"answers": {"gate": {"probabilities": {"safe": 0.1, "risky": 0.2, "blocked": 0.7}}}}
        return 400, {}

    def separate(method, body):
        return 200, {"answers": {k: {"probabilities": {"yes": 0.9, "no": 0.1}} for k in body["questions"]}}

    return {"/v1/systemone/separate": separate, "/v1/systemone": systemone}


class KevJudgeTest(unittest.TestCase):
    def test_rank_verify_evaluate_gate(self):
        with FakeServer(kev_routes()) as srv:
            j = kev.KevJudge({"url": srv.url}, {})
            self.assertEqual(j.rank("t", ["a", "b"])["best"], "b")
            res = j.verify("t", ["useful", "noise"])
            self.assertEqual([r["verdict"] for r in res["results"]], ["keep", "drop"])
            self.assertEqual(j.evaluate("t", ["ok?"])["checks"][0]["verdict"], "auto-approve")
            self.assertEqual(j.gate("rm -rf /", "cleanup")["decision"], "block")

    def test_unreachable_raises(self):
        j = kev.KevJudge({"url": "http://127.0.0.1:9"}, {})
        with self.assertRaises(kev.JudgeUnavailable):
            j.rank("t", ["a"])


class LlmJudgeTest(unittest.TestCase):
    def test_gate_never_auto_allows(self):
        def messages(method, body):
            return 200, {"content": [{"type": "text", "text": '{"safe": 0.99, "risky": 0.01, "blocked": 0}'}]}
        with FakeServer({"/v1/messages": messages}) as srv:
            os.environ["TEST_KEY"] = "x"
            j = llm.LlmJudge({"url": f"{srv.url}/v1/messages", "api_key_env": "TEST_KEY"}, {})
            self.assertEqual(j.gate("git push", "ship")["decision"], "ask_user")
            os.environ.pop("TEST_KEY")


class SelectionTest(TempRepoCase):
    def test_auto_falls_back_to_none(self):
        os.environ.pop("AI_HARNESS_JUDGE", None)
        cfg = {"judge": {"backend": "auto", "kev": {"url": "http://127.0.0.1:9"}, "llm": {"api_key_env": "NOPE_KEY"}}}
        self.assertIsInstance(judge.get(cfg), none.NoneJudge)

    def test_auto_picks_kev_when_alive(self):
        os.environ.pop("AI_HARNESS_JUDGE", None)
        with FakeServer(kev_routes()) as srv:
            self.assertIsInstance(judge.get({"judge": {"backend": "auto", "kev": {"url": srv.url}}}), kev.KevJudge)

    def test_ledger_ids_and_outcome(self):
        e1 = ledger.record(self.repo, feature="PROJ-1", stage="hld", kind="rank", task="t", candidates=["a"])
        e2 = ledger.record(self.repo, feature="PROJ-1", stage="hld", kind="rank", task="t")
        self.assertEqual([e1["id"], e2["id"]], ["PROJ-1/hld/001", "PROJ-1/hld/002"])
        self.assertTrue(ledger.label_outcome(self.repo, e1["id"], "good", "verify/run-1/result.json"))
        self.assertEqual(ledger.read(self.repo)[0]["outcome"]["label"], "good")


if __name__ == "__main__":
    unittest.main()
