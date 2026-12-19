"""Regression: "VS Code" is a product name, not a comparison separator."""

import pytest

from lib import planner


def test_vs_code_comparison_splits_after_the_product_name():
    assert planner._comparison_entities("VS Code vs Cursor", uncapped=True) == [
        "VS Code",
        "Cursor",
    ]


def test_bare_vs_code_is_not_a_comparison():
    assert planner._infer_intent("VS Code") != "comparison"
    assert planner._comparison_entities("VS Code", uncapped=True) == []


@pytest.mark.parametrize("topic, expected", [
    ("  vs. Code vs.Cursor", ["vs. Code", "Cursor"]),
    ("VS Code/Cursor", ["VS Code", "Cursor"]),
    ("vs Codec vs Cursor", ["Codec", "Cursor"]),
])
def test_only_a_leading_product_name_keeps_vs(topic, expected):
    assert planner._comparison_entities(topic) == expected


@pytest.mark.parametrize("topic, intent, primary", [
    ("VS Code", "concept", '"VS Code"'),
    ("vs. code review", "opinion", '"VS Code"'),
    ("VS. Code one two three four five", "concept", '"VS Code" one two three four'),
    ("VS Code Extensions", "concept", '"VS Code" extensions'),
    ("VS Code-insiders", "concept", '"VS Code" insiders'),
    ("VS Code -insiders", "concept", '"VS Code" -insiders'),
    ("VS Code's extensions", "concept", '"VS Code" extensions'),
    ("VS Code’s settings", "concept", '"VS Code" settings'),
    ("VS Code: extensions", "concept", '"VS Code" extensions'),
    ("VS Code vs Cursor", "comparison", '"VS Code" cursor'),
    ("VS Code/Cursor", "comparison", '"VS Code" cursor'),
])
def test_fallback_preserves_vs_code_in_searches(topic, intent, primary):
    plan = planner.plan_query(
        topic=topic, available_sources=["reddit"], requested_sources=None,
        depth="default", provider=None, model=None,
    )
    assert plan.intent == intent
    searches = {sq.label: sq.search_query for sq in plan.subqueries}
    assert searches["primary"] == primary
    if intent == "comparison":
        assert searches["entity-1"] == "VS Code"
        assert searches["entity-2"] == "Cursor"
    elif intent == "opinion":
        assert searches["workflows"] == "vs code workflow pipeline"


def test_other_vs_phrases_still_split():
    assert planner._comparison_entities("HuggingFace vs Code Generation", uncapped=True) == [
        "HuggingFace",
        "Code Generation",
    ]
    assert planner._comparison_entities("React vs Vue", uncapped=True) == [
        "React",
        "Vue",
    ]
