"""Property tests for verify-input-fingerprint: what the verify configuration digest does and does not see."""
import copy
import random
import unittest

from proptest import given, integers, lists, sampled_from, texts
from aiharness import verify

WORDS = texts("abcdefgh -_/.$", min_size=1, max_size=12)


def config(command, timeout, tenants, model):
    return {"verify": {"suites": ["unit", "component:${matrix.tenant}"], "timeout_seconds": timeout,
                       "commands": {"unit": command, "component": "run ${tenant}"},
                       "blocked_exit_codes": [126, 127]},
            "matrix": {"tenant": tenants},
            "judge": {"model": model}, "tests": {"suites": ["unit"]}, "profile": model}


def shuffled(value, rnd):
    """The same configuration with every table's keys in another order."""
    if not isinstance(value, dict):
        return value
    keys = list(value)
    rnd.shuffle(keys)
    return {key: shuffled(value[key], rnd) for key in keys}


INSIDE = [("verify", "timeout_seconds"), ("verify", "commands", "unit"), ("verify", "suites"),
          ("verify", "blocked_exit_codes"), ("matrix", "tenant")]
OUTSIDE = [("judge", "model"), ("tests", "suites"), ("profile",)]


def changed(cfg, path):
    """A copy of the configuration with the value at `path` replaced by a different one."""
    out = copy.deepcopy(cfg)
    table = out
    for key in path[:-1]:
        table = table[key]
    table[path[-1]] = [table[path[-1]], "other"]
    return out


class VerifyInputFingerprintProperties(unittest.TestCase):

    @given(WORDS, integers(1, 7200), lists(WORDS, max_size=4), WORDS, sampled_from(INSIDE), sampled_from(OUTSIDE))
    def test_prop_1_changing_any_value_inside_verify(self, command, timeout, tenants, model, inside, outside):  # PROP-1
        cfg = config(command, timeout, tenants, model)
        digest = verify.config_digest(cfg)
        self.assertNotEqual(verify.config_digest(changed(cfg, inside)), digest)
        self.assertEqual(verify.config_digest(changed(cfg, outside)), digest)

    @given(WORDS, integers(1, 7200), lists(WORDS, max_size=4), WORDS, integers(0, 10 ** 6))
    def test_prop_2_the_configuration_digest_does_not(self, command, timeout, tenants, model, seed):  # PROP-2
        cfg = config(command, timeout, tenants, model)
        self.assertEqual(verify.config_digest(shuffled(cfg, random.Random(seed))), verify.config_digest(cfg))


if __name__ == "__main__":
    unittest.main()
