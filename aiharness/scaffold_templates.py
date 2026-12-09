"""Skeleton templates per language (string.Template), for `scaffold.py`: plain tests (acceptance, edge, contract)
and property tests. Each test ends in a failure that names its id and holds no assertion."""

PLAIN_HEAD = {
    "python": '''$header
import unittest


class $cls(unittest.TestCase):
''',
    "ts": '''$header
$runner
describe("$fid $stem", () => {
''',
    "java": '''package $pkg;

$header

import org.junit.jupiter.api.Test;

class $cls {
''',
    "kotlin": '''package $pkg

$header

import org.junit.jupiter.api.Test

class $cls {
''',
    "go": '''package $pkg

$header

import "testing"
''',
    "rust": '''$header
''',
}
PLAIN_TEST = {
    "python": '''
    def test_$snake(self):  # $ident
$notes        raise NotImplementedError("$ident is not written yet")
''',
    "ts": '''
  it("$ident $words", () => {
$notes    throw new Error("$ident is not written yet");
  });
''',
    "java": '''
    @Test
    void $camel() { // $ident
$notes        throw new UnsupportedOperationException("$ident is not written yet");
    }
''',
    "kotlin": '''
    @Test
    fun $camel() { // $ident
$notes        TODO("$ident is not written yet")
    }
''',
    "go": '''
func Test$feature$pascal(t *testing.T) { // $ident
$notes	panic("$ident is not written yet")
}
''',
    "rust": '''
#[test]
fn $snake() { // $ident
$notes    panic!("$ident is not written yet");
}
''',
}
PLAIN_TAIL = {"python": "", "ts": "});\n", "java": "}\n", "kotlin": "}\n", "go": "", "rust": ""}
PLAIN_NOTES = {"python": "        # ", "ts": "    // ", "java": "        // ", "kotlin": "        // ", "go": "\t// ",
               "rust": "    // "}

PROPERTY_HEAD = {
    "python": '''$header
import unittest

from hypothesis import given, strategies as st


class $cls(unittest.TestCase):
''',
    "ts": '''$header
import fc from "fast-check";
$runner
describe("$fid $stem", () => {
''',
    "java": '''package $pkg;

$header

import java.util.List;

import net.jqwik.api.ForAll;
import net.jqwik.api.Property;

class $cls {
''',
    "kotlin": '''package $pkg

$header

import net.jqwik.api.ForAll
import net.jqwik.api.Property

class $cls {
''',
    "go": '''package $pkg

$header

import (
	"testing"
	"testing/quick"
)

var _ = quick.Check
''',
    "rust": '''$header

use proptest::prelude::*;

proptest! {
''',
}
PROPERTY_TEST = {
    "python": '''
    @given($gen)
    def test_$snake(self, $param):  # $ident
$notes        raise NotImplementedError("$ident is not written yet")
''',
    "ts": PLAIN_TEST["ts"],
    "java": '''
    @Property
    void $camel($param) { // $ident
$notes        throw new UnsupportedOperationException("$ident is not written yet");
    }
''',
    "kotlin": '''
    @Property
    fun $camel($param) { // $ident
$notes        TODO("$ident is not written yet")
    }
''',
    "go": PLAIN_TEST["go"],
    "rust": '''
    #[test]
    fn $snake($param) { // $ident
$notes        panic!("$ident is not written yet");
    }
''',
}
PROPERTY_TAIL = {**PLAIN_TAIL, "rust": "}\n"}
PROPERTY_NOTES = {**PLAIN_NOTES, "rust": "        // "}
for table in (PLAIN_HEAD, PLAIN_TEST, PROPERTY_HEAD, PROPERTY_TEST):
    table["js"] = table["ts"]
for table in (PLAIN_TAIL, PLAIN_NOTES, PROPERTY_TAIL, PROPERTY_NOTES):
    table["js"] = table["ts"]

# Cucumber (any stack whose tests are .feature files): acceptance and edge cases as scenarios. A skeleton's only
# step has no definition, so the run fails, and it has no Then, so it checks nothing until it is written.
GHERKIN_HEAD = '''$header
Feature: $fid $stem
'''
GHERKIN_TEST = '''
$notes  @$ident
  Scenario: $ident $words
    Given $ident is not written yet
'''
GHERKIN_NOTES = "  # "

# property generators per language for (a list, a text, a number): (generator, parameter)
GEN = {
    "python": (("st.lists(st.integers())", "values"), ("st.text()", "value"), ("st.integers()", "value")),
    "ts": (("fc.array(fc.integer())", "values"), ("fc.string()", "value"), ("fc.integer()", "value")),
    "java": (("", "@ForAll List<Integer> values"), ("", "@ForAll String value"), ("", "@ForAll int value")),
    "kotlin": (("", "@ForAll values: List<Int>"), ("", "@ForAll value: String"), ("", "@ForAll value: Int")),
    "go": (("", "values []int"), ("", "value string"), ("", "value int")),
    "rust": (("", "values in proptest::collection::vec(any::<i64>(), 0..50)"), ("", "value in any::<String>()"),
             ("", "value in any::<i64>()")),
}
GEN["js"] = GEN["ts"]
# what a written property looks like, as a hint that does not compile: never a property that always holds
PROPERTY_SHAPE = {"ts": "fc.assert(fc.property($gen, ($param) => <the property>));",
                  "go": "if err := quick.Check(func($param) bool { return <the property> }, nil); err != nil { t.Error(err) }",
                  "rust": "prop_assert!(<the property>);"}
PROPERTY_SHAPE["js"] = PROPERTY_SHAPE["ts"]
# how a negative case checks the error
NEGATIVE = {"python": "with self.assertRaises(<Error>): <call>", "ts": "expect(() => <call>).toThrow(<error>)",
            "java": "assertThrows(<Error>.class, () -> <call>)", "kotlin": "assertThrows<<Error>> { <call> }",
            "go": "if _, err := <call>; err == nil { t.Fatal(\"expected an error\") }", "rust": "assert!(<call>.is_err())"}
NEGATIVE["js"] = NEGATIVE["ts"]
# tools for contract and integration tests: (schema validation, consumer contracts, a real database)
CONTRACT_TOOLS = {"python": ("schemathesis or openapi-core", "pact-python", "testcontainers-python"),
                  "ts": ("jest-openapi or ajv", "@pact-foundation/pact", "testcontainers"),
                  "java": ("swagger-request-validator or RestAssured", "Pact JVM", "Testcontainers"),
                  "go": ("kin-openapi", "pact-go", "testcontainers-go"),
                  "rust": ("jsonschema", "pact_consumer", "testcontainers")}
CONTRACT_TOOLS["js"], CONTRACT_TOOLS["kotlin"] = CONTRACT_TOOLS["ts"], CONTRACT_TOOLS["java"]
