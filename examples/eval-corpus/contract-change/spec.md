`total(items, tax_rate)` replaces `total(items)`: the caller names the tax rate, there is no default.

- AC-1: items of 10 and 20 with a tax rate of 0.1 total 33.0.
- AC-2: `total(items)` without a tax rate is a `TypeError`.
- AC-3: the summary line of the report uses the rate of the order: for the same items at 0.1 it reads
  `2 items, total 33.0`.
