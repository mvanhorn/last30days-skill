"""Regression: intent modifiers must match whole words, not substrings."""

from lib import planner


def test_preview_is_not_a_review_topic():
    assert planner._has_intent_modifier("Claude Code preview") is False
    assert planner._has_intent_modifier("Figma preview") is False


def test_real_intent_modifiers_still_match():
    assert planner._has_intent_modifier("Claude Code review") is True
    assert planner._has_intent_modifier("Hermes Agent use cases") is True
    assert planner._has_intent_modifier("Raycast workflows") is True
