"""Regression: peer order must not depend on which SERP query finishes first."""

import time

from lib import competitors


def test_peer_order_follows_query_order_not_completion_order(monkeypatch):
    def fake_search(query, date_range, config):
        if query.endswith("competitors"):
            time.sleep(0.05)
            return [{"title": "Alpha Labs", "snippet": ""}], {}
        if query.endswith("alternatives"):
            return [{"title": "Beta Labs", "snippet": ""}], {}
        return [{"title": "Gamma Labs", "snippet": ""}], {}

    monkeypatch.setattr(competitors.grounding, "web_search", fake_search)

    names = competitors.discover_competitors(
        "Cowork", 2, {"BRAVE_API_KEY": "test-key"}, lookback_days=30,
    )

    assert names == ["Alpha Labs", "Beta Labs"]
