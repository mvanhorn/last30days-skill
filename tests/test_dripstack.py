"""DripStack source: requested-only gating, windowing, and normalization."""

from unittest import mock

import pytest

from lib import dripstack, pipeline


def _api_item(**overrides):
    item = {
        "publicationSlug": "newsletter.semianalysis.com",
        "slug": "nvidia-gpu-debt-backstop",
        "title": "Nvidia GPU Debt Backstop",
        "subtitle": "Capital, offtake and datacenters.",
        "snippet": "Nvidia's backstop economics explained.",
        "publishedAt": "2026-07-06T21:53:44.000Z",
        "relevanceScore": 84,
        "matchConfidence": "strong",
        "topicCoverageRatio": 1,
        "whyMatched": ["Matched article body for: nvidia", "Hybrid RRF — blended"],
    }
    item.update(overrides)
    return item


def test_dripstack_absent_from_available_sources_by_default():
    assert "dripstack" not in pipeline.available_sources({}, None, x_pending=False)


def test_dripstack_available_only_when_explicitly_requested():
    available = pipeline.available_sources({}, ["dripstack"], x_pending=False)
    assert "dripstack" in available


def test_search_goes_through_the_shared_http_choke_point(monkeypatch):
    seen = {}

    def fake_get(url, headers=None, **kwargs):
        seen["url"] = url
        seen["retries"] = kwargs.get("retries")
        return {"items": [_api_item()], "matchConfidence": "strong"}

    monkeypatch.setattr(dripstack.http, "get", fake_get)
    items = dripstack.search_dripstack("Nvidia earnings", "2026-06-12", "2026-07-12")

    assert len(items) == 1
    assert seen["url"].startswith("https://dripstack.xyz/api/v1/search?")
    assert seen["retries"] == 2


def test_search_drops_results_outside_the_window(monkeypatch):
    stale = _api_item(publishedAt="2026-05-20T19:06:01.000Z", slug="old-post")
    fresh = _api_item()
    undated = _api_item(publishedAt="", slug="undated-post")
    monkeypatch.setattr(
        dripstack.http, "get",
        lambda *a, **k: {"items": [stale, fresh, undated], "matchConfidence": "strong"},
    )

    items = dripstack.search_dripstack("Nvidia", "2026-06-12", "2026-07-12")

    slugs = [item["slug"] for item in items]
    assert "old-post" not in slugs
    assert "nvidia-gpu-debt-backstop" in slugs
    assert "undated-post" in slugs  # undated results are kept, not guessed


@pytest.mark.parametrize("body", [None, [], 3, "error", {"items": 5}, {"items": {"title": "x"}}])
def test_malformed_search_body_is_empty(body):
    with mock.patch.object(dripstack.http, "get", return_value=body):
        assert dripstack.search_dripstack("Nvidia") == []


def test_search_and_parser_use_the_same_publication_day():
    rows = [
        None, "bad", _api_item(publishedAt=20241231), _api_item(publishedAt=20250107),
        _api_item(publishedAt="20250108"), _api_item(publishedAt=1735689600),
        _api_item(publishedAt="2025-02-01T01:00:00+02:00"),
        _api_item(publishedAt=20250201), _api_item(publishedAt={}),
    ]
    with mock.patch.object(dripstack.http, "get", return_value={"items": rows}):
        items = dripstack.search_dripstack("Nvidia", "2025-01-01", "2025-01-31")
        assert dripstack.search_dripstack("Nvidia") == rows[2:]
    assert items == rows[3:7] + rows[8:]
    parsed = dripstack.parse_dripstack_response(items)
    assert [i["date"] for i in parsed] == [
        "2025-01-07", "2025-01-08", "2025-01-01", "2025-01-31", None,
    ]


def test_malformed_fields_keep_usable_siblings_and_tweet_links():
    rows = [
        None, 4,
        _api_item(title=123, subtitle=9, snippet=32, publicationSlug="twitter-Desk",
                  slug=12345, whyMatched=[1, None, "Hybrid", "RRF", "AI capex"]),
        _api_item(publicationSlug={}, slug=["bad"], publishedAt="bad timestamp", whyMatched=1),
        _api_item(whyMatched="Matched title"),
        _api_item(),
    ]
    tweet, malformed, single, valid = dripstack.parse_dripstack_response(rows, "AI")
    assert (tweet["title"], tweet["body"], tweet["snippet"]) == ("123", "9", "32")
    assert tweet["url"] == "https://x.com/Desk/status/12345"
    assert tweet["why_relevant"] == "AI capex"
    assert malformed["url"] == ""
    assert malformed["date"] is None
    assert malformed["why_relevant"] == "DripStack newsletter match for: AI"
    assert single["why_relevant"] == "Matched title"
    assert valid["title"] == "Nvidia GPU Debt Backstop"


def test_search_failure_returns_empty_list(monkeypatch):
    def boom(*a, **k):
        raise OSError("connection reset")

    monkeypatch.setattr(dripstack.http, "get", boom)
    assert dripstack.search_dripstack("Nvidia", "2026-06-12", "2026-07-12") == []


def test_parse_normalizes_fields_and_relevance():
    parsed = dripstack.parse_dripstack_response([_api_item()], query="nvidia")

    item = parsed[0]
    assert item["url"] == "https://newsletter.semianalysis.com/nvidia-gpu-debt-backstop"
    assert item["date"] == "2026-07-06"
    assert item["relevance"] == 0.84
    assert item["engagement"] == {}
    assert item["author"] == "newsletter.semianalysis"
    assert "Hybrid" not in item["why_relevant"]
    assert item["metadata"]["publication_slug"] == "newsletter.semianalysis.com"


def test_parse_links_indexed_tweets_to_x():
    """DripStack indexes tweets as ``twitter-<handle>``, which is not a hostname."""
    tweet = _api_item(publicationSlug="twitter-Macro_Desk", slug="2128447912200094130")

    item = dripstack.parse_dripstack_response([tweet], query="macro rates")[0]

    assert item["url"] == "https://x.com/Macro_Desk/status/2128447912200094130"
    assert item["author"] == "Macro_Desk"
    assert item["metadata"]["publication_slug"] == "twitter-Macro_Desk"


def test_parse_keeps_newsletter_hosts_that_start_with_twitter():
    newsletter = _api_item(publicationSlug="twitter-watch.substack.com", slug="weekly-notes")

    item = dripstack.parse_dripstack_response([newsletter], query="twitter")[0]

    assert item["url"] == "https://twitter-watch.substack.com/weekly-notes"
    assert item["author"] == "twitter-watch"


def test_parse_handles_missing_fields_conservatively():
    parsed = dripstack.parse_dripstack_response(
        [{"title": "", "relevanceScore": "not-a-number"}], query="x"
    )

    item = parsed[0]
    assert item["title"] == "DripStack result 1"
    assert item["url"] == ""
    assert item["relevance"] == 0.5


def test_parse_emits_body_and_normalizer_prefers_it():
    parsed = dripstack.parse_dripstack_response([_api_item()], query="nvidia")

    assert parsed[0]["body"] == "Capital, offtake and datacenters."

    from lib import normalize
    normalized = normalize._normalize_dripstack(
        "dripstack", parsed[0], 0, "2026-06-12", "2026-07-12"
    )
    assert normalized.body == "Capital, offtake and datacenters."


def test_dripstack_activates_via_persisted_include_sources():
    """INCLUDE_SOURCES is the .env checkbox for persistent opt-ins (the
    LinkedIn/Perplexity pattern); dripstack must honor it, not only --search."""
    available = pipeline.available_sources(
        {"INCLUDE_SOURCES": "dripstack"}, None, x_pending=False
    )
    assert "dripstack" in available


def test_unrelated_include_sources_keeps_dripstack_off():
    available = pipeline.available_sources(
        {"INCLUDE_SOURCES": "linkedin,tiktok"}, None, x_pending=False
    )
    assert "dripstack" not in available


def test_include_sources_tolerates_whitespace_around_commas():
    available = pipeline.available_sources(
        {"INCLUDE_SOURCES": "linkedin, dripstack"}, None, x_pending=False
    )
    assert "dripstack" in available
