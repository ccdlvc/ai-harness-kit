"""A tiny stand-in for Hypothesis in the kit's own tests (they have no dependencies): `given` and a few
strategies, on top of tests/proptest.py. Real projects use the real library."""
from proptest import given  # noqa: F401

from . import strategies  # noqa: F401
