"""Regression: a malformed DripStack payload must not abort the whole source."""

from lib import dripstack


def _api_item(**overrides):
    item = {
        "publicationSlug": "newsletter.semianalysis.com",
        "slug": "nvidia-gpu-debt-backstop",
        "title": "Nvidia GPU Debt Backstop",
        "subtitle": "Capital, offtake and datacenters.",
        "publishedAt": "2026-07-06T21:53:44.000Z",
        "relevanceScore": 84,
        "whyMatched": ["Matched article body for: nvidia", "Hybrid RRF - blended"],
    }
    item.update(overrides)
    return item


def test_non_object_search_body_returns_no_results(monkeypatch):
    monkeypatch.setattr(dripstack.http, "get", lambda *a, **k: [{"title": "x"}])

    assert dripstack.search_dripstack("ai capex") == []


def test_non_object_entries_are_skipped(monkeypatch):
    monkeypatch.setattr(
        dripstack.http, "get",
        lambda *a, **k: {"items": [None, "oops", _api_item()]},
    )

    items = dripstack.search_dripstack("ai capex", "2026-06-12", "2026-07-12")

    assert [item["slug"] for item in items] == ["nvidia-gpu-debt-backstop"]


def test_non_string_fields_do_not_abort_parsing():
    parsed = dripstack.parse_dripstack_response(
        [{"title": 123, "publishedAt": 20250107, "whyMatched": [1, "Hybrid RRF"]}],
        query="ai capex",
    )

    assert len(parsed) == 1
    assert parsed[0]["title"] == "123"
    assert parsed[0]["date"] == "2025-01-07"


def test_non_object_entry_in_parse_is_skipped():
    parsed = dripstack.parse_dripstack_response(
        ["oops", None, _api_item()], query="ai capex",
    )

    assert len(parsed) == 1
    assert parsed[0]["url"] == "https://newsletter.semianalysis.com/nvidia-gpu-debt-backstop"
