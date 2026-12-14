"""RapidFuzz character and word alignments for spelling diagnostics.
Normalized strings produce similarities in [0, 1], or None without comparable words.
Pairwise edit comparisons can require quadratic work. Scores measure resemblance only.
"""

from rapidfuzz import fuzz
from rapidfuzz.distance import DamerauLevenshtein, JaroWinkler, Levenshtein

from .normalization import normalize_text


def ratio_similarity(left: str | None, right: str | None) -> float | None:
    """Measure normalized insertion/deletion similarity. Reordering words can lower agreement."""
    a, b = normalize_text(left), normalize_text(right)
    return fuzz.ratio(a, b) / 100 if a and b else None


def partial_similarity(left: str | None, right: str | None) -> float | None:
    """Align the shorter string inside the longer one. Even a fragment may score one."""
    a, b = normalize_text(left), normalize_text(right)
    return fuzz.partial_ratio(a, b) / 100 if a and b else None


def token_sort_similarity(left: str | None, right: str | None) -> float | None:
    """Sort words before alignment to tolerate reordering. Meaningful order is lost."""
    a, b = normalize_text(left), normalize_text(right)
    return fuzz.token_sort_ratio(a, b) / 100 if a and b else None


def token_set_similarity(left: str | None, right: str | None) -> float | None:
    """Compare common and distinct word sets. A subset can score one despite extra words."""
    a, b = normalize_text(left), normalize_text(right)
    return fuzz.token_set_ratio(a, b) / 100 if a and b else None


def weighted_similarity(left: str | None, right: str | None) -> float | None:
    """Combine scaled full and partial alignments. Containment can inflate the score."""
    a, b = normalize_text(left), normalize_text(right)
    return fuzz.WRatio(a, b) / 100 if a and b else None


def levenshtein_similarity(left: str | None, right: str | None) -> float | None:
    """Score unit-cost insertion, deletion and substitution edits. Length affects the penalty."""
    a, b = normalize_text(left), normalize_text(right)
    return Levenshtein.normalized_similarity(a, b) if a and b else None


def damerau_levenshtein_similarity(left: str | None, right: str | None) -> float | None:
    """Allow adjacent letter swaps as single edits. Short unrelated names can be one edit apart."""
    a, b = normalize_text(left), normalize_text(right)
    return DamerauLevenshtein.normalized_similarity(a, b) if a and b else None


def jaro_winkler_similarity(left: str | None, right: str | None) -> float | None:
    """Reward nearby character matches and a shared prefix. Common prefixes inflate agreement."""
    a, b = normalize_text(left), normalize_text(right)
    return JaroWinkler.normalized_similarity(a, b) if a and b else None


def get_fuzzy_scores(left: str | None, right: str | None) -> dict[str, float | None]:
    """Report all eight similarities on one scale. Correlated scores are not independent votes."""
    return {
        "ratio": ratio_similarity(left, right),
        "partial_ratio": partial_similarity(left, right),
        "token_sort_ratio": token_sort_similarity(left, right),
        "token_set_ratio": token_set_similarity(left, right),
        "weighted_ratio": weighted_similarity(left, right),
        "levenshtein": levenshtein_similarity(left, right),
        "damerau_levenshtein": damerau_levenshtein_similarity(left, right),
        "jaro_winkler": jaro_winkler_similarity(left, right),
    }
