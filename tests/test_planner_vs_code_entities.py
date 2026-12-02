"""Regression: "VS Code" is a product name, not a comparison separator."""

from lib import planner


def test_vs_code_comparison_splits_after_the_product_name():
    assert planner._comparison_entities("VS Code vs Cursor", uncapped=True) == [
        "VS Code",
        "Cursor",
    ]


def test_bare_vs_code_is_not_a_comparison():
    assert planner._infer_intent("VS Code") != "comparison"
    assert planner._comparison_entities("VS Code", uncapped=True) == []


def test_other_vs_phrases_still_split():
    assert planner._comparison_entities("HuggingFace vs Code Generation", uncapped=True) == [
        "HuggingFace",
        "Code Generation",
    ]
    assert planner._comparison_entities("React vs Vue", uncapped=True) == [
        "React",
        "Vue",
    ]
