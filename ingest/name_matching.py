"""Whole-word company name matching shared by the ingest modules.

The ingest modules match a company name against the names in open datasets
after normalising both. A plain substring test also matches inside words:
"enel" is a substring of "genel energy", which credited Enel with Genel
Energy's oil fields. Matching on word boundaries keeps the useful partial
matches ("ryanair" in "ryanair dac") without matching inside another word.
"""

from __future__ import annotations

import re
import unicodedata

__all__ = ["contains_name", "fold_name", "names_overlap", "registered_names"]

# Names a register files a company under that its own name does not contain, by the
# company's name in lower case. Volvo Cars is not AB Volvo, the maker of trucks, so its
# group companies are named here rather than matched on the word they share.
_REGISTERED_NAMES: dict[str, tuple[str, ...]] = {
    "volvo cars": ("volvo car corporation", "volvo personvagnar", "volvo car belgium"),
}

_TRANSLITERATE = str.maketrans({"ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "ł": "l", "đ": "d"})


def fold_name(name: str) -> str:
    """Lowercase a company name and fold the ways the same name gets written.

    Letters with diacritics become their base letter (Ørsted and Orsted), dots
    in abbreviations go (p.l.c. and plc, S.p.A. and SpA), and "&" loses the
    spaces around it (H & M and H&M), so one company written two ways compares
    equal. Apply it to both sides of a comparison.

    Args:
        name: A company name as a dataset writes it.

    Returns:
        The folded name.
    """
    text = unicodedata.normalize("NFKD", name.lower().translate(_TRANSLITERATE))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"\s*&\s*", "&", text.replace(".", ""))
    return " ".join(text.split())


def registered_names(name: str) -> tuple[str, ...]:
    """Return a company's normalised name followed by the other names registers use for it.

    Args:
        name: A company name, normalised as the calling module normalises names.

    Returns:
        The name itself first, then any further names it is registered under.
    """
    return (name, *_REGISTERED_NAMES.get(name, ()))


def contains_name(haystack: str, needle: str) -> bool:
    """Return True if ``needle`` occurs in ``haystack`` as whole words.

    Word boundaries are Unicode-aware, so letters such as "ø" or "å" count as
    part of a word and "rsted" does not match inside "ørsted". Both strings
    should already be normalised the same way.

    Args:
        haystack: The name to search in.
        needle: The name to search for. An empty needle never matches.

    Returns:
        Whether ``needle`` appears in ``haystack`` bounded by non-word
        characters or the ends of the string.
    """
    if not needle:
        return False
    return re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", haystack) is not None


def names_overlap(first: str, second: str) -> bool:
    """Return True if either name contains the other as whole words.

    Args:
        first: One normalised name.
        second: The other normalised name.

    Returns:
        Whether one name appears within the other on word boundaries.
    """
    return contains_name(first, second) or contains_name(second, first)
