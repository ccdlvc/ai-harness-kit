"""The strategies the kit's tests and the sample service use, with Hypothesis's names."""
import proptest as _p


def integers(min_value=-10 ** 6, max_value=10 ** 6):
    return _p.integers(min_value, max_value)


def lists(elements, min_size=0, max_size=12):
    return _p.lists(elements, min_size, max_size)


def sampled_from(elements):
    return _p.sampled_from(elements)


def text(alphabet=_p.ALPHABET, min_size=0, max_size=40):
    return _p.texts(alphabet, min_size, max_size)
