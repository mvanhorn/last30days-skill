"""Amazon buyer evidence survives person and comparison runs.

Covers four behaviors found on live person and shopping runs: the person
identity gate dropping keyword-matched listings, brand-authored listings
scoring as first-party posts, review pulls ignoring the model the keyword
names, and --competitors-plan rejecting a per-peer amazon_query.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr

import pytest

import last30days as cli
from lib import amazon, entity_extract, normalize, pipeline, rerank, schema

FROM, TO = "2026-11-17", "2026-12-17"


def _product(asin, name, brand="Sonos", ratings=100, **over):
    product = {
        "asin": asin,
        "url": f"https://www.amazon.com/dp/{asin}",
        "name": name,
        "short_name": name,
        "brand": brand,
        "num_ratings": ratings,
        "rating": 4.5,
        "date": TO,
    }
    product.update(over)
    return product


def _item(product, index=0):
    return normalize._normalize_amazon("amazon", product, index, FROM, TO)


# ------------------------------------------------------ person identity gate


def test_explicit_keyword_listing_passes_the_person_gate():
    listing = _item(_product("N1", "CREAMi Deluxe Ice Cream Maker", brand="Ninja",
                             keyword_explicit=True))
    anchors = ["SharkNinja"]
    assert entity_extract.matches_person_identity(listing, anchors, person_run=True)
    assert entity_extract.matches_person_identity(listing, [], person_run=True)


def test_topic_derived_keyword_listing_stays_gated():
    listing = _item(_product("N1", "CREAMi Deluxe Ice Cream Maker", brand="Ninja"))
    assert listing.metadata["grounding_exempt"] is True
    assert listing.metadata["amazon_keyword_explicit"] is False
    assert not entity_extract.matches_person_identity(listing, ["SharkNinja"], person_run=True)
    assert not entity_extract.matches_person_identity(listing, [], person_run=True)


def test_other_grounding_exempt_sources_keep_the_gate():
    ad = schema.SourceItem("a", "meta_ads", "Spring sale", "Spring sale",
                           "https://example.invalid/ad", author="Dana Okafor",
                           metadata={"grounding_exempt": True,
                                     "amazon_keyword_explicit": True})
    assert not entity_extract.matches_person_identity(ad, ["Northwind Freight"], person_run=True)


def test_retrieval_marks_products_only_for_a_supplied_keyword(monkeypatch):
    found = [_product("S1", "Arc Ultra Soundbar")]
    monkeypatch.setattr(amazon, "run_backend", lambda config: amazon.TREG)
    monkeypatch.setattr(amazon, "search_products_treg", lambda keyword, **kw: {"records": []})
    monkeypatch.setattr(amazon, "parse_search_response",
                        lambda result, keyword, domain=None: [dict(p) for p in found])
    subquery = schema.SubQuery(label="primary", search_query="tom conrad",
                               ranking_query="tom conrad", sources=["amazon"])
    runtime = schema.ProviderRuntime(reasoning_provider="none", planner_model="none",
                                     rerank_model="none")

    def run(config):
        items, _ = pipeline._retrieve_stream_impl(
            topic="Tom Conrad", subquery=subquery, source="amazon", config=config,
            depth="quick", date_range=(FROM, TO), runtime=runtime, mock=False,
            skip_amazon_enrichment=True,
        )
        return items

    assert run({"_amazon_query": "Sonos Arc Ultra"})[0]["keyword_explicit"] is True
    assert "keyword_explicit" not in run({})[0]


# ------------------------------------------------------ not first-party


def test_listing_has_no_author_so_it_is_never_first_party():
    listing = _item(_product("N1", "CREAMi Deluxe", brand="Ninja", keyword_explicit=True))
    assert listing.author is None
    assert listing.metadata["brand"] == "Ninja"
    assert listing.title.startswith("Ninja CREAMi Deluxe")
    cand = schema.Candidate("c", "N1", "amazon", listing.title, listing.url, listing.body,
                            ["primary"], {"primary:amazon": 1}, 0.8, 100, 100000, 0.8, 0.8,
                            source_items=[listing])
    score, reason = rerank._fallback_tuple(cand, primary_entity="Ninja Creami",
                                           resolved_handles={"ninja"})
    assert reason == "fallback-local-score (grounding-exempt source)"
    assert reason != rerank._FIRST_PARTY_FALLBACK_EXPLANATION


# ------------------------------------------------------ review targets


def test_review_pulls_go_to_the_named_model():
    pool = [
        _product("S1", "Beam (Gen 2) Smart Soundbar", ratings=9000),
        _product("S2", "Era 300 Smart Speaker", ratings=7000),
        _product("S3", "Arc Premium Smart Soundbar", ratings=5000),
        _product("S4", "Arc Ultra Smart Soundbar", ratings=800),
        _product("S5", "Sub Mini Wireless Subwoofer", ratings=600),
    ]
    targets = amazon.select_enrichment_targets(pool, limit=3,
                                               keyword="Sonos Arc Ultra soundbar")
    assert [t["asin"] for t in targets] == ["S4", "S3", "S1"]


@pytest.mark.parametrize("keyword,first", [
    ("Dyson V15 Detect", "D2"),
    ("WHOOP 5.0", "W2"),
])
def test_model_numbers_match_whole(keyword, first):
    brand = keyword.split()[0]
    pool = [
        _product("D1" if brand == "Dyson" else "W1",
                 "V8 Cordless Vacuum" if brand == "Dyson" else "4.0 Band", brand=brand,
                 ratings=9000),
        _product("D2" if brand == "Dyson" else "W2",
                 "V15 Detect Cordless Vacuum" if brand == "Dyson" else "5.0 Peak Membership",
                 brand=brand, ratings=50),
        _product("D3" if brand == "Dyson" else "W3", "Hair Dryer Supersonic", brand=brand,
                 ratings=8000),
    ]
    targets = amazon.select_enrichment_targets(pool, limit=1, keyword=keyword)
    assert targets[0]["asin"] == first


def test_brand_only_keyword_keeps_rating_order():
    pool = [
        _product("S1", "Beam Soundbar", ratings=9000),
        _product("S2", "Era 300 Speaker", ratings=7000),
    ]
    assert [t["asin"] for t in amazon.select_enrichment_targets(
        pool, limit=2, keyword="Sonos")] == ["S1", "S2"]
    assert [t["asin"] for t in amazon.select_enrichment_targets(
        pool, limit=2, keyword="Sonos problems people are hitting")] == ["S1", "S2"]


def test_category_keyword_is_not_reordered():
    pool = [
        _product("C1", "Lunch Box Classic", brand="Acme", ratings=900),
        _product("C2", "Kids Lunch Box", brand="Other", ratings=100),
    ]
    targets = amazon.select_enrichment_targets(pool, limit=2, keyword="kids lunch box")
    assert [t["asin"] for t in targets] == ["C1", "C2"]


# ------------------------------------------------------ reviewed products keep their slot


def test_reviewed_listing_is_not_cut_below_the_stream_limit():
    items = [_item(_product(f"S{i}", f"Speaker {i}"), i) for i in range(5)]
    items[4].metadata["top_comments"] = [{"excerpt": "Dropouts every night."}]
    kept = pipeline._apply_reddit_stream_keepers("amazon", items, 3, "Sonos Arc Ultra")
    assert len(kept) == 3
    assert items[4] in kept


# ------------------------------------------------------ --competitors-plan amazon_query


def test_competitors_plan_accepts_amazon_query():
    err = io.StringIO()
    with redirect_stderr(err):
        out = cli.parse_competitors_plan('{"WHOOP": {"amazon_query": "  WHOOP 5.0 "}}')
    assert out["whoop"]["amazon_query"] == "WHOOP 5.0"
    assert "Unknown fields" not in err.getvalue()


@pytest.mark.parametrize("value", ['""', '"   "', "42", '["WHOOP"]', "null"])
def test_competitors_plan_drops_a_malformed_amazon_query(value):
    err = io.StringIO()
    with redirect_stderr(err):
        out = cli.parse_competitors_plan('{"WHOOP": {"amazon_query": %s}}' % value)
    assert "amazon_query" not in out["whoop"]
    assert "amazon_query must be a non-empty string" in err.getvalue()


def test_peer_runs_with_its_own_amazon_query(tmp_path, monkeypatch):
    from unittest import mock

    from lib import env
    from tests.test_pr05_cli_privacy_readonly_fanout_security import _run_cli, _sample_report

    monkeypatch.setattr(env, "CONFIG_DIR", tmp_path)
    monkeypatch.setenv("LAST30DAYS_ALLOW_ENGINE_PLAN", "1")
    seen = {}

    def fake_run(**kwargs):
        seen[kwargs["topic"]] = dict(kwargs["config"])
        return _sample_report(kwargs["topic"])

    config = {"INCLUDE_SOURCES": "", "_BROWSER_COOKIE_MODE": "off"}
    with mock.patch.object(cli.env, "get_config", return_value=config), \
         mock.patch.object(cli.pipeline, "diagnose", return_value={"available_sources": ["reddit"]}), \
         mock.patch.object(cli.pipeline, "run", side_effect=fake_run), \
         mock.patch.object(cli, "_show_runtime_ui"), \
         mock.patch.object(cli, "_render_save_and_print", return_value=0):
        rc, _out, err = _run_cli([
            "Oura Ring 4", "--competitors-list", "WHOOP,Ultrahuman",
            "--competitors-plan", '{"WHOOP": {"amazon_query": "WHOOP 5.0"}}',
            "--mock", "--quick", "--amazon-query", "Oura Ring 4",
        ])
    assert rc == 0, err
    assert seen["Oura Ring 4"]["_amazon_query"] == "Oura Ring 4"
    assert seen["WHOOP"]["_amazon_query"] == "WHOOP 5.0"
    assert "_amazon_query" not in seen["Ultrahuman"]


def test_slug_named_listings_and_rival_category_words():
    """Live treg shape: names come from URL slugs and drop words."""
    pool = [
        _product("B1", "Bose Speaker Soundbar Bluetooth connectivity", brand="Bose", ratings=14455),
        _product("S1", "Sonos Beam Gen 2-Black", ratings=2083),
        _product("S2", "Sonos Arc Premium Soundbar Movies", ratings=2037),
        _product("S3", "Sonos Era 300-Wireless Speaker", ratings=1369),
        _product("S4", "Sonos Ultra Soundbar Dolby Control", ratings=803),
        _product("P1", "Philips 2 1-Channel Soundbar Wireless Subwoofer", brand="PHILIPS",
                 ratings=196),
        _product("S5", "Sonos Ultra soundbar Sub subwoofer", ratings=19),
        _product("S6", "Sonos Arc Ultra soundbar subwoofer", ratings=1),
    ]
    for product, short in zip(pool, ["Speaker Soundbar", "Beam Gen 2-Black", "Arc Premium",
                                     "Era 300-Wireless", "Ultra Soundbar", "2 1-Channel",
                                     "Ultra soundbar", "Arc Ultra"]):
        product["short_name"] = short
    targets = amazon.select_enrichment_targets(pool, limit=3,
                                               keyword="Sonos Arc Ultra soundbar")
    # The well-rated Arc Ultra listing first; the 1-rating bundle has too
    # few reviews to be worth a pull.
    assert [t["asin"] for t in targets] == ["S4", "S2", "S1"]


def test_no_better_rated_match_keeps_the_brand_leader():
    """Creami shape: only an unrated listing names "Deluxe"; resellers repeat CREAMi."""
    pool = [
        _product("N1", "Ninja CREAMi Ice Cream Maker", brand="Ninja", ratings=16179),
        _product("N2", "Ninja NC301 placeholder Cream Maker", brand="Ninja", ratings=16179),
        _product("N3", "Ninja NC501 Milkshakes Programs Containers", brand="Ninja", ratings=5615),
        _product("R1", "Amazon Renewed Ninja CREAMi Containers Black", brand="Amazon Renewed",
                 ratings=72),
        _product("N4", "Ninja NC301 CREAMi Containers Bundle", brand="Ninja", ratings=58),
        _product("N5", "Ninja CREAMi Deluxe Frozen NC501EU", brand="Ninja", ratings=0),
    ]
    for product in pool:
        product["short_name"] = product["name"]
    targets = amazon.select_enrichment_targets(pool, limit=3, keyword="Ninja Creami Deluxe")
    assert [t["asin"] for t in targets] == ["N1", "N2", "N3"]


def _treg_fixture_pool(keyword):
    import json
    from pathlib import Path

    payload = json.loads((Path(__file__).parent / "fixtures" / "treg" / "amazon_search.json")
                         .read_text())
    rows = payload["output"]
    rows = rows if isinstance(rows, list) else rows.get("products") or rows.get("data")
    records = {"records": [amazon.treg_search_record(row) for row in rows]}
    return amazon.parse_search_response(records, keyword, domain="https://www.amazon.com")


def test_full_title_treg_rows_still_rank_the_named_model():
    """Full-title treg rows carry no brand; the title's lead word orders the pool."""
    pool = _treg_fixture_pool("Ninja Crispi")
    assert not any(p.get("brand") for p in pool if p["name"].startswith("Ninja"))
    # Title evidence never becomes a brand filter.
    assert amazon.infer_brand(pool, "Ninja Crispi") == ""
    targets = amazon.select_enrichment_targets(pool, limit=3, keyword="Ninja Crispi")
    assert "Crispi" in targets[0]["name"]


def test_full_title_category_query_keeps_rating_order():
    pool = _treg_fixture_pool("air fryer")
    targets = amazon.select_enrichment_targets(pool, limit=3, keyword="air fryer")
    assert [t["asin"] for t in targets] == [p["asin"] for p in pool[:3]]


def test_a_leading_category_word_never_filters_the_pool():
    """A brandless "Kids Lunch Box" title must not turn "kids" into a brand filter."""
    pool = [
        _product("C1", "Acme Lunch Box Classic", brand="", ratings=900),
        _product("C2", "Kids Lunch Box", brand="", ratings=100),
    ]
    assert amazon.infer_brand(pool, "kids lunch box") == ""
    targets = amazon.select_enrichment_targets(pool, limit=2, keyword="kids lunch box")
    assert [t["asin"] for t in targets] == ["C1", "C2"]


def test_a_mid_title_word_is_not_a_lead_brand():
    pool = [
        _product("K1", "Kids Lunch Box Leakproof", brand="", ratings=500),
        _product("K2", "Bentgo Kids Lunch Box", brand="", ratings=900),
    ]
    assert amazon._name_led_brand(pool, {"kids", "lunch", "box"}) == ""


@pytest.mark.parametrize("search, warned", [(None, False), ("reddit", True), ("reddit,amazon", False)])
def test_treg_keyword_warning_follows_the_search_set(tmp_path, monkeypatch, search, warned):
    # A treg key runs Amazon from the keyword alone, but a --search set that
    # leaves Amazon out still drops the keyword and must say so.
    from unittest import mock

    from lib import env
    from tests.test_pr05_cli_privacy_readonly_fanout_security import _run_cli, _sample_report

    monkeypatch.setattr(env, "CONFIG_DIR", tmp_path)
    config = {"INCLUDE_SOURCES": "", "_BROWSER_COOKIE_MODE": "off", "TREG_API_KEY": "treg-test-token"}
    argv = ["Weber grill", "--mock", "--quick", "--amazon-query", "Weber grill"]
    if search:
        argv += ["--search", search]
    with mock.patch.object(cli.env, "get_config", return_value=config), \
         mock.patch.object(cli.pipeline, "diagnose", return_value={"available_sources": ["reddit", "amazon"]}), \
         mock.patch.object(cli.pipeline, "run", side_effect=lambda **kw: _sample_report(kw["topic"])), \
         mock.patch.object(cli, "_show_runtime_ui"), \
         mock.patch.object(cli, "_render_save_and_print", return_value=0):
        rc, _out, err = _run_cli(argv)
    assert rc == 0, err
    assert ("Ignoring the keyword" in err) is warned
