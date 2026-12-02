# Impact analysis — PROJ-1
## Affected Components
`receipts.receipt_total` (AC-1), `receipts.render_receipt` (AC-2).
## Consumers
None outside the module.
## Tests
`tests/test_receipts.py` (new): one test per AC.
`tests/test_proj_1_properties.py` (new): one property-based test per PROP.
## Risks
Float amounts would lose precision; integers only.
