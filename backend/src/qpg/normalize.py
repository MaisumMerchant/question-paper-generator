"""Text normalization used before hashing and similarity scoring.

Normalization never changes what is stored or printed; it only produces a
comparison key so that the same question typed slightly differently (Arabic vs
Urdu letter forms, extra spaces, diacritics, digits) is recognised as the same.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

RTL_LANGUAGES = {"ur", "sd", "ar"}

# Arabic code points that Urdu text often contains by mistake (copy-paste, OCR,
# Arabic keyboards). Mapped onto the Urdu forms so both hash the same.
_URDU_LETTER_MAP = {
    "\u064a": "\u06cc",  # ARABIC YEH -> FARSI YEH
    "\u0649": "\u06cc",  # ALEF MAKSURA -> FARSI YEH
    "\u0643": "\u06a9",  # ARABIC KAF -> KEHEH
    "\u0647": "\u06c1",  # ARABIC HEH -> HEH GOAL (Urdu only: Sindhi uses U+0647)
    "\u0629": "\u06c3",  # TEH MARBUTA -> TEH MARBUTA GOAL
}
# Sindhi keeps U+0647 as its normal heh, so only yeh/kaf are unified.
_SINDHI_LETTER_MAP = {
    "\u064a": "\u06cc",
    "\u0649": "\u06cc",
    "\u0643": "\u06a9",
}

# Harakat / tashkeel, superscript alef, Quranic marks and tatweel.
_DIACRITICS = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_EASTERN_DIGITS = str.maketrans(
    "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"
    "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9",
    "01234567890123456789",
)
# Anything that is not a letter, digit, space or a decimal point becomes a space.
_PUNCT = re.compile(r"[^\w\s.]", re.UNICODE)
_STRAY_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")
_SPACES = re.compile(r"\s+")
# Integers, decimals, comma-grouped numbers, scientific notation (3x10^8, 1.6e-19).
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*(?:\s*(?:x|×|\*)\s*10\s*\^?\s*-?\d+|e-?\d+)?", re.IGNORECASE)

NUM_TOKEN = "<num>"


def direction(language: str) -> str:
    return "rtl" if language in RTL_LANGUAGES else "ltr"


def normalize(text: str, language: str = "en") -> str:
    """Return the comparison key for ``text``."""
    s = unicodedata.normalize("NFKC", text or "")
    if language == "ur":
        s = s.translate(str.maketrans(_URDU_LETTER_MAP))
    elif language in ("sd", "ar"):
        s = s.translate(str.maketrans(_SINDHI_LETTER_MAP))
    s = _DIACRITICS.sub("", s)
    s = s.translate(_EASTERN_DIGITS)
    s = s.casefold()
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)  # 1,000 -> 1000
    s = _PUNCT.sub(" ", s)
    s = _STRAY_DOT.sub(" ", s)  # keep 1.6, drop sentence full stops
    return _SPACES.sub(" ", s).strip()


def mask_numbers(normalized: str) -> str:
    """Replace every number with ``<num>`` so swapped-number clones match."""
    return _SPACES.sub(" ", _NUMBER.sub(f" {NUM_TOKEN} ", normalized)).strip()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def full_text(stem: str, options: list[str] | None = None, parts: list[dict] | None = None) -> str:
    """Everything that makes a question what it is, in a stable order.

    MCQ options are sorted so a reshuffled option order is still an exact match.
    """
    pieces = [stem]
    if parts:
        pieces += [p.get("text", "") for p in parts]
    if options:
        pieces += sorted(options)
    return "\n".join(pieces)
