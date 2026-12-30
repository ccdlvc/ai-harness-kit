"""Acceptance tests for swap-stale-bytecode: a swapped or restored file is newer than the version it replaces, also
when another process wrote that version, so Python never runs the bytecode of the version before."""
import os
import time
import unittest
from unittest import mock

import test_proof_tests
from aiharness import feature, inplace, redgreen

CLOCK = 1900000000
BEFORE, AFTER = "def add(a, b):\n    return a - b\n", "def add(a, b):\n    return a + b\n"     # the same length


class SwapStaleBytecodeAcceptance(test_proof_tests.TestsCase):

    def setUp(self):
        environ = {k: v for k, v in os.environ.items() if k not in ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX")}
        self.enterContext(mock.patch.dict(os.environ, environ, clear=True))        # the suites write bytecode
        super().setUp()
        self.write("calc.py", BEFORE)
        self.commit_all("subtracts")
        feature.init_feature(self.repo, "F2", title="Add", size="small")
        self.enterContext(mock.patch.object(inplace, "time", mock.Mock(wraps=time, time=lambda: float(CLOCK))))

    def dated(self, seconds):
        os.utime(self.repo / "calc.py", (seconds, seconds))

    def date(self):
        return int((self.repo / "calc.py").stat().st_mtime)

    def test_ac_1_the_red_run_never_uses_the_bytecode_of_the_green_run(self):  # AC-1
        self.write("calc.py", AFTER)
        self.write("tests/test_calc.py", test_proof_tests.TEST)
        for left_at in (1900000001, 1900000001.7, 1900000005):     # as an earlier `ahk tests` process left the file
            with self.subTest(left_at):
                inplace._TICKS.clear()                                             # a new process remembers nothing
                self.dated(left_at)
                record = redgreen.prove(self.repo, "F2")
                self.assertEqual((record["green"], record["red"]), ("pass", "fail"))

    def test_ac_2_a_file_restored_by_another_process_is_newer_than_the_swapped_one(self):  # AC-2
        self.dated(CLOCK)
        with inplace.swapped(self.repo, {"calc.py": AFTER.encode()}):
            self.assertEqual(self.date(), 1900000001)
            inplace._TICKS.clear()                                                 # the restore runs in a new process
        self.assertEqual((self.repo / "calc.py").read_text(), BEFORE)
        self.assertEqual(self.date(), 1900000002)

    def test_ac_2_a_file_the_swap_deleted_comes_back_newer_than_it_was(self):  # AC-2
        self.dated(1900000005)
        with inplace.swapped(self.repo, {"calc.py": None}):
            self.assertFalse((self.repo / "calc.py").exists())
        self.assertEqual((self.repo / "calc.py").read_text(), BEFORE)
        self.assertEqual(self.date(), 1900000006)

    def test_ac_1_an_old_file_is_dated_ahead_of_the_clock(self):  # AC-1
        self.dated(1500000000)
        with inplace.swapped(self.repo, {"calc.py": AFTER.encode()}):
            self.assertEqual(self.date(), 1900000001)

    def test_ac_1_a_file_only_the_swap_writes_is_newer_each_time(self):  # AC-1
        dates = []
        for text in (BEFORE, AFTER):                   # absent in between, so no version on disk says how new to be
            with inplace.swapped(self.repo, {"extra.py": text.encode()}):
                dates.append(int((self.repo / "extra.py").stat().st_mtime))
            self.assertFalse((self.repo / "extra.py").exists())
        self.assertEqual(dates, [1900000001, 1900000002])


if __name__ == "__main__":
    unittest.main()
