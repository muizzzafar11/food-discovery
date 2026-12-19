# Hybrid matching engine

[Back to the README](../README.md)

## Where decisions happen

```text
Collection → processing → extraction → inventory mapping → seller resolution
                                                               ↓
                                          seller + mapped location + addresses
                                                               ↓
                                          quota-tracked Google Places search
                                                               ↓
                                       name, administrative area, address checks
                                                               ↓
                                           decide across distinct Place IDs
```

The resolved seller owns its original evidence, ratings, food items and stable seller ID. Enrichment adds a lookup outcome. A provider association leaves the seller's provisional identity status intact. The statistical and semantic commands accept independent inputs outside this pipeline.

### Names, places and addresses

Normalization applies Unicode compatibility decomposition, case folding, Latin accent folding, ampersand expansion, punctuation boundaries and whitespace normalization. The business-name variant strips a single final legal suffix when a preceding word remains. Thus “Trofí Restaurant Ltd.” retains “restaurant”. Postal codes compact to alphanumeric words and unit prefixes reduce to their identifier. Normalized forms are comparison inputs. Accents, punctuation and case can distinguish real businesses.

The matcher distinguishes exact legacy-normalized names, normalized equivalents, whole-word contiguous extensions and conflicts. “Gold” cannot match “Golden” through the extension rule. The city hierarchy includes recognized aliases and mapped search areas. Wrong country, province, locality, neighborhood, numbered street, postal code or unit can veto a superficially excellent name.

| Evidence among search results | Stored outcome |
| --- | --- |
| One equivalent name and compatible geography, ordinary legacy exact-name rule | Matched, confidence null unless strong address evidence exists |
| One equivalent or extended name, complete consistent numbered address and geography | Matched, high confidence |
| One distinctive forward extension, confirmed country/province/locality, compatible evidence and no compound name | Probable match, medium confidence |
| One equivalent name at an unconfirmed named venue, confirmed geography and compatible evidence | Probable match, medium confidence |
| Multiple distinct plausible Place IDs, including independently matched compound components | Ambiguous, sorted candidate IDs, null external ID |
| One plausible candidate with insufficient evidence for a link | Unmatched, its Place ID retained for review, null external ID and confidence |
| No plausible candidates or qualifying compound components | Unmatched, empty candidate IDs |

Strong evidence retains the original street number, normalized route, postal and administrative checks, plus agreement on a supplied unit. Missing province or postal evidence precludes high confidence. A mismatch cannot become “optional”. The parser recognizes named venues by endings such as “Market” or “Mall”. An unrecognized unnumbered address still blocks the link. A candidate street address alone cannot confirm the venue. Parsing covers common Canadian formats.

Without strong evidence an extension requires at least one alphabetic word of three or more characters outside the category and mapped locality vocabulary. This vocabulary is a conservative heuristic with incomplete language and category coverage. The shorter-to-longer direction matters. “Town/Citizen” can produce two component IDs for review. One component alone cannot link the whole seller. A complete compound name can still match. Duplicate Place IDs count once. Uniqueness applies only to returned candidates.

A candidate is plausible when the whole normalized name agrees or occurs as contiguous words in the candidate, required geography passes, and the known evidence contains no contradiction. Prefixes, suffixes and branch punctuation do not affect that whole-word test. A reverse extension can only contribute through the separate compound-component review rule. Explicit name, geography, street, postal or unit conflicts exclude a candidate even when other evidence is missing.

Automatic linking additionally requires the existing evidence for the proposed link type. Missing required street details or a generic extended name can leave a plausible ID eligible only for review. An unconfirmed venue or absent seller address limits the strength of evidence available. Two plausible IDs yield ambiguity even if only one qualifies for a probable link. A strong unique match still wins when the alternatives contradict known evidence. Debug output shows ordinary plausibility, eligibility and final selection per candidate. Its plausible and eligible totals count distinct Place IDs, while the returned total counts rows. Component-only IDs are reported separately from ordinary plausible matches.

A completed lookup is reused for identical identity inputs. Changed name, mapped location or address can trigger a new lookup. Force explicitly refreshes selected sellers. Retry-unmatched selects only saved unmatched sellers. Historical records may lack a confidence field. Failed refreshes can preserve an existing association and record the failed attempt separately. Summary status counts use final persisted outcomes. Previously matched and lookup attempts are activity counts outside the status total. Quota and provider errors remain retryable.

## Comparing independent strings

All eight fuzzy scores use RapidFuzz, scale to [0, 1] and increase with agreement. Blank input returns missing evidence. The algorithms share features, so averaging several scores has no statistical interpretation without validation. [RapidFuzz string metrics](https://rapidfuzz.github.io/RapidFuzz/Usage/fuzz.html) and [distance metrics](https://rapidfuzz.github.io/RapidFuzz/Usage/distance/index.html).

| Algorithm | What a score measures | Useful variation and failure mode |
| --- | --- | --- |
| Ratio | Normalized insertion/deletion similarity, equivalent to twice the longest common subsequence length divided by the sum of string lengths | Small omissions retain agreement. Reordered phrases lose it. |
| Levenshtein | One minus unit-cost edit distance divided by the longer length | Insert, delete or substitute a letter. One error has more impact on a three-letter name. |
| Damerau–Levenshtein | Also counts adjacent transposition as one edit | “cafe” and “cfae” need one swap. A one-edit neighbor can still be another brand. |
| Jaro–Winkler | Jaro aligns nearby matching characters and discounts transpositions. Winkler boosts strong matches sharing a prefix | Useful on short misspellings. Shared brand prefixes can inflate branch matches. |
| Partial ratio | Scores an alignment of the shorter text against a region of the longer text | Additional qualifiers matter little. “town” inside “downtown” can score one. |
| Token sort | Sorts words, then compares aligned strings | Handles reversed word order and discards meaningful order. |
| Token set | Compares shared and remaining distinct words | Repetition disappears. “Town” and “Town Citizen” score one because one set contains the other. |
| Weighted ratio | Selects among scaled full, partial and token-based scores based on lengths | Convenient spelling diagnostic, sensitive to containment and unrelated qualifiers. |

Jaccard computes |A ∩ B| / |A ∪ B| over distinct normalized words. “red apple” and “red pear” share one of three words, giving 1/3. Both order and frequency disappear. A blank side supplies no evidence.

Soundex retains a leading letter and groups related consonants into a short key. Metaphone rewrites letter patterns using English pronunciation rules. Either key can suggest a transcript misspelling. Both can collide across unrelated names, and their pronunciation assumptions transfer poorly to other languages. [Jellyfish phonetic encoders](https://jamesturk.github.io/jellyfish/functions/).

### Character vectors and embeddings

TF-IDF extracts overlapping character sequences of lengths two through four. With smoothed inverse document frequency, a gram appearing in d of N documents gets weight log((N + 1)/(d + 1)) + 1 before vector normalization. A shared rare fragment contributes more than a common one. “maple” and “mapel” still share “map”. Query and candidates share one fitted vocabulary. Adding another candidate can change the order. A one-character string contributes no grams. [scikit-learn text feature extraction](https://scikit-learn.org/stable/modules/feature_extraction.html#text-feature-extraction).

Cosine is the dot product divided by the product of the vector lengths. Nonnegative TF-IDF vectors yield scores in [0, 1]. Dense embeddings can have negative components, so their cosine ranges from −1 to 1. The model batch-encodes the query and candidates as unit vectors and compares each row to the query with a dot product. It preserves original wording for the encoder. A high cosine for two shawarma descriptions is compatible with two distinct sellers. The score cannot verify identity.

The multilingual MiniLM sentence encoder uses transformer token representations and mean pooling to produce 384 values per text. It supports cross-language retrieval. Short brands, abbreviations, long truncated descriptions and specialist food terms need independent evaluation. The publisher identifies the license as Apache 2.0. [Model card](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2) and [Sentence Transformers similarity guide](https://www.sbert.net/docs/sentence_transformer/usage/semantic_textual_similarity.html).

### Geographic distance

For latitudes φ and longitudes λ in radians, compute h = sin²(Δφ/2) + cos(φ₁)cos(φ₂)sin²(Δλ/2). The arc distance is 2R asin(√h), with mean Earth radius 6,371,008.8 metres. One degree of longitude at the equator spans about 111.2 km. Nearby stores can share an entrance. Geographic comparisons are independent utilities. Production continues to use the location inventory and street evidence.

## Probabilistic experiment

```text
64 synthetic rows per source → 4,096 possible pairs → same-city blocking → 512 candidates
               ↓                                                         ↓
     chance agreement estimates + EM match estimates → log odds → probability → review
```

The generator creates 48 shared businesses and 16 unique to each source. It introduces shared brand words, changed fields, one-character name edits and nulls. Province accompanies city in the fixture. City blocks the pairs and is excluded from the scoring features. IDs identify rows for review and never serve as comparison features.

Fellegi–Sunter assigns each comparison level an agreement frequency among matches (m) and among nonmatches (u). Observed level g contributes log₂(m_g/u_g) to the weight. For example, agreement that is frequent among matches and rare by chance adds positive evidence. Name levels distinguish exact, one edit, other and missing. Postal code, street number, street name and phone use exact, other and missing levels. A missing comparison contributes no agreement evidence.

Splink registers each inventory through DuckDBAPI in memory. It estimates u using sampled cross-source comparisons and fits m through expectation maximization on same-city pairs. The E step estimates membership using current parameters. The M step updates the distributions using these fractional memberships until the estimates stabilize. A blocking rule that drops a real link prevents its recovery. Synthetic city values are stable by construction.

The prior is the known synthetic overlap divided by all possible pairs. Posterior log₂ odds are prior log₂ odds plus comparison weights. Converting total weight w to probability gives 1/(1 + 2⁻ʷ). Unlabelled EM still estimates statistical parameters. Rare agreement levels, correlated address fields, selection bias and the assumed prior can all distort the output. Calibration would require independent labelled examples and comparison of predicted probabilities to observed match rates. The synthetic output serves as a workflow demonstration. [Splink parameter estimation](https://moj-analytical-services.github.io/splink/demos/tutorials/04_Estimating_model_parameters.html) and [DuckDB Python API](https://duckdb.org/docs/stable/clients/python/overview).

## Provider scope and future use

Google's terms restrict caching, derived content and using Maps content to improve ML models. Places policies give Place IDs a storage exception. Permission for additional derived similarity diagnostics was not established for this application. Consequently the live debug command uses deterministic evidence from the existing quota-tracked search. The enrichment file stores source-owned evidence, identifiers, decision metadata and timestamps. The standalone tools accept independently sourced or synthetic inputs. [Google Maps Platform terms §3.2.3](https://cloud.google.com/maps-platform/terms) and [Places API policies](https://developers.google.com/maps/documentation/places/web-service/policies).

Future work can evaluate lexical and semantic rankings against labelled food inventory, menu, category, relevance and search examples. Independent multi-provider seller records with known links and hard negatives could support linkage evaluation and calibration. The current 23 sellers supply neither the training set nor the validation set for this experiment.

## Running locally

Python 3.12–3.13 is declared in the project. Use `uv sync --locked --extra matching` for the full set of matching tools. RapidFuzz and Jellyfish provide native string routines, scikit-learn supplies sparse vectors, Sentence Transformers loads PyTorch only for semantic work, and Splink uses in-memory DuckDB for linkage. The tested macOS arm64 environment occupied about 1 GiB before model weights. CPU inference is supported. Allow additional memory for weights, activations and batches. The optional model's safetensors file is 471 MB plus tokenizer/configuration files. Setup downloads into the standard Hugging Face cache, normally under ~/.cache/huggingface/hub. [Published model files](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/tree/main).

```bash
uv run food-discovery compare-names --left "Sear and Fry" --right "Sear & Fry"
uv run food-discovery compare-coordinates --left 45 -75 --right 45.001 -75
uv run --locked --extra matching food-discovery matching-experiment
uv run --locked --extra matching food-discovery setup-matching-model
uv run --locked --extra matching food-discovery compare-names --left "chickpea dip" --right "hummus" --semantic
```

Setup explicitly downloads weights. Subsequent semantic comparisons require local model files. The experiment prints example predictions and closes its database. The matching commands require no API key. Generated independent experiment outputs belong under data/experiments/.

```bash
uv run food-discovery enrich
uv run food-discovery enrich --limit 5
uv run food-discovery enrich --retry-unmatched
uv run food-discovery enrich --seller-id SELLER_ID --force
uv run food-discovery debug-enrichment --seller-id SELLER_ID
uv run food-discovery place-details --seller-id SELLER_ID
uv run food-discovery usage
```

Enrichment, debug and details can issue live requests. Debug displays candidate-level evidence transiently. Details displays the stored association status alongside the live fields.

Run `uv run --locked --extra matching python -m unittest discover -s tests -v` for offline validation. Tests mock HTTP and semantic model construction, exercise real fuzzy, lexical and linkage libraries, verify cold CLI imports, compare branch outcomes, and check persistence, quota and stable resolution IDs. No model setup is needed.

## Multi-provider enrichment

Google Places, Foursquare and Geoapify normalize search results into the same in-memory candidate fields. Each comparison is against the original resolved seller. All providers use the same word, administrative-area, address, unit, plausibility and ambiguity checks. Provider-specific IDs remain in separate namespaces. See [multi-provider enrichment](multi_provider_enrichment.md) for quota controls, retention, reconciliation and CLI examples.
