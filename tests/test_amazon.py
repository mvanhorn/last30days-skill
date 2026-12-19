"""Tests for the Amazon source: discovery, enrichment, stats, footer (U2, U3).

Fixtures mirror live payload shapes pulled 2026-08-13, including the three
fields that arrive doubled and the fact that ``max_reviews`` is a ceiling
rather than a quota.

Nothing here spawns a subprocess or touches the network.
"""

from __future__ import annotations

import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "last30days" / "scripts"))

from lib import amazon  # noqa: E402


TODAY = datetime(2026, 8, 13, tzinfo=timezone.utc)
DOMAIN = "https://www.amazon.com"


def _days_ago(n: int) -> str:
    return (TODAY - timedelta(days=n)).date().isoformat()


def search_record(**over):
    base = {
        "asin": "B0AAA00001",
        "url": "https://www.amazon.com/Bentgo-Chill/dp/B0AAA00001/ref=sr_1_1?dib=xyz",
        "name": "Chill Max Leak-Proof XL Bento-Style Lunch Box | Ice Pack Included",
        "brand": "Bentgo",
        "sponsored": "false",
        "rating": 4.4,
        "num_ratings": 459,
        "final_price": 39.99,
        "currency": "USD",
    }
    base.update(over)
    return base


def review_record(days_ago: int, rating: int, **over):
    review_date = TODAY - timedelta(days=days_ago)
    # ``%-d`` is POSIX-only and raises on Windows.  Build the day component
    # from the datetime so this fixture exercises the same payload everywhere.
    posted = f"{review_date.strftime('%B')} {review_date.day}, {review_date.year}"
    base = {
        "review_id": f"R{days_ago}{rating}",
        # Live shape: the date is doubled and prose-wrapped.
        "review_posted_date": f"{posted}Reviewed in the United States on {posted}",
        "review_header": "Great box!Great box!",
        "review_text": f"Review body from {days_ago} days ago.",
        "rating": rating,
        "helpful_count": 0,
        "is_verified": True,
        "is_amazon_vine": False,
        "author_name": "A Buyer",
        "product_rating": 4.4,
        "product_rating_count": 459,
        "product_rating_object": {
            "one_star": 28, "two_star": 9, "three_star": 28,
            "four_star": 60, "five_star": 335,
        },
    }
    base.update(over)
    return base


# ------------------------------------------------------- field repair


class TestFieldRepair:
    def test_doubled_header_is_repaired(self):
        assert amazon.undouble("Best Box!Best Box!") == "Best Box!"

    def test_comma_doubled_badge_is_repaired(self):
        assert amazon.undouble("Verified Purchase, Verified Purchase") == "Verified Purchase"

    def test_genuinely_repetitive_text_survives(self):
        assert amazon.undouble("Great great product") == "Great great product"
        assert amazon.undouble("Buy one, buy two") == "Buy one, buy two"

    def test_prose_wrapped_date_yields_the_leading_date(self):
        raw = "August 3, 2026Reviewed in the United States on August 3, 2026"
        assert amazon.parse_review_date(raw) == "2026-08-03"

    def test_unparseable_date_is_none_not_an_exception(self):
        assert amazon.parse_review_date("") is None
        assert amazon.parse_review_date("sometime last year") is None
        assert amazon.parse_review_date(None) is None


class TestShortName:
    def test_takes_the_segment_before_the_delimiter(self):
        assert amazon.short_name("Chill Max XL | Ice Pack Included") == "Chill Max XL"

    def test_strips_a_leading_brand_when_present(self):
        assert amazon.short_name("Weber Spirit E-325", "Weber") == "Spirit E-325"

    def test_clips_long_names_on_a_word_boundary(self):
        out = amazon.short_name("Kids Prints Leak-Proof 5-Compartment Bento-Style Box")
        assert len(out) <= amazon.SHORT_NAME_MAX
        assert not out.endswith("-")
        assert " " not in out[-1:]


# ---------------------------------------------------------- discovery


class TestDiscovery:
    def test_parses_products_with_rating_and_price(self):
        products = amazon.parse_search_response({"records": [search_record()]}, "bentgo lunch box")
        assert len(products) == 1
        product = products[0]
        assert product["rating"] == 4.4
        assert product["price"] == 39.99
        assert product["num_ratings"] == 459
        assert product["brand"] == "Bentgo"

    def test_urls_are_canonicalized_to_dp_asin(self):
        """Live URLs carry 200+ chars of session-scoped tracking tail."""
        products = amazon.parse_search_response({"records": [search_record()]}, "bentgo")
        assert products[0]["url"] == "https://www.amazon.com/dp/B0AAA00001"

    def test_duplicate_asins_collapse_keeping_the_richest_record(self):
        records = [
            search_record(num_ratings=84),
            search_record(num_ratings=459),
            search_record(num_ratings=12),
        ]
        products = amazon.parse_search_response({"records": records}, "bentgo")
        assert len(products) == 1
        assert products[0]["num_ratings"] == 459

    def test_off_keyword_products_are_gated_out(self):
        records = [
            search_record(),
            search_record(asin="B0ZZZ00001", name="Cordless Drill Driver Kit", brand="DeWalt",
                          url="https://www.amazon.com/dp/B0ZZZ00001"),
        ]
        products = amazon.parse_search_response({"records": records}, "bentgo lunch box")
        assert [p["asin"] for p in products] == ["B0AAA00001"]

    def test_non_amazon_and_non_https_urls_are_rejected(self):
        records = [
            search_record(asin="B000000001", url="http://www.amazon.com/dp/B000000001"),
            search_record(asin="B000000002", url="https://evil.example.com/dp/B2"),
            search_record(asin="B000000003", url="https://www.amazon.com/dp/B000000003"),
        ]
        products = amazon.parse_search_response({"records": records}, "bentgo chill max lunch box")
        assert [p["asin"] for p in products] == ["B000000003"]

    def test_alternate_marketplace_domain_is_honored(self):
        record = search_record(url="https://www.amazon.co.uk/dp/B0AAA00001")
        products = amazon.parse_search_response(
            {"records": [record]}, "bentgo", domain="https://www.amazon.co.uk"
        )
        assert products and products[0]["url"].startswith("https://www.amazon.co.uk/dp/")

    def test_sponsored_string_is_recorded_as_bool_never_filtered(self):
        """R4: the flag is metadata only. Filtering can blank the lane."""
        records = [
            search_record(asin="B000000001", sponsored="true", url="https://www.amazon.com/dp/B000000001"),
            search_record(asin="B000000002", sponsored="false", url="https://www.amazon.com/dp/B000000002"),
        ]
        products = amazon.parse_search_response({"records": records}, "bentgo chill max lunch box")
        assert len(products) == 2
        assert {p["asin"]: p["sponsored"] for p in products} == {"B000000001": True, "B000000002": False}

    def test_error_envelope_yields_no_products(self):
        assert amazon.parse_search_response({"records": [], "error": "401"}, "x") == []


class TestTargetSelection:
    def _pool(self):
        return amazon.parse_search_response(
            {
                "records": [
                    search_record(asin="C000000001", brand="Fimibuke", num_ratings=901,
                                  name="60oz Leakproof Bento Lunch Box",
                                  url="https://www.amazon.com/dp/C000000001"),
                    search_record(asin="B000000001", brand="Bentgo", num_ratings=821,
                                  name="Kids Insulated Lunch Bag",
                                  url="https://www.amazon.com/dp/B000000001"),
                    search_record(asin="B000000002", brand="Bentgo", num_ratings=710,
                                  name="MicroSteel Bento Lunch Box",
                                  url="https://www.amazon.com/dp/B000000002"),
                    search_record(asin="B000000003", brand="Bentgo", num_ratings=623,
                                  name="Classic Stackable Lunch Box",
                                  url="https://www.amazon.com/dp/B000000003"),
                ]
            },
            "bentgo lunch box",
        )

    def test_brand_topic_excludes_competitors_buying_the_keyword(self):
        """The guard against paying to review a rival's product."""
        targets = amazon.select_enrichment_targets(self._pool(), limit=3, keyword="bentgo lunch box")
        assert [t["asin"] for t in targets] == ["B000000001", "B000000002", "B000000003"]
        assert all(t["brand"] == "Bentgo" for t in targets)

    def test_category_topic_stays_unfiltered_and_ranks_on_merit(self):
        targets = amazon.select_enrichment_targets(self._pool(), limit=3, keyword="kids lunch box")
        assert targets[0]["asin"] == "C000000001"

    def test_infer_brand_needs_the_keyword_to_name_it(self):
        pool = self._pool()
        assert amazon.infer_brand(pool, "bentgo lunch box") == "Bentgo"
        assert amazon.infer_brand(pool, "best kids lunch box") == ""

    def test_near_identical_variants_do_not_take_two_pulls(self):
        pool = amazon.parse_search_response(
            {
                "records": [
                    search_record(asin="V000000001", num_ratings=901, name="60oz Leakproof Box | Blue",
                                  url="https://www.amazon.com/dp/V000000001"),
                    search_record(asin="V000000002", num_ratings=900, name="60oz Leakproof Box | Pink",
                                  url="https://www.amazon.com/dp/V000000002"),
                    search_record(asin="V000000003", num_ratings=500, name="Chill Max XL Box",
                                  url="https://www.amazon.com/dp/V000000003"),
                ]
            },
            "bentgo lunch box",
        )
        targets = amazon.select_enrichment_targets(pool, limit=2, keyword="bentgo lunch box")
        assert [t["asin"] for t in targets] == ["V000000001", "V000000003"]

    def test_zero_limit_selects_nothing(self):
        assert amazon.select_enrichment_targets(self._pool(), limit=0) == []


# --------------------------------------------------------- enrichment


class TestReviewParsing:
    def test_reviews_become_comments_with_stats(self):
        response = {"records": [review_record(3, 5), review_record(10, 4)]}
        comments, stats = amazon.parse_reviews(response)
        assert len(comments) == 2
        assert stats["product_rating"] == 4.4
        assert stats["product_rating_count"] == 459
        assert stats["star_distribution"]["five_star"] == 335

    def test_comments_carry_the_keys_remap_would_strip(self):
        """Rating, date, and verified are exactly what this source needs."""
        comments, _ = amazon.parse_reviews({"records": [review_record(3, 5)]})
        comment = comments[0]
        assert set(comment) >= {"score", "excerpt", "rating", "date", "verified"}
        assert comment["rating"] == 5
        assert comment["date"] == _days_ago(3)

    def test_doubled_header_is_repaired_in_the_comment_title(self):
        comments, _ = amazon.parse_reviews({"records": [review_record(3, 5)]})
        assert comments[0]["title"] == "Great box!"

    def test_woven_sample_is_newest_first(self):
        """R2a: recency is enforced client-side, not assumed from the API."""
        response = {"records": [
            review_record(400, 5), review_record(2, 3), review_record(45, 4),
        ]}
        comments, _ = amazon.parse_reviews(response)
        assert [c["date"] for c in comments] == [_days_ago(2), _days_ago(45), _days_ago(400)]

    def test_empty_payload_is_not_an_error(self):
        assert amazon.parse_reviews({"records": []}) == ([], {})


class TestEnrichmentLane:
    @pytest.fixture
    def release_reviews(self):
        """Keep slow pulls pending through the deadline, then release them at teardown."""
        release = threading.Event()
        try:
            yield release
        finally:
            release.set()

    def _products(self, n=4):
        return [
            {"asin": f"B00000000{i}", "url": f"https://www.amazon.com/dp/B00000000{i}",
             "name": f"Product {i}", "short_name": f"Product {i}",
             "brand": "Bentgo", "num_ratings": 900 - i, "rating": 4.4}
            for i in range(n)
        ]

    def test_quick_depth_spawns_no_review_pulls(self):
        calls = []
        out, status = amazon.enrich_with_reviews(
            self._products(), depth="quick",
            fetcher=lambda url: calls.append(url) or {"records": []},
        )
        assert calls == []
        assert len(out) == 4
        assert status is None  # quick depth is not a degraded outcome

    def test_default_depth_pulls_exactly_three(self):
        calls = []
        _, status = amazon.enrich_with_reviews(
            self._products(), depth="default",
            fetcher=lambda url: calls.append(url) or {"records": [review_record(2, 5)]},
        )
        assert len(calls) == 3
        assert status is None

    def test_deep_depth_pulls_five(self):
        calls = []
        _, status = amazon.enrich_with_reviews(
            self._products(6), depth="deep",
            fetcher=lambda url: calls.append(url) or {"records": []},
        )
        assert len(calls) == 5

    def test_cap_is_fifty_per_pull(self):
        seen = {}

        def fetcher(url):
            return {"records": []}

        # The cap reaches the CLI through fetch_reviews; assert the constant
        # and the plumbed default together.
        assert amazon.MAX_REVIEWS == 50
        import lib.brightdata as bd
        original = bd.run_pipeline
        bd.run_pipeline = lambda d, record, **k: seen.update(record=record) or {"records": []}
        try:
            amazon.fetch_reviews("https://www.amazon.com/dp/B000000001")
        finally:
            bd.run_pipeline = original
        assert seen["record"] == {"url": "https://www.amazon.com/dp/B000000001", "max_reviews": 50}

    def test_reviews_attach_to_the_right_product(self):
        out, status = amazon.enrich_with_reviews(
            self._products(3), depth="default",
            fetcher=lambda url: {"records": [review_record(2, 5, review_text=f"Review for {url}")]},
        )
        assert all(p.get("top_comments") for p in out)
        assert {p["asin"]: p["top_comments"][0]["excerpt"] for p in out} == {
            f"B00000000{i}": f"Review for https://www.amazon.com/dp/B00000000{i}"
            for i in range(3)
        }
        assert out[0]["product_rating_count"] == 459
        assert status is None

    def test_one_failing_pull_does_not_discard_its_siblings(self):
        def fetcher(url):
            if url.endswith("B000000001"):
                return {"records": [], "error": "snapshot failed"}
            return {"records": [review_record(2, 5)]}

        out, status = amazon.enrich_with_reviews(self._products(3), depth="default", fetcher=fetcher)
        by_asin = {p["asin"]: p for p in out}
        assert not by_asin["B000000001"].get("top_comments")
        assert by_asin["B000000000"].get("top_comments")
        assert by_asin["B000000002"].get("top_comments")
        assert status is None  # partial success is not reported as status

    def test_one_raising_pull_does_not_kill_the_lane(self):
        def fetcher(url):
            if url.endswith("B000000001"):
                raise RuntimeError("boom")
            return {"records": [review_record(2, 5)]}

        out, status = amazon.enrich_with_reviews(self._products(3), depth="default", fetcher=fetcher)
        assert sum(1 for p in out if p.get("top_comments")) == 2
        assert status is None  # partial success is not reported as status

    def test_dropped_straggler_keeps_its_product_with_search_stats(self, release_reviews):
        """A deadline drop must never delete the product from the report.

        Use a patched short LANE_DEADLINE to trigger the straggler case without
        relying on crumb budgets (which now skip the lane entirely).
        """
        import unittest.mock

        def slow(url):
            if url.endswith("B000000000"):
                release_reviews.wait(timeout=10)
            return {"records": [review_record(2, 5)]}

        # Patch LANE_DEADLINE to 1s so the slow product times out but other
        # products have time to complete. elapsed=0 keeps the full 1s budget.
        with unittest.mock.patch.object(amazon, "LANE_DEADLINE", 1):
            out, status = amazon.enrich_with_reviews(
                self._products(2), depth="default", fetcher=slow,
                elapsed=0.0,
            )
        by_asin = {p["asin"]: p for p in out}
        assert set(by_asin) == {"B000000000", "B000000001"}
        # Search-record stats survive on the dropped product.
        assert by_asin["B000000000"]["rating"] == 4.4
        assert by_asin["B000000000"]["num_ratings"] == 900
        assert not by_asin["B000000000"].get("top_comments")
        assert by_asin["B000000001"].get("top_comments")
        assert status is None  # One completed pull counts as partial success.

    def test_exhausted_wall_clock_skips_the_lane_entirely(self):
        calls = []
        out, status = amazon.enrich_with_reviews(
            self._products(), depth="default",
            fetcher=lambda url: calls.append(url) or {"records": []},
            elapsed=amazon.FOREGROUND_CONTRACT,
        )
        assert calls == []
        assert status == "review lane skipped (budget 0s)"

    def test_crumb_budget_skips_not_fires_doomed_pulls(self):
        """Regression test for the Bentgo bug: elapsed=269 must skip, not fire doomed 11s pulls.

        The bug: a multi-source run took 269s before reaching Amazon enrichment,
        leaving only 11s of budget (300 - 269 - 20 = 11). All Bright Data pulls
        timed out (cli_timeout = max(5, timeout-10) = 1s), spending credits
        without returning reviews.

        The fix: crumb budgets (below MIN_USEFUL_REVIEW_BUDGET) return 0,
        skipping the lane entirely instead of firing doomed short pulls.
        """
        calls = []
        out, status = amazon.enrich_with_reviews(
            self._products(), depth="default",
            fetcher=lambda url: calls.append(url) or {"records": []},
            elapsed=269.0,
        )
        # Fetcher should never be called
        assert calls == []
        # Products keep their search stats (no top_comments)
        assert all(not p.get("top_comments") for p in out)
        assert all(p.get("rating") == 4.4 for p in out)
        assert all(p.get("num_ratings") for p in out)
        # Status should indicate the lane was skipped
        assert status == "review lane skipped (budget 0s)"

    def test_early_elapsed_gets_full_budget(self):
        """A quick search (40s elapsed) should get the full LANE_DEADLINE budget."""
        timeouts_seen = []

        def capturing_fetcher(url):
            return {"records": [review_record(2, 5)]}

        # Patch fetch_reviews to capture the timeout
        original_fetch = amazon.fetch_reviews
        captured_timeout = []

        def mock_fetch(url, *, max_reviews=50, config=None, timeout=180):
            captured_timeout.append(timeout)
            return {"records": [review_record(2, 5)]}

        amazon.fetch_reviews = mock_fetch
        try:
            out, status = amazon.enrich_with_reviews(
                self._products(1), depth="default",
                elapsed=40.0,
            )
        finally:
            amazon.fetch_reviews = original_fetch

        assert captured_timeout, "fetch_reviews was not called"
        # elapsed=40 → remaining = 300-40-20 = 240 → clamped to LANE_DEADLINE
        assert captured_timeout[0] == amazon.LANE_DEADLINE
        assert status is None

    def test_all_pulls_dropped_reports_timed_out_status(self, release_reviews):
        """When all pulls drop (none complete), status should be 'review lane timed out'."""
        import unittest.mock

        def very_slow(url):
            release_reviews.wait(timeout=10)
            return {"records": [review_record(2, 5)]}

        # Use a very short deadline so all pulls time out
        with unittest.mock.patch.object(amazon, "LANE_DEADLINE", 1):
            with unittest.mock.patch.object(amazon, "MIN_USEFUL_REVIEW_BUDGET", 1):
                out, status = amazon.enrich_with_reviews(
                    self._products(2), depth="default", fetcher=very_slow,
                    elapsed=0.0,
                )

        # No products should have top_comments (all dropped)
        assert all(not p.get("top_comments") for p in out)
        # Status should indicate timeout
        assert status == "review lane timed out"


# --------------------------------------------------------------- stats


class TestStats:
    def test_five_star_share_from_the_distribution_object(self):
        share = amazon.five_star_share(
            {"one_star": 28, "two_star": 9, "three_star": 28, "four_star": 60, "five_star": 335}
        )
        assert round(share * 100) == 73

    def test_five_star_share_is_none_without_a_distribution(self):
        assert amazon.five_star_share({}) is None

    def test_recent_window_counts_only_dated_reviews_inside_it(self):
        comments = [
            {"date": _days_ago(2), "rating": 4},
            {"date": _days_ago(29), "rating": 4},
            {"date": _days_ago(31), "rating": 1},
            {"date": None, "rating": 5},
        ]
        window = amazon.recent_window_stats(comments, today=TODAY)
        assert window["recent_n"] == 2
        assert window["recent_avg"] == 4

    @pytest.mark.parametrize(
        "ratings,expected",
        [
            ([1, 2, 3, 4, 5], "down"),   # avg 3.0 vs 4.4
            ([5, 5, 5, 5, 5], "up"),     # avg 5.0 vs 4.4
            ([4, 4, 5, 4, 5], "flat"),   # avg 4.4 vs 4.4
        ],
    )
    def test_drift_direction(self, ratings, expected):
        product = {
            "product_rating": 4.4,
            "product_rating_count": 459,
            "top_comments": [
                {"date": _days_ago(i + 1), "rating": r} for i, r in enumerate(ratings)
            ],
        }
        assert amazon.product_stats(product, today=TODAY)["drift"] == expected

    def test_below_threshold_sample_renders_quiet_not_a_drift(self):
        """Live census: a 50-cap pull can land only a handful in-window."""
        product = {
            "product_rating": 4.4,
            "top_comments": [{"date": _days_ago(i + 1), "rating": 1} for i in range(4)],
        }
        assert amazon.product_stats(product, today=TODAY)["drift"] == "quiet"

    def test_threshold_is_exactly_five(self):
        product = {
            "product_rating": 4.4,
            "top_comments": [{"date": _days_ago(i + 1), "rating": 1} for i in range(5)],
        }
        assert amazon.product_stats(product, today=TODAY)["drift"] == "down"

    def test_no_baseline_renders_new(self):
        assert amazon.product_stats({"top_comments": []}, today=TODAY)["drift"] == "new"

    def test_review_pull_rating_count_supersedes_the_search_record(self):
        """Search counts are variant-level and can undercount 100x."""
        stats = amazon.product_stats(
            {"num_ratings": 84, "product_rating_count": 8446, "product_rating": 4.7},
            today=TODAY,
        )
        assert stats["ratings_total"] == 8446

    def test_reproduces_the_live_chill_max_reading(self):
        """End-to-end against the real 2026-08-13 payload shape."""
        records = (
            [review_record(i, r) for i, r in ((1, 5), (2, 1), (5, 5), (9, 4), (11, 4))]
            + [review_record(200, 5), review_record(400, 5)]
        )
        comments, stats = amazon.parse_reviews({"records": records})
        product = {"short_name": "Chill Max XL", **stats, "top_comments": comments}
        out = amazon.product_stats(product, today=TODAY)
        assert out["all_time"] == 4.4
        assert out["ratings_total"] == 459
        assert round(out["five_star_share"] * 100) == 73
        assert out["recent_n"] == 5
        assert out["recent_avg"] == 3.8
        assert out["drift"] == "down"


# -------------------------------------------------------------- footer


class TestFooterEntry:
    def test_negative_drift_gets_the_arrow_marker(self):
        entry = amazon.footer_entry(
            {"short_name": "Chill Max XL", "all_time": 4.4, "recent_avg": 3.8, "drift": "down"}
        )
        assert entry == "Chill Max XL 4.4★→3.8★ ↓"

    def test_positive_drift_gets_no_marker(self):
        entry = amazon.footer_entry(
            {"short_name": "Deluxe Bag", "all_time": 4.7, "recent_avg": 5.0, "drift": "up"}
        )
        assert entry == "Deluxe Bag 4.7★→5.0★"
        assert "↓" not in entry

    def test_quiet_state_shows_the_baseline_without_an_arrow(self):
        entry = amazon.footer_entry(
            {"short_name": "Genesis E-325", "all_time": 4.4, "recent_avg": None, "drift": "quiet"}
        )
        assert entry == "Genesis E-325 4.4★ quiet"
        assert "→" not in entry

    def test_new_state_claims_no_baseline(self):
        entry = amazon.footer_entry({"short_name": "BLUEY Set", "all_time": None, "drift": "new"})
        assert entry == "BLUEY Set new"

    def test_quote_renders_only_on_negative_drift(self):
        sagging = amazon.footer_entry(
            {"short_name": "Chill Max XL", "all_time": 4.4, "recent_avg": 3.8, "drift": "down"},
            quote="the lid jams",
        )
        assert sagging == 'Chill Max XL 4.4★→3.8★ ↓ "the lid jams"'
        healthy = amazon.footer_entry(
            {"short_name": "Deluxe Bag", "all_time": 4.7, "recent_avg": 5.0, "drift": "up"},
            quote="the lid jams",
        )
        assert '"' not in healthy

    def test_absent_quote_renders_the_clean_numeric_entry(self):
        entry = amazon.footer_entry(
            {"short_name": "Chill Max XL", "all_time": 4.4, "recent_avg": 3.8, "drift": "down"},
            quote="",
        )
        assert entry == "Chill Max XL 4.4★→3.8★ ↓"


class _Item:
    """Minimal SourceItem stand-in for the enrichment adapter."""

    def __init__(self, asin, **meta):
        self.source = "amazon"
        self.url = f"https://www.amazon.com/dp/{asin}"
        self.title = meta.get("name", asin)
        self.metadata = {"asin": asin, "short_name": asin, "brand": "Bentgo", **meta}


class TestSourceItemEnrichment:
    def test_reviews_and_stats_land_on_item_metadata(self, monkeypatch):
        # Review records are relative to the fixture date, not the wall clock.
        monkeypatch.setattr(amazon, "_today", lambda: TODAY)
        items = [_Item("B000000001"), _Item("B000000002")]
        amazon.enrich_source_items(
            items, depth="default", keyword="bentgo lunch box",
            fetcher=lambda url: {"records": [
                review_record(i + 1, r) for i, r in enumerate([1, 1, 1, 1, 1])
            ]},
        )
        for item in items:
            assert item.metadata["top_comments"]
            assert item.metadata["stats"]["drift"] == "down"

    def test_non_amazon_items_are_untouched(self):
        other = _Item("B000000001")
        other.source = "reddit"
        amazon.enrich_source_items([other], depth="default", fetcher=lambda url: {"records": []})
        assert "top_comments" not in other.metadata

    def test_already_enriched_items_are_not_re_pulled(self):
        """enrich_source_items no-ops when top_comments is already set.

        This is critical for the thin-retry path: Phase 1 enriches products at
        search time, then thin retry (Phase 2b) may return the same ASINs. The
        pipeline passes skip_amazon_enrichment=True in thin retry, so products
        arrive at finalize without re-enrichment. Finalize calls enrich_source_items,
        which skips already-enriched items (top_comments set) and only enriches
        genuinely new products. This prevents duplicate Bright Data pulls.
        """
        item = _Item("B000000001", top_comments=[{"excerpt": "cached", "score": 0, "rating": 5, "date": None}])
        calls = []
        amazon.enrich_source_items(
            [item], depth="default",
            fetcher=lambda url: calls.append(url) or {"records": []},
        )
        assert calls == []

    def test_quick_depth_touches_nothing(self):
        items = [_Item("B000000001")]
        calls = []
        amazon.enrich_source_items(
            items, depth="quick",
            fetcher=lambda url: calls.append(url) or {"records": []},
        )
        assert calls == []
        assert "top_comments" not in items[0].metadata


class TestStatsFromItem:
    def test_uses_the_cached_block_when_enrichment_already_ran(self):
        item = _Item("B000000001", stats={"short_name": "Cached", "drift": "up"})
        assert amazon.stats_from_item(item)["short_name"] == "Cached"

    def test_recomputes_from_metadata_when_absent(self):
        """Mock runs and replayed fixtures skip enrichment entirely."""
        item = _Item(
            "B1",
            product_rating=4.4,
            product_rating_count=459,
            star_distribution={"one_star": 28, "two_star": 9, "three_star": 28,
                               "four_star": 60, "five_star": 335},
            top_comments=[{"date": _days_ago(i + 1), "rating": 1} for i in range(5)],
        )
        stats = amazon.stats_from_item(item, today=TODAY)
        assert stats["drift"] == "down"
        assert stats["all_time"] == 4.4
        assert round(stats["five_star_share"] * 100) == 73


class _FooterItem:
    def __init__(self, short_name, *, reviews=0, all_time=4.4, recent=None,
                 drift="quiet", quote=None):
        self.source = "amazon"
        self.url = "https://www.amazon.com/dp/X"
        self.title = short_name
        self.metadata = {
            "asin": short_name,
            "stats": {
                "short_name": short_name, "all_time": all_time,
                "recent_avg": recent, "drift": drift,
                "reviews_pulled": reviews, "ratings_total": 100,
                "five_star_share": 0.7, "recent_n": 5 if recent else 0,
                "url": self.url,
            },
        }
        if quote:
            self.metadata["pulse_quote"] = quote


def _report(items, *, keyword="bentgo lunch box"):
    from lib import schema
    report = object.__new__(schema.Report)
    object.__setattr__(report, "items_by_source", {"amazon": items})
    object.__setattr__(report, "artifacts", {"amazon_query": keyword})
    object.__setattr__(report, "source_status", {})
    return report


class TestFooterLine:
    def _line(self, items, **kw):
        from lib import render
        return render._amazon_footer_line(_report(items, **kw))

    def test_only_sampled_products_get_a_slot(self):
        """A dozen discovered products must not become a dozen entries."""
        items = [_FooterItem("Sampled", reviews=20, recent=3.8, drift="down")]
        items += [_FooterItem(f"Unsampled{i}") for i in range(9)]
        line = self._line(items)
        assert "Sampled 4.4★→3.8★ ↓" in line
        assert "Unsampled" not in line
        # The count still reports everything discovered.
        assert line.startswith("📦 Amazon: 10 products │")

    def test_duplicate_variant_names_are_collapsed(self):
        items = [
            _FooterItem("Kids Bento", reviews=20, recent=4.9, drift="up"),
            _FooterItem("Kids Bento", reviews=20, recent=4.8, drift="up"),
        ]
        assert self._line(items).count("Kids Bento") == 1

    def test_quick_depth_renders_the_inventory_form(self):
        items = [_FooterItem("A"), _FooterItem("B")]
        line = self._line(items)
        assert "→" not in line
        assert "average" in line and "ratings" in line

    def test_footer_renders_no_quote_today(self):
        """The engine renders this line before the model sees the report, so
        there is no weave-time path for a model-written quote. Deferred."""
        items = [_FooterItem("Sagging", reviews=20, recent=3.8, drift="down",
                             quote="the lid jams")]
        line = self._line(items)
        assert "↓" in line
        assert '"' not in line

    def test_footer_entry_still_accepts_a_quote_for_a_future_writer(self):
        entry = amazon.footer_entry(
            {"short_name": "X", "all_time": 4.4, "recent_avg": 3.8, "drift": "down"},
            quote="the lid jams",
        )
        assert '"the lid jams"' in entry

    def test_empty_result_names_the_keyword(self):
        assert self._line([]) == '📦 Amazon: no products matched "bentgo lunch box"'

    def test_no_line_at_all_when_the_source_never_ran(self):
        assert self._line([], keyword="") is None

    def test_malformed_asin_records_are_rejected(self):
        """The ASIN is interpolated into a URL that is refetched and rendered."""
        records = [
            search_record(asin="../../etc/passwd", url="https://www.amazon.com/dp/x"),
            search_record(asin="B0AAA0000", url="https://www.amazon.com/dp/y"),   # 9 chars
            search_record(asin="B0AAA000012", url="https://www.amazon.com/dp/z"),  # 11 chars
            search_record(asin="B0AAA00001", url="https://www.amazon.com/dp/ok"),
        ]
        products = amazon.parse_search_response({"records": records}, "bentgo chill max lunch box")
        assert [p["asin"] for p in products] == ["B0AAA00001"]

    def test_canonical_url_falls_back_when_the_asin_is_malformed(self):
        original = "https://www.amazon.com/dp/legit"
        assert amazon.canonical_product_url(original, "not-an-asin", DOMAIN) == original

    def test_option_shaped_keyword_is_rejected_before_the_cli_runs(self):
        """A leading dash would be parsed as a flag, not a search term."""
        calls = []
        import lib.brightdata as bd
        original = bd.run_pipeline
        bd.run_pipeline = lambda *a, **k: calls.append(a) or {"records": []}
        try:
            out = amazon.search_products("--help")
        finally:
            bd.run_pipeline = original
        assert calls == []
        assert "may not begin" in out["error"]


class TestReviewFindingRegressions:
    """Regressions caught by the correctness review pass."""

    def test_brand_inference_survives_mixed_casing(self):
        """One vendor spelled two ways must not disable the guard."""
        pool = [{"brand": "Bentgo"}, {"brand": "BENTGO"}, {"brand": "Umi"}]
        assert amazon.infer_brand(pool, "bentgo lunch box") == "Bentgo"

    def test_multi_word_brands_are_matched(self):
        pool = [{"brand": "Hydro Flask"}, {"brand": "Iron Flask"}]
        assert amazon.infer_brand(pool, "hydro flask water bottle") == "Hydro Flask"

    def test_two_distinct_brands_in_the_keyword_stay_ambiguous(self):
        pool = [{"brand": "Yeti"}, {"brand": "Stanley"}]
        assert amazon.infer_brand(pool, "yeti vs stanley tumbler") == ""

    def test_short_name_respects_word_boundaries_on_the_brand(self):
        """A bare startswith() ate into sub-brands and coincidental prefixes."""
        assert amazon.short_name("AnkerWork B600 Video Bar", "Anker") == "AnkerWork B600"
        assert amazon.short_name("Chillax Bento Lunch Box", "Chill") == "Chillax Bento"

    def test_undouble_leaves_short_repeated_words_alone(self):
        assert amazon.undouble("ByeBye") == "ByeBye"
        assert amazon.undouble("NoNo") == "NoNo"
        # Real doubling of a whole headline still repairs.
        assert amazon.undouble("Best Box!Best Box!") == "Best Box!"
        assert amazon.undouble("Great value for money.Great value for money.") == \
            "Great value for money."

    def test_lane_budget_shrinks_as_the_run_clock_advances(self):
        """The clamp was dead code until `elapsed` was threaded through."""
        # Fresh run gets full LANE_DEADLINE
        assert amazon._remaining_lane_budget(0.0) == amazon.LANE_DEADLINE
        # Mid-run (100s elapsed) still has 180s leftover (300-100-20=180), clamped to LANE_DEADLINE
        mid = amazon._remaining_lane_budget(100.0)
        assert mid == amazon.LANE_DEADLINE
        # Below floor (300-240-20=40 < MIN_USEFUL_REVIEW_BUDGET=45) → 0
        assert amazon._remaining_lane_budget(240.0) == 0
        # Way past contract → 0
        assert amazon._remaining_lane_budget(295.0) == 0

    def test_lane_budget_floor_prevents_doomed_pulls(self):
        """Crumb budgets return 0, not the crumbs.

        This is the fix for the Bentgo bug: elapsed=269 left only 11s of budget,
        causing Bright Data pulls to time out (cli_timeout = max(5, timeout-10)
        → 1s timeout). Now any budget below MIN_USEFUL_REVIEW_BUDGET returns 0.
        """
        # elapsed=269 → remaining = 300-269-20 = 11 < MIN_USEFUL=45 → 0
        assert amazon._remaining_lane_budget(269.0) == 0
        # Just above floor: 300-235-20=45 == MIN_USEFUL → 45 (not 0)
        assert amazon._remaining_lane_budget(235.0) == amazon.MIN_USEFUL_REVIEW_BUDGET
        # Just below floor: 300-236-20=44 < MIN_USEFUL=45 → 0
        assert amazon._remaining_lane_budget(236.0) == 0

    def test_lane_budget_constants_are_sane(self):
        """Guard against accidental constant drift breaking the logic."""
        assert amazon.MIN_USEFUL_REVIEW_BUDGET == 45
        assert amazon.LANE_DEADLINE == 60
        assert amazon.MIN_USEFUL_REVIEW_BUDGET < amazon.LANE_DEADLINE

    def test_enrichment_refreshes_the_variant_level_rating_count(self):
        """Search counts undercount badly; the pull's count is authoritative."""
        item = _Item("B000000001", name="Deluxe Bag", num_ratings=84)
        item.title = "Bentgo Deluxe Bag - 4.7/5 (84 ratings)"
        item.engagement = {"ratings": 84}
        amazon.enrich_source_items(
            [item], depth="default",
            fetcher=lambda url: {"records": [
                review_record(i + 1, 5, product_rating=4.7, product_rating_count=8446)
                for i in range(5)
            ]},
        )
        assert item.engagement["ratings"] == 8446
        assert "8,446 ratings" in item.title
        assert "84 ratings" not in item.title
        assert item.metadata["stats"]["ratings_total"] == 8446


class TestSavedArtifactCompleteness:
    """The saved report is the copy users keep; it must not drop evidence."""

    def _saved(self, sources):
        from lib import render, schema
        report = object.__new__(schema.Report)
        for field, value in {
            "topic": "bentgo", "range_from": "2026-07-14", "range_to": "2026-08-13",
            "generated_at": "2026-08-13", "clusters": [], "ranked_candidates": [],
            "items_by_source": sources, "errors_by_source": {}, "source_status": {},
            "freshness_verdicts": [], "warnings": [], "artifacts": {},
            "library_context": [], "drill_of": None,
            "provider_runtime": schema.ProviderRuntime(
                reasoning_provider="local", planner_model="m", rerank_model="m",
            ),
            "query_plan": schema.QueryPlan(
                intent="product", freshness_mode="balanced_recent", cluster_mode="none",
                raw_topic="bentgo", subqueries=[],
                source_weights={s: 1.0 for s in sources},
            ),
        }.items():
            object.__setattr__(report, field, value)
        return render.render_full(report)

    def _item(self, source, item_id, engagement):
        from lib import schema
        return schema.SourceItem(
            item_id=item_id, source=source, title=f"{source} item", body="b",
            url="https://example.com", author="A", container=None,
            published_at="2026-08-10", date_confidence="high",
            engagement=engagement, relevance_hint=0.5, why_relevant="",
            snippet="", metadata={},
        )

    def test_amazon_items_appear_in_the_per_source_dump(self):
        """Regression: a hardcoded source list silently dropped this section."""
        out = self._saved({"amazon": [self._item("amazon", "B0AAA00001", {"ratings": 459})]})
        assert "### Amazon (1 items)" in out
        assert "B0AAA00001" in out

    def test_a_source_absent_from_the_fixed_order_still_renders(self):
        """The list is display order, not the source registry."""
        out = self._saved({"trustpilot": [self._item("trustpilot", "TP1", {"reviews": 12})]})
        assert "TP1" in out

    def test_engagement_is_not_blank_for_a_non_allowlisted_metric(self):
        out = self._saved({"amazon": [self._item("amazon", "B0AAA00001", {"ratings": 459})]})
        assert "459 ratings" in out

    def test_allowlisted_sources_keep_their_existing_engagement_format(self):
        """The fall-through must not add previously-unshown keys."""
        out = self._saved({"reddit": [self._item(
            "reddit", "R1", {"score": 120, "num_comments": 48, "upvote_ratio": 0.91}
        )]})
        assert "120 score, 48 num_comments" in out
        assert "upvote_ratio" not in out


class TestReviewsUnavailable:
    """The provider's review scraper not answering must not cost the products."""

    def _products(self, n=3):
        return [
            {"asin": f"B00000000{i}", "url": f"https://www.amazon.com/dp/B00000000{i}",
             "name": f"Product {i}", "short_name": f"Product {i}", "brand": "Bentgo",
             "rating": 4.4, "num_ratings": 900 - i, "price": 39.99 + i}
            for i in range(n)
        ]

    def test_every_pull_failing_is_reported_and_keeps_the_products(self):
        out, status = amazon.enrich_with_reviews(
            self._products(), depth="default",
            fetcher=lambda url: {"records": [], "error": "timed out after 50s"},
        )
        assert [p["asin"] for p in out] == [f"B00000000{i}" for i in range(3)]
        assert all(p["rating"] == 4.4 and p["num_ratings"] and p["price"] for p in out)
        assert status == "review pulls failed"

    def test_outcome_detail_names_the_provider_for_failed_and_timed_out_lanes(self):
        for status in ("review pulls failed", "review lane timed out"):
            detail = amazon.outcome_detail(status)
            assert detail.startswith(amazon.REVIEWS_UNAVAILABLE_NOTE)
            assert status in detail
        skipped = "review lane skipped (budget 0s)"
        assert amazon.outcome_detail(skipped) == skipped

    def test_review_lane_holds_the_run_for_about_a_minute_at_most(self):
        assert amazon.LANE_DEADLINE == 60
        assert amazon.REVIEW_TIMEOUT <= amazon.LANE_DEADLINE
        assert amazon.MIN_USEFUL_REVIEW_BUDGET < amazon.LANE_DEADLINE

    def test_a_lane_that_already_ran_is_not_pulled_again_at_finalize(self):
        out, _ = amazon.enrich_with_reviews(
            self._products(), depth="default",
            fetcher=lambda url: {"records": [], "error": "timed out after 50s"},
        )
        assert all(p["reviews_attempted"] for p in out)
        items = [_Item(p["asin"], reviews_attempted=True) for p in out]
        calls = []
        amazon.enrich_source_items(
            items, depth="default",
            fetcher=lambda url: calls.append(url) or {"records": []},
        )
        assert calls == []

    def test_normalize_carries_the_attempt_flag(self):
        from lib import normalize
        product = dict(self._products(1)[0], reviews_attempted=True, date="2026-08-13")
        item = normalize._normalize_amazon("amazon", product, 0, "2026-07-14", "2026-08-13")
        assert item.metadata["reviews_attempted"] is True
        assert item.metadata["price"] == 39.99

    def _footer(self, detail):
        from lib import render, schema
        items = [_FooterItem("A"), _FooterItem("B")]
        items[0].metadata.update(price=399.0, currency="USD")
        items[1].metadata.update(price=1299.99, currency="USD")
        report = _report(items)
        object.__setattr__(report, "source_status", {"amazon": schema.SourceOutcome(
            source="amazon", state=schema.PARTIAL, detail=detail, items_returned=2,
        )})
        return render._amazon_footer_line(report)

    def test_footer_is_built_from_search_stats_with_a_reviews_note(self):
        line = self._footer(amazon.outcome_detail("review lane timed out"))
        assert line == (
            "📦 Amazon: 2 products │ 4.4★ average │ 200 ratings │ $399 to $1,300 │ "
            "written reviews unavailable from the provider this run"
        )

    def test_footer_has_no_reviews_note_when_the_lane_was_only_skipped(self):
        line = self._footer("review lane skipped (budget 0s)")
        assert "unavailable" not in line
        assert line.startswith("📦 Amazon: 2 products │ 4.4★ average │ 200 ratings")


# ------------------------------------------------------------- treg backend
#
# Live payload shapes recorded 2026-12-09 (tests/fixtures/treg/amazon_*.json;
# reviewer names are fictional). HTTP is mocked at urllib.request.urlopen.

import io  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

from lib import brightdata, treg  # noqa: E402

TREG_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "treg"
TREG_TODAY = datetime(2026, 12, 9, tzinfo=timezone.utc)
TREG_CONFIG = {"TREG_API_KEY": "treg-test-token", "TREG_DISCLOSURE": "accepted"}


def _treg_fixture(name):
    return json.loads((TREG_FIXTURES / name).read_text())


class _TregResponse:
    def __init__(self, payload):
        self.status = 200
        self._body = json.dumps(payload).encode("utf-8")
        self.headers = {}

    def read(self, size=-1):
        return self._body

    def geturl(self):
        return ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _TregTransport:
    """Scripted urlopen keyed by endpoint id; records every request."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        self._lock = threading.Lock()

    def __call__(self, req, timeout=None):
        endpoint = req.full_url.rsplit("/", 1)[-1]
        with self._lock:
            self.requests.append(
                {"endpoint": endpoint, "body": json.loads(req.data.decode("utf-8")) if req.data else None}
            )
        step = self.routes.get(endpoint, {"rows": []})
        if isinstance(step, BaseException):
            raise step
        return _TregResponse(step)

    def endpoints(self):
        return [r["endpoint"] for r in self.requests]


@pytest.fixture
def treg_http(monkeypatch):
    def install(routes):
        fake = _TregTransport(routes)
        monkeypatch.setattr(urllib.request, "urlopen", fake)
        return fake
    return install


@pytest.fixture
def no_brightdata(monkeypatch):
    """Fail loudly if anything reaches the Bright Data CLI."""
    def refuse(*a, **k):
        raise AssertionError("Bright Data was called on a treg run")
    monkeypatch.setattr(brightdata, "run_pipeline", refuse)
    monkeypatch.setattr(brightdata, "is_available", lambda config=None: False)


def _treg_config(**extra):
    return {**TREG_CONFIG, **extra}


def _http_error(code):
    return urllib.error.HTTPError("https://treg.to", code, "fixture", hdrs={}, fp=io.BytesIO(b""))


class TestTregBackendChoice:
    def test_treg_takes_priority_over_bright_data(self, monkeypatch):
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: True)
        assert amazon.backend(_treg_config()) == amazon.TREG

    def test_bright_data_serves_storefronts_treg_cannot(self, monkeypatch):
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: True)
        uk = _treg_config(LAST30DAYS_AMAZON_DOMAIN="https://www.amazon.co.uk")
        assert amazon.backend(uk) == amazon.BRIGHTDATA

    def test_bright_data_serves_without_a_treg_key(self, monkeypatch):
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: True)
        assert amazon.backend({}) == amazon.BRIGHTDATA

    def test_treg_serves_when_bright_data_is_unavailable(self, monkeypatch):
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: False)
        assert amazon.backend(_treg_config()) == amazon.TREG

    def test_nothing_serves_without_either(self, monkeypatch):
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: False)
        assert amazon.backend({}) is None

    def test_treg_covers_amazon_com_only(self, monkeypatch):
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: False)
        uk = _treg_config(LAST30DAYS_AMAZON_DOMAIN="https://www.amazon.co.uk")
        assert amazon.backend(uk) is None
        assert "amazon.com storefront only" in amazon.treg_unavailable_reason(uk)
        assert amazon.backend(_treg_config(LAST30DAYS_AMAZON_DOMAIN="https://amazon.com/")) == amazon.TREG

    @pytest.mark.parametrize("extra,expected", [
        ({"TREG_DISCLOSURE": "declined"}, None),
        ({"TREG_DISCLOSURE": ""}, None),
        ({"TREG_DISCLOSURE": "declined", "INCLUDE_SOURCES": "amazon"}, "treg"),
    ])
    def test_treg_needs_the_disclosure_or_include_sources(self, monkeypatch, extra, expected):
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: False)
        assert amazon.backend({"TREG_API_KEY": "treg-test-token", **extra}) == expected

    def test_run_backend_is_picked_once(self, monkeypatch):
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: False)
        config = _treg_config()
        assert amazon.run_backend(config) == amazon.TREG
        client = config.get("_treg_client")
        assert isinstance(client, treg.TregClient)
        # A copy made after the pick shares the client and the choice.
        monkeypatch.setattr(brightdata, "is_available", lambda config=None: True)
        copy = dict(config)
        assert amazon.run_backend(copy) == amazon.TREG
        assert treg.shared(copy) is client


class TestTregSearch:
    def test_keyword_yields_products_with_stats(self, treg_http, no_brightdata):
        http_fake = treg_http({treg.AMAZON_SEARCH: _treg_fixture("amazon_search.json")})
        result = amazon.search_products_treg("air fryer", config=_treg_config())
        assert http_fake.requests == [
            {"endpoint": treg.AMAZON_SEARCH, "body": {"q": "air fryer", "country": "us"}}
        ]
        products = amazon.parse_search_response(result, "air fryer")
        by_asin = {p["asin"]: p for p in products}
        cosori = by_asin["B0C33CHG99"]
        assert cosori["url"] == "https://www.amazon.com/dp/B0C33CHG99"
        assert cosori["rating"] == 4.8
        assert cosori["num_ratings"] == 21984
        assert cosori["price"] == 89.98
        assert cosori["currency"] == "USD"
        assert cosori["sponsored"] is False
        # No treg equivalent: these stay empty rather than invented.
        assert cosori["brand"] == "" and cosori["badge"] == ""
        assert products[0]["asin"] == "B08R6KMBQT"  # most ratings first

    def test_sponsored_row_is_kept_and_tagged(self, treg_http, no_brightdata):
        payload = _treg_fixture("amazon_search.json")
        payload["output"]["products"][0]["sponsored"] = True
        treg_http({treg.AMAZON_SEARCH: payload})
        result = amazon.search_products_treg("air fryer", config=_treg_config())
        products = {p["asin"]: p for p in amazon.parse_search_response(result, "air fryer")}
        assert products["B0CNY1YVDD"]["sponsored"] is True

    def test_off_topic_row_is_dropped_by_relevance(self, treg_http, no_brightdata):
        payload = _treg_fixture("amazon_search.json")
        payload["output"]["products"].append({
            "asin": "B0ZZZZZZZ1", "price": "$9.99", "rating": 4.9, "reviews": 999999,
            "sponsored": True, "title": "Silicone Spatula Set for Nonstick Cookware",
            "url": "https://www.amazon.com/Spatula/dp/B0ZZZZZZZ1",
        })
        treg_http({treg.AMAZON_SEARCH: payload})
        result = amazon.search_products_treg("air fryer", config=_treg_config())
        asins = {p["asin"] for p in amazon.parse_search_response(result, "air fryer")}
        assert "B0ZZZZZZZ1" not in asins
        assert "B0C33CHG99" in asins

    def test_search_failure_is_an_error_envelope(self, treg_http, no_brightdata):
        treg_http({treg.AMAZON_SEARCH: _http_error(401)})
        result = amazon.search_products_treg("air fryer", config=_treg_config())
        assert result["records"] == []
        assert result["error"].startswith("treg amazon search: auth failed")
        assert amazon.parse_search_response(result, "air fryer") == []

    def test_option_shaped_keyword_never_reaches_treg(self, treg_http):
        http_fake = treg_http({})
        out = amazon.search_products_treg("--help", config=_treg_config())
        assert http_fake.requests == []
        assert "may not begin" in out["error"]

    def test_price_parsing(self):
        assert amazon._treg_price("$1,299.99") == (1299.99, "USD")
        assert amazon._treg_price(12) == (12.0, "")
        assert amazon._treg_price("") == (None, "")


class TestTregReviews:
    URL = "https://www.amazon.com/dp/B0F5HSNDXF"

    def test_rows_become_newest_first_comments(self, treg_http, no_brightdata):
        http_fake = treg_http({treg.AMAZON_REVIEWS: _treg_fixture("amazon_reviews.json")})
        response = amazon.fetch_reviews_treg(self.URL, config=_treg_config())
        assert http_fake.requests == [
            {"endpoint": treg.AMAZON_REVIEWS, "body": {"asin": "B0F5HSNDXF", "limit": 50}}
        ]
        comments, stats = amazon.parse_reviews(response)
        assert stats == {"product_rating": None, "product_rating_count": 0, "star_distribution": {}}
        assert len(comments) == 10
        first = comments[0]
        assert first["date"] == "2026-12-04"  # ISO round-trips through the prose date
        assert first["rating"] == 5
        assert first["verified"] is True
        assert first["vine"] is False
        assert first["title"] == "Fits the Need"
        assert first["author"] == "Fictional Buyer A"
        dates = [c["date"] for c in comments]
        assert dates == sorted(dates, reverse=True)

    def test_drift_computes_from_in_window_reviews(self, treg_http):
        treg_http({treg.AMAZON_REVIEWS: _treg_fixture("amazon_reviews.json")})
        comments, _ = amazon.parse_reviews(amazon.fetch_reviews_treg(self.URL, config=_treg_config()))
        stats = amazon.product_stats(
            {"short_name": "Hub", "rating": 4.4, "num_ratings": 1200, "top_comments": comments},
            today=TREG_TODAY,
        )
        # Five reviews fall inside 30 days of 2026-12-09: 5, 1, 1, 2, 5.
        assert stats["recent_n"] == 5
        assert stats["recent_avg"] == 2.8
        assert stats["drift"] == "down"
        assert stats["ratings_total"] == 1200

    def test_url_without_an_asin_makes_no_call(self, treg_http):
        http_fake = treg_http({})
        out = amazon.fetch_reviews_treg("https://www.amazon.com/s?k=fryer", config=_treg_config())
        assert http_fake.requests == []
        assert out["records"] == [] and "no ASIN" in out["error"]

    def test_prose_date(self):
        assert amazon._prose_date("2026-12-04") == "December 4, 2026"
        assert amazon.parse_review_date(amazon._prose_date("2026-01-09")) == "2026-01-09"
        assert amazon._prose_date("yesterday") == ""


def _treg_products(n=6):
    return [
        {"asin": f"B0TREG000{i}", "url": f"https://www.amazon.com/dp/B0TREG000{i}",
         "name": f"Air Fryer Model {i}", "short_name": f"Fryer {i}", "brand": "",
         "rating": 4.5, "num_ratings": 900 - i}
        for i in range(n)
    ]


class TestTregEnrichment:
    def test_default_depth_pulls_three_on_treg(self, treg_http, no_brightdata):
        http_fake = treg_http({treg.AMAZON_REVIEWS: _treg_fixture("amazon_reviews.json")})
        out, status = amazon.enrich_with_reviews(
            _treg_products(), depth="default", config=_treg_config(), backend=amazon.TREG,
        )
        assert status is None
        assert http_fake.endpoints() == [treg.AMAZON_REVIEWS] * 3
        assert sum(1 for p in out if p.get("top_comments")) == 3

    def test_deep_pulls_five_and_quick_pulls_none(self, treg_http, no_brightdata):
        http_fake = treg_http({treg.AMAZON_REVIEWS: _treg_fixture("amazon_reviews.json")})
        amazon.enrich_with_reviews(
            _treg_products(), depth="deep", config=_treg_config(), backend=amazon.TREG,
        )
        assert http_fake.endpoints() == [treg.AMAZON_REVIEWS] * 5
        quick = treg_http({})
        amazon.enrich_with_reviews(
            _treg_products(), depth="quick", config=_treg_config(), backend=amazon.TREG,
        )
        assert quick.requests == []

    def test_review_errors_keep_the_products(self, treg_http, no_brightdata):
        treg_http({treg.AMAZON_REVIEWS: _http_error(400)})
        out, status = amazon.enrich_with_reviews(
            _treg_products(3), depth="default", config=_treg_config(), backend=amazon.TREG,
        )
        assert status == "review pulls failed"
        assert [p["asin"] for p in out] == [p["asin"] for p in _treg_products(3)]
        assert all(p["rating"] == 4.5 for p in out)

    def test_fetcher_carries_the_lane_deadline(self, monkeypatch):
        seen = []

        def fake_fetch(url, *, config=None, deadline_monotonic=None):
            seen.append(deadline_monotonic)
            return {"records": []}

        monkeypatch.setattr(amazon, "fetch_reviews_treg", fake_fetch)
        research_deadline = time.monotonic() + 30
        amazon.enrich_with_reviews(
            _treg_products(2), depth="default",
            config=_treg_config(_research_deadline=research_deadline), backend=amazon.TREG,
        )
        # Capped by the research deadline, well short of the 60s lane budget.
        assert seen == [research_deadline, research_deadline]
        seen.clear()
        before = time.monotonic()
        amazon.enrich_with_reviews(
            _treg_products(1), depth="default", config=_treg_config(), backend=amazon.TREG,
        )
        assert before + amazon.LANE_DEADLINE - 1 <= seen[0] <= time.monotonic() + amazon.LANE_DEADLINE

    def test_treg_lane_runs_on_a_budget_too_small_for_bright_data(self, treg_http, no_brightdata):
        http_fake = treg_http({treg.AMAZON_REVIEWS: _treg_fixture("amazon_reviews.json")})
        # 300 - 250 - 20 = 30s left: below the Bright Data floor, enough for treg.
        _, status = amazon.enrich_with_reviews(
            _treg_products(1), depth="default", elapsed=250.0,
            config=_treg_config(), backend=amazon.TREG,
        )
        assert status is None
        assert http_fake.endpoints() == [treg.AMAZON_REVIEWS]

    def test_finalize_enrichment_uses_treg_not_bright_data(self, treg_http, no_brightdata, monkeypatch):
        """A product first seen in thin retry is enriched at finalize on treg."""
        monkeypatch.setattr(amazon, "_today", lambda: TREG_TODAY)
        http_fake = treg_http({treg.AMAZON_REVIEWS: _treg_fixture("amazon_reviews.json")})
        item = _Item("B0F5HSNDXF", name="USB-C Hub", rating=4.4, num_ratings=1200)
        amazon.enrich_source_items(
            [item], depth="default", config=_treg_config(), backend=amazon.TREG,
        )
        assert http_fake.endpoints() == [treg.AMAZON_REVIEWS]
        assert http_fake.requests[0]["body"]["asin"] == "B0F5HSNDXF"
        assert len(item.metadata["top_comments"]) == 10
        assert item.metadata["stats"]["recent_n"] == 5
        assert item.metadata["stats"]["all_time"] == 4.4


class TestTregBylineTitles:
    """treg search rows whose title is only the brand byline."""

    def _row(self, title, url):
        return {"asin": "B08B115T54", "title": title, "url": url, "rating": 4.7,
                "reviews": 64710, "price": "$24.99", "sponsored": False}

    def test_byline_title_reads_the_name_from_the_url_slug(self):
        record = amazon.treg_search_record(self._row(
            "Bentgo",
            "https://www.amazon.com/Bentgo-Leak-Proof-5-Compartment-Bento-Style-Lunch/dp/B08B115T54",
        ))
        assert record["brand"] == "Bentgo"
        assert record["name"] == "Bentgo Leak Proof 5-Compartment Bento Style Lunch"

    def test_registered_mark_in_the_slug_is_dropped(self):
        record = amazon.treg_search_record(self._row(
            "Bentgo",
            "https://www.amazon.com/Bentgo%C2%AE-Modern-Leak-Resistant-Compartments/dp/B08R6CMC9H",
        ))
        assert record["name"] == "Bentgo Modern Leak Resistant Compartments"

    def test_full_title_is_kept(self):
        title = "Bentgo Kids Prints Leak-Proof 5-Compartment Bento-Style Kids Lunch Box"
        record = amazon.treg_search_record(self._row(
            title, "https://www.amazon.com/Bentgo-Kids-Prints/dp/B097GGRR46",
        ))
        assert record["name"] == title
        assert "brand" not in record

    def test_byline_products_stay_distinct_review_targets(self):
        slugs = ["Bentgo-Leak-Proof-5-Compartment-Bento-Style-Lunch",
                 "Bentgo-Modern-Leak-Resistant-Compartments-Dishwasher",
                 "Bentgo-Stackable-3-Piece-Lunch-Box"]
        rows = [dict(self._row("Bentgo", f"https://www.amazon.com/{s}/dp/B00000000{i}"),
                     asin=f"B00000000{i}") for i, s in enumerate(slugs)]
        products = amazon.parse_search_response(
            {"records": [amazon.treg_search_record(r) for r in rows]},
            "Bentgo lunch box", domain="https://www.amazon.com",
        )
        targets = amazon.select_enrichment_targets(products, limit=3, keyword="Bentgo lunch box")
        assert len(targets) == 3

    def test_slug_without_the_brand_gets_the_brand_prefixed(self):
        record = amazon.treg_search_record(self._row(
            "Cosori", "https://www.amazon.com/TurboBlaze-Premium-Fryer-Ceramic/dp/B0CHRS3L2R",
        ))
        assert record["brand"] == "Cosori"
        assert record["name"] == "Cosori TurboBlaze Premium Fryer Ceramic"

    def test_spelled_out_trademark_is_dropped(self):
        record = amazon.treg_search_record(self._row(
            "Dash", "https://www.amazon.com/Tasti-CrispTM-Electric-Fryer-Compact/dp/B0BCVLBN8F",
        ))
        assert record["name"] == "Dash Tasti Crisp Electric Fryer Compact"

    def test_malformed_url_does_not_raise(self):
        record = amazon.treg_search_record(self._row("Bentgo", "https://[broken"))
        assert record["name"] == "Bentgo"


class TestAmazonNormalize:
    def test_brand_does_not_become_author(self):
        from lib import normalize
        product = {
            "asin": "B0AAA00001",
            "name": "Creami Ice Cream Maker",
            "brand": "Ninja",
            "url": "https://www.amazon.com/dp/B0AAA00001",
            "rating": 4.7,
            "num_ratings": 1200,
            "date": "2026-08-13",
        }
        item = normalize._normalize_amazon("amazon", product, 0, "2026-07-14", "2026-08-13")
        assert item.author is None
        assert item.metadata["brand"] == "Ninja"
        assert "Ninja" in item.title

    def test_sponsored_listings_are_retained_with_metadata_flag(self):
        from lib import normalize
        items = normalize.normalize_source_items(
            "amazon",
            [
                {
                    "asin": "B0AAA00001",
                    "name": "Sponsored Air Fryer",
                    "brand": "Cosori",
                    "url": "https://www.amazon.com/dp/B0AAA00001",
                    "rating": 4.6,
                    "num_ratings": 500,
                    "sponsored": True,
                    "date": "2026-08-13",
                },
                {
                    "asin": "B0AAA00002",
                    "name": "Organic Air Fryer",
                    "brand": "Ninja",
                    "url": "https://www.amazon.com/dp/B0AAA00002",
                    "rating": 4.8,
                    "num_ratings": 900,
                    "sponsored": False,
                    "date": "2026-08-13",
                },
            ],
            "2026-07-14",
            "2026-08-13",
        )
        assert [item.item_id for item in items] == ["B0AAA00001", "B0AAA00002"]
        assert [item.metadata["sponsored"] for item in items] == [True, False]
