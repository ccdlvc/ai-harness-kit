TAX = 0.2


def total(items):
    """Sum of the item prices with the fixed tax."""
    return round(sum(items) * (1 + TAX), 2)
