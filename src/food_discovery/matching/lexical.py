"""Token overlap and sparse character-vector comparisons for independent strings.
Jaccard uses linear set operations. TF-IDF fits one in-memory corpus per ranking.
Scores range from zero to one and depend on wording and (for TF-IDF) corpus composition.
"""

from .normalization import normalize_text, tokenize


def jaccard_similarity(left: str | None, right: str | None) -> float | None:
    """Divide shared distinct words by their union. Word order and repetition disappear."""
    a, b = set(tokenize(left)), set(tokenize(right))
    return len(a & b) / len(a | b) if a and b else None


def rank_tfidf_candidates(query: str | None, candidates: list[str | None]) -> list[tuple[str, float]]:
    """Rank comparable originals by cosine on shared character 2–4 grams. Rare grams weigh more.
    Single-character strings have no grams. Adding candidates can change every score.
    """
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    q = normalize_text(query) or ""
    valid = [(c, n) for c in candidates if c and len(n := normalize_text(c) or "") >= 2]
    if len(q) < 2 or not valid:
        return []
    matrix = TfidfVectorizer(analyzer="char", ngram_range=(2, 4)).fit_transform(
        [q, *(n for _, n in valid)]
    )
    scores = cosine_similarity(matrix[:1], matrix[1:])[0]
    return sorted([(c, min(1.0, float(s))) for (c, _), s in zip(valid, scores, strict=True)],
                  key=lambda pair: -pair[1])


def tfidf_similarity(left: str | None, right: str | None) -> float | None:
    """Compare a two-document corpus. The result need not equal a larger corpus's score."""
    ranked = rank_tfidf_candidates(left, [right])
    return ranked[0][1] if ranked else None
