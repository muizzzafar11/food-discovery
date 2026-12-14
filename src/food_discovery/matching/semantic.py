"""Local multilingual sentence embeddings for independently sourced descriptions.
Batched neural inference uses substantially more memory than string comparisons.
Cosines in [-1, 1] measure direction in vector space. Related businesses can be distinct.
"""

from functools import cache
from typing import TYPE_CHECKING

from .normalization import normalize_text

if TYPE_CHECKING:
    from numpy import ndarray
    from sentence_transformers import SentenceTransformer

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


def setup_model() -> None:
    """Explicitly download and initialize model files in the standard Hugging Face cache."""
    from sentence_transformers import SentenceTransformer

    SentenceTransformer(MODEL)


@cache
def get_embedding_model() -> "SentenceTransformer":
    """Load one cached model per process, requiring previously installed weights."""
    from sentence_transformers import SentenceTransformer

    try:
        return SentenceTransformer(MODEL, local_files_only=True)
    except OSError as exc:
        raise RuntimeError("Local model unavailable. Run food-discovery setup-matching-model.") from exc


def encode_texts(texts: list[str]) -> "ndarray":
    """Batch-encode meaningful originals into unit-length rows. Empty text has no direction."""
    if not texts or any(not normalize_text(t) for t in texts):
        raise ValueError("Supply nonempty text for each embedding")
    return get_embedding_model().encode(texts, normalize_embeddings=True, convert_to_numpy=True,
                                        batch_size=32, show_progress_bar=False)


def rank_semantic_candidates(query: str | None, candidates: list[str | None]) -> list[tuple[str, float]]:
    """Rank comparable originals by cosine. Scores can be negative and express related meaning."""
    valid = [c for c in candidates if c and normalize_text(c)]
    if not normalize_text(query) or not valid:
        return []
    rows = encode_texts([query, *valid])
    scores = (rows[1:] @ rows[0]).clip(-1, 1)
    return sorted(zip(valid, map(float, scores), strict=True), key=lambda item: -item[1])


def semantic_similarity(left: str | None, right: str | None) -> float | None:
    """Return a pair's embedding cosine, or None for missing input. Similar topics can score highly."""
    ranked = rank_semantic_candidates(left, [right])
    return ranked[0][1] if ranked else None
