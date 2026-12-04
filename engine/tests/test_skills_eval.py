"""Accuracy gate for skillmatch on the hand-labelled eval set (tests/skills_eval/eval_set.json).

The descriptions are read from the local jobs database by id (the eval set stores only ids, titles and labels);
the test is skipped when the database or most of the eval jobs are missing (closed and pruned jobs).

FLOORS are regression guards set just under the numbers measured on 2026-12-03 (taxonomy v2; see
tests/skills_eval/eval_skills.py for the method): a change to the taxonomy or the rules that drops below them fails.
TARGETS are the product goal (precision >= 0.90, recall >= 0.75 for en and es) on heldout2, the 60-job set that was
labelled blind, adjudicated blind and evaluated once, never used for tuning. Measured (adjudicated): en 0.81 / 0.77,
es 0.88 / 0.79, so recall meets the goal and precision does not; the check is an expected failure. When it starts
passing, unittest reports an unexpected success and the decorator must go. Never tune on heldout2: the next
held-out set has to be a new blind sample.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "skills_eval"))

import eval_skills as E  # noqa: E402

# (split, adjudicated, lang or None) -> (min precision, min recall)
FLOORS = {
    ("tune", False, None): (0.89, 0.86),
    ("dev", False, None): (0.87, 0.86),
    ("dev2", False, None): (0.89, 0.82),
    ("dev3", False, None): (0.89, 0.72),
    ("dev4", False, None): (0.83, 0.76),
    ("dev5", False, None): (0.86, 0.70),
    ("heldout", False, None): (0.83, 0.70),
    ("heldout", False, "es"): (0.89, 0.74),
    ("heldout", False, "en"): (0.76, 0.64),
    ("heldout", True, None): (0.86, 0.73),
    ("heldout2", False, None): (0.79, 0.72),
    ("heldout2", True, None): (0.83, 0.74),
    ("heldout2", True, "en"): (0.79, 0.75),
    ("heldout2", True, "es"): (0.86, 0.77),
}
TARGETS = {"en": (0.90, 0.75), "es": (0.90, 0.75)}
_CACHE = {}


def _eval(split, adjudicated):
    k = (split, adjudicated)
    if k not in _CACHE:
        _CACHE[k] = E.evaluate(E.DEFAULT_DB, split, adjudicated=adjudicated)
    return _CACHE[k]


def _available():
    if not os.path.exists(E.DEFAULT_DB):
        return False
    r = _eval("heldout2", False)
    return r["missing"] <= 0.1 * (r["missing"] + r["overall"]["jobs"])


@unittest.skipUnless(_available(), "local jobs.db with the eval jobs is not available")
class TestSkillsAccuracy(unittest.TestCase):
    def test_floors(self):
        for (split, adj, lang), (p, r) in FLOORS.items():
            res = _eval(split, adj)
            m = res["overall"] if lang is None else res["by_lang"][lang]
            with self.subTest(split=split, adjudicated=adj, lang=lang):
                self.assertGreaterEqual(m["precision"], p, m)
                self.assertGreaterEqual(m["recall"], r, m)

    @unittest.expectedFailure
    def test_targets_heldout2_adjudicated(self):
        res = _eval("heldout2", True)
        for lang, (p, r) in TARGETS.items():
            m = res["by_lang"][lang]
            self.assertGreaterEqual(m["precision"], p, (lang, m))
            self.assertGreaterEqual(m["recall"], r, (lang, m))


if __name__ == "__main__":
    unittest.main()
