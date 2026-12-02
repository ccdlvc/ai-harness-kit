# Contract — PROJ-1
## Interfaces
`receipt_total(prices: list[int]) -> int`; `render_receipt(prices: list[int], currency: str = "EUR") -> str`.
## Compatibility
New functions; nothing existing changes.
## Examples
`render_receipt([1000], "EUR") == "Total: 1000 EUR"`.
## Edge Cases
| Id | Input | Expected |
|---|---|---|
| EDGE-1 | prices = [] (an empty receipt) | total 0, "Total: 0 EUR" |
| EDGE-2 | a price of 0 among the prices | counts as 0 |
| EDGE-3 | a negative price | raises ValueError |
| EDGE-4 | currency "", "eur", "EURO" or "E1R" (not three capital letters) | raises ValueError |
## Properties
- PROP-1: `receipt_total(prices)` equals the sum of the prices for any list of non-negative prices, so totals add up across receipts.
- PROP-2: `render_receipt(prices, currency)` ends with the total followed by the currency code, for any prices and currency.
