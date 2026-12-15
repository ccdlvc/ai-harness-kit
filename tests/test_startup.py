"""Start-up cost: every hook pays it on every tool call."""
import subprocess
import sys
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
PROBE = ("import sys, aiharness.cli, aiharness.hooks\n"
         "print(','.join(m for m in ('ssl', 'socket', 'http.server', 'email.parser') if m in sys.modules))\n"
         "import urllib.request, urllib.error, http.client\n"
         "assert callable(urllib.request.urlopen) and issubclass(http.client.HTTPException, Exception)\n"
         "assert sys.modules['urllib.request'].__class__.__name__ == 'module'\n"
         "from aiharness import util\n"
         "from aiharness.judge import kev\n"
         "assert util._opener() is util._opener() and kev._direct() is kev._direct()\n")

PATCH = ("import aiharness, urllib.request, http.client\n"
         "from unittest import mock\n"
         "from aiharness.judge import kev\n"
         "held = urllib.request\n"
         "with mock.patch('urllib.request.urlopen', return_value='fake') as m:\n"
         "    assert kev.open_url('http://example.invalid/', 1) == 'fake' and m.called\n"
         "with mock.patch.object(held, 'urlopen', return_value='fake2'):\n"
         "    assert kev.open_url('http://example.invalid/', 1) == 'fake2'\n"
         "assert urllib.request.urlopen.__name__ == 'urlopen'\n")


class StartupTest(unittest.TestCase):
    def test_importing_the_cli_does_not_load_the_network_stack_and_it_still_works_on_first_use(self):
        out = subprocess.run([sys.executable, "-c", PROBE], cwd=KIT, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "")

    def test_patching_a_module_that_has_not_loaded_yet_reaches_the_real_one(self):
        out = subprocess.run([sys.executable, "-c", PATCH], cwd=KIT, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
