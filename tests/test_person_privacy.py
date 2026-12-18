"""Free-text sanitizing and location narrowing for person profiles."""

from __future__ import annotations

import pytest
from lib import person_privacy

ABOUT = (
    "Running freight operations that keep perishables moving. "
    "Reach me at dana.okafor@personal.example or 614-555-0142. "
    "Office mail goes to 1200 Harbor Street, Columbus. "
    "Married to Sam with two kids. "
    "Son of a long-haul trucker. "
    "Net worth of $40M, per a trade profile. "
    "I write about cold-chain resilience."
)


def test_about_keeps_the_work_story_and_drops_private_sentences():
    assert person_privacy.sanitize_text(ABOUT) == (
        "Running freight operations that keep perishables moving. "
        "I write about cold-chain resilience."
    )


@pytest.mark.parametrize("sentence", [
    "Email dana [at] personal.example for speaking.",
    "Call +1 (614) 555-0142 any time.",
    "Text 6145550142 after hours.",
    "Mail: PO Box 4410, Columbus.",
    "Lives at 88 Elm Ave with the dog.",
    "Proud dad and coach.",
    "My wife and I split our time between Ohio and Lagos.",
    "Mother of three daughters.",
    "She and her husband run a farm.",
    "Father of two.",
    "A self-made billionaire.",
    "Personal fortune estimated at $2B.",
])
def test_each_private_sentence_is_removed(sentence):
    assert person_privacy.sanitize_text(f"Builds dispatch software. {sentence} Speaks on cold chain.") == (
        "Builds dispatch software. Speaks on cold chain."
    )


@pytest.mark.parametrize("text", [
    "Led the 2019-2024 network redesign across 40 sites.",
    "Board member at the parent company of Northwind Freight.",
    "Managing Partner at Contoso Ventures.",
    "Grew revenue to $40M in five years.",
    "Spent 5 years building the way we ship.",
])
def test_work_facts_that_resemble_private_data_survive(text):
    assert person_privacy.sanitize_text(text) == text


def test_line_breaks_between_kept_lines_survive():
    text = "Operations leader.\nMarried, two kids.\nCold chain and cross-dock."
    assert person_privacy.sanitize_text(text) == "Operations leader.\nCold chain and cross-dock."


def test_non_text_sanitizes_to_empty():
    assert person_privacy.sanitize_text(None) == ""
    assert person_privacy.sanitize_text("   ") == ""


@pytest.mark.parametrize("raw,expected", [
    ("Seattle, Washington", "Seattle"),
    ("Columbus, Ohio, United States", "Columbus"),
    ("Columbus", "Columbus"),
    ("San Francisco Bay Area", "San Francisco Bay Area"),
    ("St. Louis, Missouri", "St. Louis"),
    ("São Paulo, Brazil", "São Paulo"),
    ("123 Main St, Springfield", ""),
    ("Harbor Street, Columbus", ""),
    ("Columbus, OH 43215", "Columbus"),
    ("Springfield, 12 Elm Road", ""),
    ("Remote", ""),
    ("living my best life", ""),
    ("", ""),
    (None, ""),
])
def test_city_or_metro(raw, expected):
    assert person_privacy.city_or_metro(raw) == expected


def test_a_headline_keeps_its_clauses_that_carry_no_contact_details():
    assert person_privacy.sanitize_headline(
        "Founder at Acme | dana@gmail.com | +1 614 555 0142"
    ) == "Founder at Acme"
    assert person_privacy.sanitize_headline(
        "VP Ops • Speaker · call 614-555-0142; Married to Sam"
    ) == "VP Ops | Speaker"
    assert person_privacy.sanitize_headline("Director of Operations at Northwind Freight") == (
        "Director of Operations at Northwind Freight"
    )
    assert person_privacy.sanitize_headline(None) == ""
