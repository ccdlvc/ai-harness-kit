"""Synthetic sample service used by the kit's golden replay. Not a real product."""


def receipt_total(prices: list) -> int:
    """AC-1: total is the sum of item prices in minor units."""
    return sum(prices)


def render_receipt(prices: list, currency: str = "EUR") -> str:
    """AC-2: the receipt shows the total with its currency code."""
    return f"Total: {receipt_total(prices)} {currency}"
