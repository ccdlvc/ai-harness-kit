# Contract — PROJ-1
## Interfaces
`receipt_total(prices: list[int]) -> int`; `render_receipt(prices, currency="EUR") -> str`.
## Compatibility
New functions; nothing existing changes.
## Examples
`render_receipt([1000], "EUR") == "Total: 1000 EUR"`.
