"""Cheap Jellyfish phonetic keys for English-like spellings or transcript errors.
Codes encode approximate pronunciation. Collisions and multilingual errors are common.
"""

import jellyfish

from .normalization import normalize_text


def soundex_code(value: str | None) -> str | None:
    """Group consonants into numerical sound classes. Short English names often collide."""
    text = normalize_text(value)
    return jellyfish.soundex(text) if text and text.isascii() and any(c.isalpha() for c in text) else None


def metaphone_code(value: str | None) -> str | None:
    """Apply English spelling-to-sound rules. Transliterations may yield misleading keys."""
    text = normalize_text(value)
    if text and text.isascii():
        return jellyfish.metaphone(text) or None
    return None


def phonetic_match(left: str | None, right: str | None) -> bool | None:
    """Report agreement on either comparable key. True is supplementary evidence only."""
    agreements = []
    for encode in (soundex_code, metaphone_code):
        a, b = encode(left), encode(right)
        if a and b:
            agreements.append(a == b)
    return any(agreements) if agreements else None
