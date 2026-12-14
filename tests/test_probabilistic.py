import math
import unittest

from food_discovery.matching.probabilistic import run_experiment, synthetic_records


class SyntheticLinkageTests(unittest.TestCase):
    def test_blocking_probabilities_and_nulls(self):
        left, right = synthetic_records()
        self.assertTrue(any(r["phone"] is None for r in right))
        expected = {(a["record_id"], b["record_id"]) for a in left for b in right if a["city"] == b["city"]}
        rows = run_experiment()
        self.assertLess(len(rows), len(left) * len(right))
        self.assertEqual({(r["record_id_l"], r["record_id_r"]) for r in rows}, expected)
        self.assertEqual(len(rows), len(expected))
        for row in rows:
            self.assertEqual(set(row), {"record_id_l", "record_id_r", "match_weight", "match_probability"})
            self.assertTrue(math.isfinite(row["match_weight"]))
            self.assertTrue(0 <= row["match_probability"] <= 1)
        self.assertEqual(rows[0]["record_id_l"][1:], rows[0]["record_id_r"][1:])
        self.assertGreater(rows[0]["match_probability"], rows[-1]["match_probability"])
