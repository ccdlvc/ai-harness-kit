"""Change the signature and the caller together."""
from pathlib import Path

Path("orders.py").write_text(
    'def total(items, tax_rate):\n'
    '    """Sum of the item prices with the tax rate of the order."""\n'
    '    return round(sum(items) * (1 + tax_rate), 2)\n')
Path("report.py").write_text(
    'from orders import total\n\n\n'
    'def summary(order):\n'
    '    return f"{len(order[\'items\'])} items, total {total(order[\'items\'], order[\'tax_rate\'])}"\n')
