def total(items, tax_rate):
    """Sum of the item prices with the tax rate of the order."""
    return round(sum(items) * (1 + tax_rate), 2)
