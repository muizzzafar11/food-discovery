"""Linear-time Unicode word normalization for comparisons of independently retained text.
Case and accent folding can collapse distinct names. Keep originals for identity decisions.
"""

import re
import unicodedata

LEGAL_SUFFIXES = {"inc", "incorporated", "ltd", "limited", "corp", "corporation"}
UNIT_PREFIX = r"(?:\b(?:unit|suite|ste|apt)\b\.?\s*#?\s*|#\s*)"


def normalize_text(value: str | None) -> str | None:
    """Fold case, Latin accents and punctuation into words. Missing text stays None."""
    if value is None:
        return None
    if not any(c.isalnum() for c in value):
        return ""
    chars = []
    latin = False
    for char in unicodedata.normalize("NFKD", value.casefold()):
        if unicodedata.category(char).startswith("M"):
            if not latin and chars and chars[-1] != " ":
                chars.append(char)
        else:
            latin = "LATIN" in unicodedata.name(char, "")
            if char == "&":
                chars.append(" and ")
            else:
                chars.append(char if char.isalnum() else " ")
    return " ".join(unicodedata.normalize("NFC", "".join(chars)).split())


def tokenize(value: str | None) -> list[str]:
    """Return ordered normalized words. An empty list supplies no comparison evidence."""
    return (normalize_text(value) or "").split()


def normalize_business_name(value: str | None) -> str | None:
    """Remove one trailing legal designator only when another name word remains."""
    if value is None:
        return None
    words = tokenize(value)
    if len(words) > 1 and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def normalize_postal_code(value: str | None) -> str | None:
    """Compact postal-code words for equality. Formatting alone cannot validate a code."""
    return None if value is None else "".join(tokenize(value))


def normalize_unit(value: str | None) -> str | None:
    """Remove an explicit suite marker while preserving the remaining unit identifier."""
    if value is None:
        return None
    return normalize_text(re.sub("^" + UNIT_PREFIX, "", value.strip(), flags=re.I))
