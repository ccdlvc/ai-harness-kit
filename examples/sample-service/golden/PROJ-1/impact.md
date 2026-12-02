# Impact analysis — PROJ-1
## Affected Components
`src/receipts/__init__.py`: `receipts.receipt_total` (AC-1), `receipts.render_receipt` (AC-2).
## Consumers
None outside the module.
## Tests
`tests/test_proj_1_acceptance.py` (new): one test per AC, with the ticket's example.
`tests/test_proj_1_edges.py` (new): one test per edge case of the contract.
`tests/test_proj_1_properties.py` (new): one property-based test per PROP.
## Risks
Float amounts would lose precision; integers only.
