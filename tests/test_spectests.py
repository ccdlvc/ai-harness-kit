"""Gates for spec-first tests: edge cases and contract tests declared, written, and acceptance tests that state
the ticket's example values."""
from decimal import Decimal

from test_scaffold import ScaffoldCase
from aiharness import declared, spectests, testaudit


class ParametersTest(ScaffoldCase):
    def test_signatures_in_each_language(self):
        cases = {
            "`receipt_total(prices: list[int]) -> int`; `render_receipt(prices, currency=\"EUR\") -> str`":
                [("receipt_total", "prices", "list[int]"), ("render_receipt", "prices", ""),
                 ("render_receipt", "currency", "")],
            "`total(prices: number[], currency?: string, onDone: (x: number) => void): number`":
                [("total", "prices", "number[]"), ("total", "currency", "string"), ("total", "onDone", "(x: number) => void")],
            "```java\npublic int total(List<Integer> prices, final String currency)\n```":
                [("total", "prices", "List<Integer>"), ("total", "currency", "String")],
            "`fun total(prices: List<Int>, currency: String = \"EUR\"): Int`":
                [("total", "prices", "List<Int>"), ("total", "currency", "String")],
            "`func (r *Repo) Total(ctx context.Context, prices []int) (int, error)`": [("Total", "prices", "[]int")],
            "`fn total(&self, prices: &[i64]) -> Result<i64, Error>`": [("total", "prices", "&[i64]")],
            "`render_receipt([1000], \"EUR\") == \"Total: 1000 EUR\"` and `f(None)`": [],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(spectests.parameters(text), expected)


class ContractStageTest(ScaffoldCase):
    INTERFACES = "## Interfaces\n`render_receipt(prices: list[int], currency: str) -> str`\n## Compatibility\nNew.\n"

    def test_every_parameter_needs_an_edge_case(self):
        self.spec(edges=["- EDGE-1: an empty price list → \"Total: 0 EUR\""])
        ok, why = spectests.edges_declared(self.repo, "F1", self.INTERFACES)
        self.assertFalse(ok)
        self.assertIn("render_receipt(currency): try empty, blank, too long, malformed", why)
        self.assertNotIn("render_receipt(prices)", why)                         # "price" covers prices
        self.spec(edges=["- EDGE-1: an empty price list → \"Total: 0 EUR\"",
                         "| EDGE-2 | currency \"eur\" | raises ValueError |"])
        self.assertTrue(spectests.edges_declared(self.repo, "F1", self.INTERFACES)[0])

    def test_endpoints_need_an_edge_case_and_it_can_be_turned_off(self):
        endpoint = "## Interfaces\nPOST /receipts with a JSON body\n"
        self.assertFalse(spectests.edges_declared(self.repo, "F1", endpoint)[0])
        self.assertTrue(spectests.edges_declared(self.repo, "F1", "## Interfaces\nNone.\n")[0])
        cfg = self.repo / ".harness" / "harness.toml"
        cfg.write_text(cfg.read_text() + "[tests]\nrequire_edges = false\n")
        self.assertTrue(spectests.edges_declared(self.repo, "F1", self.INTERFACES)[0])

    def test_a_service_or_database_boundary_needs_contract_tests(self):
        self.assertTrue(spectests.contract_tests_declared(self.repo, "F1", self.INTERFACES)[0])
        boundary = "## Interfaces\n`POST /receipts` stores the receipt in the receipts table\n"
        ok, why = spectests.contract_tests_declared(self.repo, "F1", boundary)
        self.assertFalse(ok)
        self.assertIn("CT-n", why)
        self.spec(cts=["- CT-1: POST /receipts stores a row the receipts table reads back"])
        self.assertTrue(spectests.contract_tests_declared(self.repo, "F1", boundary)[0])


class ImplementationStageTest(ScaffoldCase):
    def test_edge_and_contract_ids_need_written_tests(self):
        self.spec(edges=["- EDGE-1: add(0, 0) → 0"], cts=["- CT-1: the sum service answers"])
        self.assertIn("EDGE-1: no test", spectests.edges_tested(self.repo, "F1")[1])
        self.write("tests/test_edges.py", "import unittest\nfrom calc import add\n\nclass E(unittest.TestCase):\n"
                                          "    def test_zero(self):  # EDGE-1\n        self.assertEqual(add(0, 0), 0)\n\n"
                                          "    def test_service(self):  # CT-1\n        self.assertEqual(add(1, 1), 2)\n")
        self.assertTrue(spectests.edges_tested(self.repo, "F1")[0])
        self.assertTrue(spectests.contracts_tested(self.repo, "F1")[0])

    def test_a_changed_boundary_file_needs_a_contract_test(self):
        self.write("db/migrations/0002_receipts.sql", "create table receipts (total bigint);\n")
        ok, why = spectests.contracts_tested(self.repo, "F1")
        self.assertFalse(ok)
        self.assertIn("db/migrations/0002_receipts.sql", why)

    def test_acceptance_tests_state_the_examples_expected_values(self):
        self.spec(acs=["- AC-1: adds", "- AC-2: greets"],
                  examples=["AC-1: 2 and 3 → 5", "AC-2: name Ada → “Hello, Ada”", "AC-3: anything → it works"])
        made_up = ("import unittest\nfrom calc import add\n\nclass A(unittest.TestCase):\n"
                   "    def test_add(self):  # AC-1\n        self.assertEqual(add(2, 3), add(3, 2))  # 5\n\n"
                   "    def test_greet(self):  # AC-2\n        self.assertEqual(greet('Ada'), 'Hi Ada')\n")
        self.write("tests/test_acceptance.py", made_up)
        ok, why = spectests.acceptance_examples_tested(self.repo, "F1")
        self.assertFalse(ok)
        self.assertIn("AC-1: its test never states the example's expected 5", why)
        self.assertIn("'Hello, Ada'", why)
        docstring = made_up.replace("    def test_add(self):  # AC-1\n",
                                    '    def test_add(self):  # AC-1\n        """expects 5"""\n')
        self.write("tests/test_acceptance.py", docstring)
        self.assertIn("expected 5", spectests.acceptance_examples_tested(self.repo, "F1")[1])   # prose is no check
        self.write("tests/test_acceptance.py", made_up.replace("add(3, 2))  # 5", "5)")
                   .replace("'Hi Ada'", "'Hello, Ada'"))
        self.assertTrue(spectests.acceptance_examples_tested(self.repo, "F1")[0])

    def test_expected_values_are_read_after_the_arrow(self):
        D = Decimal
        self.assertEqual(spectests.expected_values("prices 1,250 and 750 → total 2,000.50 EUR; x -> \"ok\""),
                         (["ok"], [[[D("2000.50")]]]))
        self.assertEqual(spectests.expected_values("the user's cart → it's 3 items"), ([], [[[D(3)]]]))
        self.assertEqual(spectests.expected_values("no arrow here, 5"), ([], []))
        self.assertEqual(spectests.expected_values("2 and 3 | 5"), ([], [[[D(5)]]]))           # a table row
        self.assertEqual(spectests.expected_values("[3, 1, 2] → [1,2,3]")[1], [[[D(1), D(2), D(3)]]])
        self.assertEqual(spectests.expected_values("x → 2,5 kg")[1], [[[D("2.5")]]])
        self.assertEqual(spectests.expected_values("x → 1.000 đồng; y → 0.125; z → (2,3)")[1],
                         [[[D(1000)]], [[D("0.125")]], [[D(2), D(3)]]])
        self.assertEqual(spectests.expected_values("x → −5")[1], [[[D(-5)]]])                 # a Unicode minus


class ReviewRegressionsTest(ScaffoldCase):
    """Findings of the independent review, one test each."""

    def test_only_pinned_design_sections_declare(self):
        self.spec(interfaces="`add(a: int, b: int) -> int`")
        text = (self.fdir / "feature.md").read_text()
        (self.fdir / "feature.md").write_text(text + "## Implementation [implementation]\n- EDGE-1: `a` = 0 → b\n"
                                                     "- EDGE-2: `b` = 0 → a\n")
        self.assertEqual(declared.definitions(self.repo, "F1", "edges"), {})     # not pinned by any design stage
        self.assertFalse(spectests.edges_declared(self.repo, "F1", "### Interfaces\n`add(a: int, b: int) -> int`")[0])

    def test_statements_on_the_next_lines_and_labelled_examples(self):
        self.spec(acs=["- AC-1 (happy path): adds"],
                  examples=["AC-1 (happy path):", "  Given 2 and 3", "  Then the total is → 5"],
                  props=["- PROP-1:", "  add(a, b) == add(b, a) for all integers"])
        self.assertEqual(declared.definitions(self.repo, "F1", "properties"),
                         {"PROP-1": "add(a, b) == add(b, a) for all integers"})
        self.assertEqual(declared.examples(self.repo, "F1"), {"AC-1": "Given 2 and 3 Then the total is → 5"})

    def test_interfaces_under_sub_headings_tables_generics_and_arrows(self):
        text = ("## Interfaces\n### `POST /receipts`\n`create_receipt(prices: list[int], currency: str)` stores it in "
                "the receipts table\n| Method | Path |\n|---|---|\n| POST | /refunds |\n"
                "`fn first<T>(items: Vec<T>) -> T`; `function last<T>(rows: T[]): T`\n"
                "```ts\nexport const total = (amounts: number[]): number => 0;\n```\n## Compatibility\nNew.\n")
        self.assertEqual([p for _, p, _ in spectests.parameters(declared.section(text, "interfaces"))],
                         ["prices", "currency", "items", "rows", "amounts"])
        self.assertFalse(spectests.edges_declared(self.repo, "F1", text)[0])
        self.assertFalse(spectests.contract_tests_declared(self.repo, "F1", text)[0])

    def test_c_sharp_signatures_and_code_that_is_no_signature(self):
        self.assertEqual(spectests.parameters("`Total(decimal amount, string currency, out int count, params int[] "
                                              "values, this IEnumerable<int> prices)`"),
                         [("Total", n, k) for n, k in (("amount", "decimal"), ("currency", "string"), ("count", "int"),
                                                       ("values", "int[]"), ("prices", "IEnumerable<int>"))])
        self.assertEqual(spectests.parameters("`CREATE TABLE receipts (id bigint, total bigint)` and "
                                              "`isinstance(price, int)` and `INSERT INTO receipts(id, total)`"), [])

    def test_prose_that_denies_a_boundary_asks_for_no_contract_test(self):
        for compatibility in ("No database changes.", "No new tables or columns.", "Shown as a table.",
                              "We delete / archive nothing.", "Totals are never stored in the database."):
            with self.subTest(compatibility=compatibility):
                text = f"## Interfaces\n`total(prices: list[int]) -> int`\n## Compatibility\n{compatibility}\n"
                self.assertTrue(spectests.contract_tests_declared(self.repo, "F1", text)[0])
        for compatibility in ("Adds column `total` to receipts.",
                              "No worries for clients: POST /receipts now stores every receipt in the database."):
            text = f"## Interfaces\n`total(prices)`\n## Compatibility\n{compatibility}\n"
            self.assertFalse(spectests.contract_tests_declared(self.repo, "F1", text)[0], compatibility)
        self.write("tests/fixtures/seed.sql", "insert into receipts values (1);\n")   # a fixture is no boundary
        self.assertTrue(spectests.contracts_tested(self.repo, "F1")[0])

    def test_edge_cases_state_an_expected_result_and_articles_name_nothing(self):
        interfaces = "### Interfaces\n`add(a: int, b: int) -> int`"
        self.spec(edges=["- EDGE-1: `a`", "- EDGE-2: `b` = 0 → a"], interfaces="`add(a: int, b: int) -> int`")
        self.assertIn("EDGE-1 state no expected result", spectests.edges_declared(self.repo, "F1", interfaces)[1])
        self.spec(edges=["- EDGE-1: b is a negative number → ValueError"], interfaces="`add(a: int, b: int) -> int`")
        self.assertIn("add(a)", spectests.edges_declared(self.repo, "F1", interfaces)[1])

    def write_ac_tests(self, body, path="tests/test_acceptance.py"):
        self.write(path, body)
        return spectests.acceptance_examples_tested(self.repo, "F1")

    def test_a_value_in_the_next_test_or_a_block_comment_is_not_stated(self):
        self.spec(acs=["- AC-1: adds", "- AC-2: renders"],
                  examples=["AC-1: 2 and 3 → 5", "AC-2: 5 → \"Total: 5 EUR\""])
        ok, why = self.write_ac_tests(
            "import unittest\nfrom calc import add\n\nclass A(unittest.TestCase):\n"
            "    def test_add(self):  # AC-1\n        self.assertEqual(add(2, 3), add(3, 2))\n\n"
            "    def test_render(self):  # AC-2\n        self.assertEqual(render(5), 'Total: 5 EUR')\n")
        self.assertFalse(ok)
        self.assertIn("AC-1: its test never states the example's expected 5", why)
        self.assertNotIn("AC-2", why)
        ok, why = self.write_ac_tests('it("adds", () => { // AC-1\n  /* the ticket says 5 */\n'
                                      '  expect(add(2, 3)).toBe(add(3, 2));\n});\n', "tests/add.test.js")
        self.assertIn("AC-1: its test never states", why)

    def test_numbers_read_the_way_people_write_them(self):
        self.spec(acs=["- AC-1: sorts", "- AC-2: weighs", "- AC-3: adds"],
                  examples=["AC-1: [3, 1, 2] → [1,2,3]", "AC-2: two bags → 2,5 kg", "| AC-3 | 2 and 3 | 5 |"])
        ok, why = self.write_ac_tests(
            "import unittest\n\nclass A(unittest.TestCase):\n"
            "    def test_sort(self):  # AC-1\n        self.assertEqual(sort([3, 1, 2]), [1, 2, 3])\n\n"
            "    def test_weigh(self):  # AC-2\n        self.assertEqual(weigh(['a', 'b']), 2.5)\n\n"
            "    def test_add(self):  # AC-3\n        self.assertEqual(add(2, 3), 6)\n")
        self.assertFalse(ok)
        self.assertNotIn("AC-1", why)
        self.assertNotIn("AC-2", why)
        self.assertIn("AC-3: its test never states the example's expected 5", why)

    def test_examples_without_an_expected_value_are_named_not_hidden(self):
        self.spec(acs=["- AC-1: adds"], examples=["AC-1: adding works for everyone"])
        ok, why = spectests.acceptance_examples_tested(self.repo, "F1")
        self.assertTrue(ok)
        self.assertIn("not checked, no `→ expected` in the example: AC-1", why)


class SecondReviewTest(ScaffoldCase):
    """Findings of the second review round."""

    def test_a_comment_in_a_code_block_does_not_end_the_interfaces(self):
        text = ("## Interfaces\n```python\n# receipts/api.py\ndef create(prices: list[int], currency: str): ...\n```\n"
                "Stored in the receipts table.\n## Compatibility\nNew.\n")
        self.assertIn("create(prices)", spectests.edges_declared(self.repo, "F1", text)[1])
        self.assertFalse(spectests.contract_tests_declared(self.repo, "F1", text)[0])

    def test_signatures_in_prose_must_be_written_as_code(self):
        ok, why = spectests.edges_declared(self.repo, "F1", "## Interfaces\nreceipt_total(prices) returns the sum.\n")
        self.assertFalse(ok)
        self.assertIn("as code", why)

    def test_a_denial_counts_only_in_its_own_clause_and_outside_code(self):
        for text in ("`get(id: str) -> Receipt | None`, served as `GET /receipts/{id}`",
                     "| Breaking | Method | Path |\n|---|---|---|\n| no | GET | /receipts/{id} |",
                     "The old flow kept no database, receipts now go into the receipts table.",
                     "Calls `GET https://ledger.example.com/v1/balances`.", "Uses `GET` on `/receipts/{id}`."):
            with self.subTest(text=text):
                self.assertFalse(spectests.contract_tests_declared(self.repo, "F1", f"## Interfaces\n{text}\n")[0])

    def test_made_up_values_do_not_pass_and_written_ones_do(self):
        self.spec(acs=["- AC-1: halves", "- AC-2: counts", "- AC-3: totals"],
                  examples=["AC-1: 5 → 2.5", "AC-2: a thousand items → 1,000", "AC-3: two items → 12.50"])
        made_up = ("import unittest\n\nclass A(unittest.TestCase):\n"
                   "    def test_half(self):  # AC-1\n        self.assertEqual(split(5, 2), 2)\n\n"
                   "    def test_count(self):  # AC-2\n        self.assertEqual(count(1), 999)\n\n"
                   "    def test_total(self):  # AC-3\n        self.assertEqual(total(2), 12)\n")
        self.write("tests/test_acceptance.py", made_up)
        why = spectests.acceptance_examples_tested(self.repo, "F1")[1]
        for ident in ("AC-1", "AC-2", "AC-3"):
            self.assertIn(f"{ident}: its test never states", why)
        self.write("tests/Acceptance.kt", 'class A {\n    @Test\n    fun half() { // AC-1\n        assertEquals(2.5f, half(5))\n'
                                          '    }\n\n    @Test\n    fun count() { // AC-2\n        assertEquals(1_000L, count())\n'
                                          '    }\n\n    @Test\n    fun total() { // AC-3\n'
                                          '        val expected = """12.50"""\n        assertEquals(expected, total())\n    }\n}\n')
        (self.repo / "tests" / "test_acceptance.py").unlink()
        ok, why = spectests.acceptance_examples_tested(self.repo, "F1")
        self.assertTrue(ok, why)

    def test_the_tag_window_reaches_an_enclosing_block_but_not_the_next_test(self):
        self.spec(acs=["- AC-1: adds", "- AC-2: subtracts"], examples=["AC-1: 2 and 3 → 5", "AC-2: 5 and 3 → 2"])
        js = ('describe("AC-1 adding", () => {\n  it("adds", () => {\n    expect(add(2, 3)).toBe(5);\n  });\n});\n'
              'describe("AC-2 subtracting", () => {\n  it("subtracts", () => {\n    expect(sub(5, 3)).toBe(2);\n  });\n'
              '});\n')
        self.write("tests/calc.test.js", js)
        tagged = testaudit.tagged(self.repo, "F1", declared.ids_of("acceptance"))
        self.assertEqual(sorted(tagged), ["AC-1", "AC-2"])
        self.assertTrue(spectests.acceptance_examples_tested(self.repo, "F1")[0])
        self.write("tests/calc.test.js", js.replace("toBe(2)", "toBe(sub(3, 1))"))      # AC-2 must state its own 2
        self.assertIn("AC-2: its test never states", spectests.acceptance_examples_tested(self.repo, "F1")[1])

    def test_a_block_comment_opened_above_a_test_hides_it(self):
        self.spec(acs=["- AC-1: adds"], examples=["AC-1: 2 and 3 → 5"])
        self.write("tests/calc.test.js", '/*\nit("old", () => { // AC-1\n  expect(add(2, 3)).toBe(5);\n});\n*/\n\n'
                                          'it("adds", () => { // AC-1\n  expect(add(2, 3)).toBe(6);\n});\n')
        self.assertIn("AC-1: its test never states", spectests.acceptance_examples_tested(self.repo, "F1")[1])

    def test_prepositions_name_no_parameter_and_types_keep_their_letters(self):
        self.assertEqual(spectests.parameters("`TryParse(string s, out int result)`"),
                         [("TryParse", "s", "string"), ("TryParse", "result", "int")])
        self.spec(edges=["- EDGE-1: an amount set to 0 → ValueError"], interfaces="`move(amount: int, to: str)`")
        self.assertIn("move(to)", spectests.edges_declared(self.repo, "F1", "## Interfaces\n`move(amount: int, to: str)`")[1])

    def test_the_spec_is_read_as_utf8_whatever_the_locale(self):
        import locale
        from unittest import mock
        self.spec(acs=["- AC-1: adds"], examples=["AC-1: 2 and 3 → 5"])
        with mock.patch.object(locale, "getpreferredencoding", return_value="ISO-8859-1"), \
                mock.patch("locale.getencoding", return_value="ISO-8859-1", create=True):
            self.assertEqual(declared.examples(self.repo, "F1"), {"AC-1": "2 and 3 → 5"})
