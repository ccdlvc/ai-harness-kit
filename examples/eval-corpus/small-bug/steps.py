"""Fix the one function."""
from pathlib import Path

Path("pricing.py").write_text(
    'def discount(total, percent):\n'
    '    """The price after a percentage discount."""\n'
    '    return total - total * percent / 100\n')
