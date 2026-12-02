# Contract — PROJ-1
## Interfaces
`receipt_total(prices: list[int]) -> int`; `render_receipt(prices, currency="EUR") -> str`.
## Compatibility
New functions; nothing existing changes.
## Examples
`render_receipt([1000], "EUR") == "Total: 1000 EUR"`.
## Properties
- PROP-1: `receipt_total(prices)` equals the sum of the prices for any list of non-negative prices, so totals add up across receipts.
- PROP-2: `render_receipt(prices, currency)` ends with the total followed by the currency code, for any prices and currency.
