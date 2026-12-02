"""A small property-based testing helper for the kit's own tests (stdlib only: the kit has no dependencies).

    @given(texts(), integers(0, 9))
    def test_something(self, text, n): ...

Each test runs `runs` generated examples from a seed derived from its name, so a failure reproduces exactly;
PROPTEST_RUNS multiplies the number of examples (nightly runs), PROPTEST_SEED changes the seed. On a failure the
example is shrunk (shorter strings and lists, smaller numbers) and reported.
"""
from __future__ import annotations

import functools
import os
import random
import string

ALPHABET = string.ascii_letters + string.digits + " _-.,:;!?'\"`\\/()[]{}<>=+*#@$%&|^~\t\n\r" + \
    "\x00\x07\x0b\x0c\x1c\x7f\u00e9\u00f1\u1ea1\u00a0\u2028\u200b\u202e\ufeff\U0001f600"


class Gen:
    def __init__(self, draw, shrink=None):
        self.draw, self.shrink = draw, shrink or (lambda value: [])


def integers(lo: int, hi: int) -> Gen:
    def shrink(value):
        return [v for v in {lo, (value + lo) // 2, value - 1} if lo <= v < value] if value > lo else []
    return Gen(lambda r: r.randint(lo, hi), shrink)


def floats(lo: float, hi: float) -> Gen:
    return Gen(lambda r: r.uniform(lo, hi), lambda v: [x for x in {lo, round(v, 2)} if x != v])


def booleans() -> Gen:
    return Gen(lambda r: r.random() < 0.5, lambda v: [False] if v else [])


def sampled_from(choices) -> Gen:
    choices = list(choices)
    return Gen(lambda r: r.choice(choices), lambda v: [choices[0]] if v != choices[0] else [])


def texts(alphabet: str = ALPHABET, min_size: int = 0, max_size: int = 40) -> Gen:
    def shrink(value):
        out = [value[:len(value) // 2], value[1:], value[:-1]] if len(value) > min_size else []
        return [v for v in out if len(v) >= min_size]
    return Gen(lambda r: "".join(r.choice(alphabet) for _ in range(r.randint(min_size, max_size))), shrink)


def lists(element: Gen, min_size: int = 0, max_size: int = 12) -> Gen:
    def shrink(value):
        out = [value[:len(value) // 2], value[1:], value[:-1]] if len(value) > min_size else []
        return [v for v in out if len(v) >= min_size]
    return Gen(lambda r: [element.draw(r) for _ in range(r.randint(min_size, max_size))], shrink)


def tuples(*parts: Gen) -> Gen:
    def shrink(value):
        out = []
        for i, part in enumerate(parts):
            out += [value[:i] + (smaller,) + value[i + 1:] for smaller in part.shrink(value[i])]
        return out
    return Gen(lambda r: tuple(p.draw(r) for p in parts), shrink)


def builds(function, *parts: Gen) -> Gen:
    inner = tuples(*parts)
    return Gen(lambda r: function(*inner.draw(r)))


def _shrunk(test, self, gens, args, budget=200):
    """Greedy shrinking: keep any smaller example that still fails."""
    current = list(args)
    for _ in range(budget):
        for i, gen in enumerate(gens):
            for candidate in gen.shrink(current[i]):
                trial = current[:i] + [candidate] + current[i + 1:]
                try:
                    test(self, *trial)
                except Exception:  # noqa: BLE001 — still failing: keep the smaller example
                    current = trial
                    break
            else:
                continue
            break
        else:
            return current
    return current


def given(*gens: Gen, runs: int = 100):
    def decorate(test):
        @functools.wraps(test)
        def run(self):
            total = runs * max(1, int(os.environ.get("PROPTEST_RUNS", "1")))
            rnd = random.Random(f"{os.environ.get('PROPTEST_SEED', '')}{test.__qualname__}")
            for n in range(total):
                args = [g.draw(rnd) for g in gens]
                try:
                    test(self, *args)
                except Exception as exc:  # noqa: BLE001 — report the smallest failing example
                    small = _shrunk(test, self, gens, args)
                    raise AssertionError(f"falsified after {n + 1} example(s): {small!r}") from exc
        return run
    return decorate
