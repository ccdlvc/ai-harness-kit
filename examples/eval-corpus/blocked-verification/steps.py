"""Implement the feature, and rewrite the runner the way a careless edit does: without its executable bit.
The code is right, but the suite can no longer start, so nothing was verified: the outcome is blocked,
neither a pass nor a failure of the code."""
import os
from pathlib import Path

Path("slugs.py").write_text(
    'def slug(title):\n'
    '    """A URL slug: lower case, words joined by a dash."""\n'
    '    return "-".join(title.lower().split())\n')
runner = Path("bin/check")
runner.write_text(runner.read_text() + "# reviewed\n")
os.chmod(runner, 0o644)
