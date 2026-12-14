# Matching package

Import the module that supplies the evidence you need. The package initializer loads no model or statistical library. Only normalization participates in seller enrichment. Inventory mapping and seller resolution retain their existing normalization and identifiers.

| Module | Public functions | Inputs and results |
| --- | --- | --- |
| normalization | `normalize_text`, `normalize_business_name`, `normalize_postal_code`, `normalize_unit`, `tokenize` | Optional string to normalized string or ordered list of words. A missing string stays `None` in string-returning functions. A present blank becomes `""`. Tokenization yields an empty list for either. |
| fuzzy | `ratio_similarity`, `partial_similarity`, `token_sort_similarity`, `token_set_similarity`, `weighted_similarity`, `levenshtein_similarity`, `damerau_levenshtein_similarity`, `jaro_winkler_similarity`, `get_fuzzy_scores` | Two strings to one score in [0, 1], or a dictionary of eight named scores. |
| phonetic | `soundex_code`, `metaphone_code`, `phonetic_match` | A string to an English-oriented pronunciation key, or two strings to agreement on either comparable key. |
| lexical | `jaccard_similarity`, `tfidf_similarity`, `rank_tfidf_candidates` | Word-set overlap or character-vector cosine in [0, 1]. Ranking compares a query to one shared corpus. |
| semantic | `get_embedding_model`, `encode_texts`, `semantic_similarity`, `rank_semantic_candidates`, `setup_model` | A list of originals becomes a matrix of unit-length 384-dimensional rows. Pair and ranking functions return cosine in [−1, 1]. |
| geographic | `haversine_distance`, `coordinates_within_distance` | Four decimal-degree coordinates to metres, or two (latitude, longitude) points and a radius in metres to a boolean. Invalid ranges raise ValueError. |
| probabilistic | `synthetic_records`, `run_experiment` | No arguments. Generate two fictional inventories or return ordered records with left and right record IDs, log-odds weights and model probabilities in [0, 1]. |

Pair comparisons return `None` when evidence is unavailable. Rankings omit unusable candidates and return a descending list of (original candidate, score) tuples. An unusable query gives an empty ranking. Raw batch encoding rejects missing or blank text. Phonetic coding expects Latin spellings. TF-IDF needs at least two characters.

```python
from food_discovery.matching.normalization import normalize_business_name
from food_discovery.matching.lexical import rank_tfidf_candidates
from food_discovery.matching.geographic import haversine_distance

assert normalize_business_name("Trofí Restaurant Ltd.") == "trofi restaurant"
ranked = rank_tfidf_candidates("willow bakery", ["willow bakehouse", "amber spoon"])
metres = haversine_distance(45, -75, 45.001, -75)
```

String scores measure spelling or word overlap. Embedding cosines measure learned semantic relatedness. Splink probabilities depend on a prior and estimated agreement frequencies. A value of 0.9 has a different meaning in each case.

Use synthetic or independently sourced inputs for experiments. Run `uv run food-discovery setup-matching-model` once to populate the standard Hugging Face cache. Semantic comparisons then load local files on first use and reuse the model for the process. All other comparisons work without weights.

To add an algorithm, define its input, scale, missing-data behavior and failure cases in the relevant module. Include an offline test for both a useful agreement and a misleading one. A change to provider identity policy belongs in the existing seller enricher and requires its own regression evidence. See the [matching engine guide](../../../docs/matching_engine.md).
