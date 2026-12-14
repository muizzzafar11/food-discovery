import math
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from food_discovery.matching import fuzzy, geographic, lexical, normalization as n, phonetic, semantic


class ComparisonTests(unittest.TestCase):
    def test_normalization(self):
        for original, expected in [
            (None, None), ("", ""), ("  TROFÍ  Restaurant Ltd. ", "trofi restaurant"),
            ("Dreamland Café", "dreamland cafe"), ("Sear & Fry", "sear and fry"),
            ("Cafe Limited Express", "cafe limited express"), ("CORP", "corp"),
            ("Straße", "strasse"), ("&", ""), ("पानी", "पानी"),
        ]:
            self.assertEqual(n.normalize_business_name(original), expected)
        self.assertEqual(n.normalize_postal_code("K2G 3H7"), "k2g3h7")
        self.assertEqual(n.normalize_unit("Suite 12B"), "12b")
        self.assertEqual(n.normalize_unit("#1"), "1")
        self.assertIsNone(n.normalize_unit(None))
        self.assertEqual(n.tokenize("Town/Citizen"), ["town", "citizen"])

    def test_fuzzy_families(self):
        for left, right in [("cafe", "cafe"), ("cafe", "xyz"), ("cafe", "cfae")]:
            scores = fuzzy.get_fuzzy_scores(left, right)
            self.assertEqual(len(scores), 8)
            self.assertTrue(all(0 <= x <= 1 for x in scores.values()))
            if left == right:
                self.assertEqual(set(scores.values()), {1})
        self.assertGreater(fuzzy.damerau_levenshtein_similarity("cafe", "cfae"),
                           fuzzy.levenshtein_similarity("cafe", "cfae"))
        self.assertEqual(fuzzy.token_sort_similarity("red spoon", "spoon red"), 1)
        self.assertEqual(fuzzy.token_set_similarity("town", "town citizen"), 1)
        self.assertEqual(fuzzy.partial_similarity("town", "downtown"), 1)
        self.assertEqual(set(fuzzy.get_fuzzy_scores(None, "").values()), {None})

    def test_lexical_and_phonetic(self):
        self.assertTrue(phonetic.phonetic_match("Smith", "Smyth"))
        self.assertFalse(phonetic.phonetic_match("Smith", "Baker"))
        self.assertIsNone(phonetic.phonetic_match("", None))
        self.assertEqual(lexical.jaccard_similarity("red red apple", "red pear"), 1 / 3)
        self.assertEqual(lexical.jaccard_similarity("red", "green"), 0)
        self.assertIsNone(lexical.jaccard_similarity("", ""))
        self.assertIsNone(lexical.tfidf_similarity("a", "b"))
        ranked = lexical.rank_tfidf_candidates("maple", ["cup", "mapel", "maple", "", None])
        self.assertEqual([c for c, _ in ranked], ["maple", "mapel", "cup"])
        self.assertGreater(ranked[1][1], 0)
        self.assertEqual(ranked[2][1], 0)

    def test_geographic_evidence(self):
        self.assertAlmostEqual(geographic.haversine_distance(0, 0, 0, 1), 111195, delta=1)
        self.assertTrue(geographic.coordinates_within_distance((10, -20), (10, -20), 0))
        self.assertIsNone(geographic.coordinates_within_distance(None, (0, 0), 100))
        for lat, lon in [(91, 0), (0, -181), (math.nan, 0)]:
            with self.assertRaises(ValueError):
                geographic.haversine_distance(lat, lon, 0, 0)

    def test_semantics_cached_local_only_and_batched(self):
        constructor = Mock()
        model = constructor.return_value
        model.encode.return_value = np.array([[1., 0.], [-1., 0.], [1., 0.]])
        semantic.get_embedding_model.cache_clear()
        self.addCleanup(semantic.get_embedding_model.cache_clear)
        with patch.dict(sys.modules, sentence_transformers=SimpleNamespace(SentenceTransformer=constructor)):
            self.assertIsNone(semantic.semantic_similarity("", "cafe"))
            constructor.assert_not_called()
            self.assertEqual(semantic.rank_semantic_candidates("q", ["a", None, "b"]),
                             [("b", 1), ("a", -1)])
            self.assertIs(semantic.get_embedding_model(), model)
            constructor.assert_called_once_with(semantic.MODEL, local_files_only=True)
            model.encode.assert_called_once_with(["q", "a", "b"], normalize_embeddings=True,
                                                 convert_to_numpy=True, batch_size=32, show_progress_bar=False)
            semantic.get_embedding_model.cache_clear()
            constructor.side_effect = OSError("empty cache")
            with self.assertRaisesRegex(RuntimeError, "setup-matching-model"):
                semantic.semantic_similarity("a", "b")

    def test_cli_does_not_load_neural_or_linkage_libraries(self):
        code = """
import sys
from food_discovery.cli import main
main(['compare-names', '--left', 'Sear & Fry', '--right', 'Sear and Fry'])
assert not {'torch', 'sentence_transformers', 'splink', 'duckdb'} & sys.modules.keys()
"""
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        self.assertIn("Exact match: True", result.stdout)
