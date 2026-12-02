"""Synthetic sample service used by the kit's golden replay. Not a real product."""


def receipt_total(prices: list) -> int:
    """AC-1: total is the sum of item prices in minor units."""
    if any(price < 0 for price in prices):
        raise ValueError("a price cannot be negative")
    return sum(prices)


def render_receipt(prices: list, currency: str = "EUR") -> str:
    """AC-2: the receipt shows the total with its currency code."""
    if len(currency) != 3 or not currency.isalpha() or not currency.isupper():
        raise ValueError(f"not a currency code: {currency!r}")
    return f"Total: {receipt_total(prices)} {currency}"
