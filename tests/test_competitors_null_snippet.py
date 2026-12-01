"""Regression: a JSON null snippet must not become the literal brand name "None"."""

from lib import competitors


def test_null_snippet_is_not_mined_as_part_of_the_brand():
    names = competitors._extract_peer_entities(
        [
            {"title": "Anthropic", "snippet": None},
            {"title": "Mistral AI", "snippet": None},
            {"title": "Cohere", "snippet": None},
        ],
        topic="open models",
        limit=3,
    )

    assert names == ["Anthropic", "Mistral AI", "Cohere"]
