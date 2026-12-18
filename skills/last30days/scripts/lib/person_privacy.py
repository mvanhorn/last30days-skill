"""Keep private details out of a person profile's free text and location.

A person profile keeps only named fields, but some of them (the about text,
role descriptions) are free text the person or a scraper wrote. Before any of
it is stored, ``sanitize_text`` drops every sentence that carries contact
details (an email address, a phone number, a street address or PO box),
names a family relation, or states net worth or personal wealth. Whole
sentences go, not just the matched words, so no "reach me at" stub is left.

``sanitize_headline`` does the same for each clause of a headline.

``city_or_metro`` narrows a location to its first part, a city or metro
("Seattle, Washington" -> "Seattle"), and returns "" for anything that looks
like a street address or is not recognizable as a place name.
"""

from __future__ import annotations

import re
from typing import Any

_EMAIL_RE = re.compile(
    r"[\w.+-]+(?:@|\s*[\[(]\s*at\s*[\])]\s*)[\w-]+(?:(?:\.|\s*[\[(]\s*dot\s*[\])]\s*)[\w-]+)+",
    re.IGNORECASE,
)
# Grouped numbers ("614-555-0142", "(614) 555-0142", "+44 20 7946 0958") or a
# bare run of 10 to 13 digits.
_PHONE_RE = re.compile(
    r"(?<![\w$])(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]\d{3,4}[\s.-]\d{3,4}(?![\w])"
    r"|(?<![\w$.,])\+?\d{10,13}(?![\w]|[.,]\d)"
)
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
_STREET_SUFFIXES = (
    r"Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Way|Place|Pl"
    r"|Terrace|Ter|Parkway|Pkwy|Highway|Hwy|Circle|Cir|Square|Sq"
)
# A house number, one to four capitalized words, then a street suffix.
_STREET_RE = re.compile(rf"\b\d{{1,6}}\s+(?:[A-Z][\w.'-]*\s+){{1,4}}(?:{_STREET_SUFFIXES})\b")
_PO_BOX_RE = re.compile(r"\bP\.?\s?O\.?\s+Box\b", re.IGNORECASE)

_POSSESSIVE = r"(?:my|his|her|their|our)"
_FAMILY_PATTERNS = (
    (
        r"\b(?:spouse|wife|husband|fianc[eé]e?|married|kids|grandkids|grandchildren"
        r"|siblings?|stepsons?|stepdaughters?)\b"
    ),
    (
        r"\b(?:son|daughter|father|mother|parent|child|brother|sister|grandson|granddaughter"
        r"|mom|dad|mum)\s+(?:of|to)\b"
    ),
    (
        rf"\b{_POSSESSIVE}\s+(?:partner|children|child|sons?|daughters?|mom|dad|mum|mother"
        r"|father|parents?|brothers?|sisters?|family|twins)\b"
    ),
    (
        r"\b(?:proud|loving|devoted)\s+(?:mom|dad|mum|mother|father|parent"
        r"|grand(?:ma|pa|mother|father|parent))\b"
    ),
    (
        r"\b(?:one|two|three|four|five|six|\d+)\s+(?:young\s+|little\s+|grown\s+)?"
        r"(?:children|sons|daughters|boys|girls)\b"
    ),
    r"\b(?:life|domestic)\s+partner\b",
)
_FAMILY_RE = re.compile("|".join(_FAMILY_PATTERNS), re.IGNORECASE)
_WEALTH_RE = re.compile(
    r"\bnet[\s-]?worth\b"
    r"|\b(?:personal|family)\s+(?:wealth|fortune)\b"
    r"|\b(?:multi-?)?(?:billionaire|millionaire)s?\b"
    r"|\bworth\s+(?:an\s+estimated\s+|about\s+|over\s+|around\s+|nearly\s+)?\$\s?\d",
    re.IGNORECASE,
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _has_phone(sentence: str) -> bool:
    for match in _PHONE_RE.finditer(sentence):
        groups = re.findall(r"\d+", match.group(0))
        # "2019 2020 2021" is a list of years, not a phone number.
        if not all(_YEAR_RE.fullmatch(group) for group in groups):
            return True
    return False


def _is_private(sentence: str) -> bool:
    return bool(
        _EMAIL_RE.search(sentence)
        or _has_phone(sentence)
        or _STREET_RE.search(sentence)
        or _PO_BOX_RE.search(sentence)
        or _FAMILY_RE.search(sentence)
        or _WEALTH_RE.search(sentence)
    )


def sanitize_text(text: Any) -> str:
    """``text`` without any sentence carrying private details.

    Line breaks between kept lines survive; empty lines do not.
    """
    if not isinstance(text, str):
        return ""
    lines = []
    for line in text.splitlines():
        kept = [
            sentence for sentence in _SENTENCE_SPLIT_RE.split(line.strip())
            if sentence and not _is_private(sentence)
        ]
        if kept:
            lines.append(" ".join(kept))
    return "\n".join(lines)


# A LinkedIn headline is a run of clauses ("Founder at Acme | email | phone")
# rather than sentences, so each clause is checked on its own.
_HEADLINE_CLAUSE_RE = re.compile(r"\s*[|\u2022\u00b7;]\s*")


def sanitize_headline(text: Any) -> str:
    """``text`` split on headline separators (|, bullets, ;), each clause
    sanitized, and the clauses left rejoined with " | "."""
    if not isinstance(text, str):
        return ""
    kept = [sanitize_text(clause).strip() for clause in _HEADLINE_CLAUSE_RE.split(text)]
    return " | ".join(clause for clause in kept if clause)


_STREET_WORD_RE = re.compile(
    r"\b(?:street|avenue|road|boulevard|blvd|lane|drive|suite|apt|apartment)\b"
    r"|\s(?:st|ave|rd|ln|dr)\.?$",
    re.IGNORECASE,
)
_PLACE_RE = re.compile(r"[^\W\d_][^\W\d_.'\- ]*(?:[.'\- ]+[^\W\d_]+)*\.?")
_PLACE_CONNECTORS = frozenset({
    "of", "de", "del", "della", "di", "da", "do", "dos", "das", "du", "des", "la", "le",
    "les", "el", "al", "am", "an", "on", "upon", "sur", "the", "y",
})
_NOT_PLACES = frozenset({
    "remote", "worldwide", "global", "anywhere", "everywhere", "earth", "planet earth",
    "home", "online", "internet", "various", "n/a", "na", "none", "unknown",
})
MAX_PLACE_WORDS = 6


def city_or_metro(raw: Any) -> str:
    """The city or metro from a location string, or ""."""
    if not isinstance(raw, str):
        return ""
    parts = [" ".join(part.split()) for part in raw.split(",")]
    parts = [part for part in parts if part]
    if not parts:
        return ""
    # A part that opens with a house number, or names a street, makes the
    # whole string an address.
    if any(part[0].isdigit() or _STREET_WORD_RE.search(part) for part in parts):
        return ""
    place = parts[0]
    if place.lower() in _NOT_PLACES or not _PLACE_RE.fullmatch(place):
        return ""
    words = place.split()
    if len(words) > MAX_PLACE_WORDS:
        return ""
    if not all(word[0].isupper() or word.lower() in _PLACE_CONNECTORS for word in words):
        return ""
    return place
