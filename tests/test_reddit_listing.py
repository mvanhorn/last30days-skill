"""Tests for scripts/lib/reddit_listing.py — keyless scored listing scrape."""

from pathlib import Path
from unittest import mock

from lib import reddit_listing as rl

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "reddit_listing_cards_sample.html"


def _html():
    return FIXTURE.read_text(encoding="utf-8")


class TestParseCards:
    """parse_cards reads <shreddit-post> cards into scored post dicts."""

    def test_parses_five_cards(self):
        posts = rl.parse_cards(_html(), query="netherlands")
        assert len(posts) == 5

    def test_real_score_and_count(self):
        posts = rl.parse_cards(_html())
        top = posts[0]
        assert top["score"] == 52692           # the real upvote count
        assert top["engagement"]["score"] == 52692
        assert top["num_comments"] == 1743
        assert top["engagement"]["num_comments"] == 1743

    def test_normalized_shape(self):
        post = rl.parse_cards(_html())[0]
        required = {"id", "title", "url", "score", "num_comments", "subreddit",
                    "created_utc", "author", "selftext", "date",
                    "engagement", "relevance", "why_relevant", "metadata"}
        assert required.issubset(set(post.keys()))
        assert post["why_relevant"] == "Reddit listing"
        assert post["metadata"]["post_id"]  # post id captured for backfill

    def test_fields_populated(self):
        post = rl.parse_cards(_html())[0]
        assert post["title"]
        assert post["author"] == "AdSpecialist6598"
        assert post["subreddit"] == "technology"
        assert "/comments/" in post["url"]
        assert post["date"] and len(post["date"]) == 10

    def test_empty_html_returns_empty(self):
        assert rl.parse_cards("") == []
        assert rl.parse_cards("<div>no cards</div>") == []


class TestListingUrl:
    def test_top_includes_timeframe(self):
        u = rl._listing_url("technology", "top")
        assert "community-more-posts/top/" in u and "name=technology" in u and "t=month" in u

    def test_hot_no_timeframe(self):
        u = rl._listing_url("r/technology", "hot")
        assert "community-more-posts/hot/" in u and "name=technology" in u and "t=" not in u
        assert ".json" not in u


class TestFetchListings:
    def test_dedupes_across_sorts(self):
        with mock.patch.object(rl.http, "get_text", return_value=_html()):
            posts = rl.fetch_listings(["technology"], depth="default")
        urls = [p["url"] for p in posts]
        assert len(urls) == len(set(urls))  # top + hot return same cards -> deduped

    def test_no_subreddits_returns_empty(self):
        assert rl.fetch_listings([], depth="default") == []

    def test_all_fetches_fail_returns_empty(self):
        with mock.patch.object(rl.http, "get_text", return_value=None):
            assert rl.fetch_listings(["technology"]) == []


class TestFetchDiscoveryListingsFallback:
    """fetch_discovery_listings supplements with arctic-shift. Arctic is recency-only
    and cannot "recover" failed hot/top/rising lanes — errors are preserved."""

    def test_arctic_supplement_preserves_shreddit_errors(self):
        """Arctic supplements posts but cannot clear shreddit errors (recency-only)."""
        arctic_post = {
            "id": "", "title": "matcha farm tour", "url": "https://www.reddit.com/r/tea/comments/abc/x/",
            "score": 406, "num_comments": 88, "subreddit": "tea", "created_utc": None,
            "author": "u", "selftext": "", "date": "2026-07-02",
            "engagement": {"score": 406, "num_comments": 88, "upvote_ratio": None},
            "relevance": 0.5, "why_relevant": "Reddit listing (arctic-shift)",
            "metadata": {"post_id": "abc"},
        }
        with mock.patch.object(rl.http, "get_text", return_value=None), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[arctic_post]) as arctic:
            result = rl.fetch_discovery_listings(["tea"], query="matcha", depth="quick")
        assert result["items"] == [arctic_post]
        # Arctic is recency-only — it can supplement but cannot "recover" a failed
        # rising/top lane. Errors for failed shreddit lanes are preserved.
        assert result["errors"]  # shreddit errors preserved
        arctic.assert_called_once()

    def test_errors_preserved_when_both_shreddit_and_arctic_empty(self):
        with mock.patch.object(rl.http, "get_text", return_value=None), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[]):
            result = rl.fetch_discovery_listings(["tea"], query="matcha", depth="quick")
        assert result["items"] == []
        assert result["errors"]  # the shreddit failures still surface

    def test_arctic_supplements_shreddit_success(self):
        """Arctic is always called to supplement shreddit; results are deduped."""
        arctic_post = {
            "id": "", "title": "netherlands tech news extra", "url": "https://www.reddit.com/r/technology/comments/arctic/x/",
            "score": 100, "num_comments": 10, "subreddit": "technology", "created_utc": None,
            "author": "u", "selftext": "", "date": "2026-07-02",
            "engagement": {"score": 100, "num_comments": 10, "upvote_ratio": None},
            "relevance": 0.5, "why_relevant": "Reddit listing (arctic-shift)",
            "metadata": {"post_id": "arctic"},
        }
        with mock.patch.object(rl.http, "get_text", return_value=_html()), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[arctic_post]) as arctic:
            result = rl.fetch_discovery_listings(["technology"], query="netherlands", depth="quick")
        # Both shreddit cards and arctic supplement should be in the result.
        urls = {item["url"] for item in result["items"]}
        assert arctic_post["url"] in urls
        assert len(result["items"]) > 1  # shreddit + arctic
        assert result["errors"] == []
        arctic.assert_called_once()

    def test_no_subreddits_skips_fallback(self):
        with mock.patch("lib.reddit_arctic.fetch_listings") as arctic:
            result = rl.fetch_discovery_listings([], query="matcha", depth="quick")
        assert result == {"items": [], "errors": []}
        arctic.assert_not_called()

    def test_multi_sub_partial_arctic_keeps_all_shreddit_errors(self):
        """AE4: arctic supplements but cannot clear shreddit sort-lane errors."""
        # Request tea and coffee; shreddit fails for both, arctic returns tea posts.
        arctic_post = {
            "id": "", "title": "matcha farm tour", "url": "https://www.reddit.com/r/tea/comments/abc/x/",
            "score": 406, "num_comments": 88, "subreddit": "tea", "created_utc": None,
            "author": "u", "selftext": "", "date": "2026-07-02",
            "engagement": {"score": 406, "num_comments": 88, "upvote_ratio": None},
            "relevance": 0.5, "why_relevant": "Reddit listing (arctic-shift)",
            "metadata": {"post_id": "abc"},
        }
        with mock.patch.object(rl.http, "get_text", return_value=None), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[arctic_post]):
            result = rl.fetch_discovery_listings(["tea", "coffee"], query="matcha", depth="quick")
        assert result["items"] == [arctic_post]
        # Both subs had shreddit errors. Arctic is recency-only and cannot recover
        # failed sort lanes, so ALL errors are preserved.
        coffee_errors = [e for e in result["errors"] if "r/coffee" in e.lower()]
        assert coffee_errors, "shreddit errors for coffee should be preserved"
        tea_errors = [e for e in result["errors"] if "r/tea" in e.lower()]
        assert tea_errors, "arctic supplement cannot clear shreddit sort-lane errors"

    def test_arctic_rows_failing_keyword_gate_keep_errors(self):
        """AE5: arctic rows that fail the keyword gate do not count as recovery."""
        # Arctic returns a row from tea, but the title doesn't match the query.
        offtopic_post = {
            "id": "", "title": "best oolong guide", "url": "https://www.reddit.com/r/tea/comments/xyz/x/",
            "score": 999, "num_comments": 200, "subreddit": "tea", "created_utc": None,
            "author": "u", "selftext": "", "date": "2026-07-02",
            "engagement": {"score": 999, "num_comments": 200, "upvote_ratio": None},
            "relevance": 0.0, "why_relevant": "Reddit listing (arctic-shift)",
            "metadata": {"post_id": "xyz"},
        }
        with mock.patch.object(rl.http, "get_text", return_value=None), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[offtopic_post]):
            result = rl.fetch_discovery_listings(["tea"], query="matcha", depth="quick")
        # "matcha" is not in "best oolong guide", so the row fails the keyword gate.
        # With no surviving rows, arctic didn't effectively recover → errors kept.
        assert result["items"] == []
        assert result["errors"], "keyword-rejected rows should not clear errors"

    def test_empty_query_skips_keyword_gate(self):
        """Global --discover (empty query) skips the keyword gate entirely."""
        offtopic_post = {
            "id": "", "title": "best oolong guide", "url": "https://www.reddit.com/r/tea/comments/xyz/x/",
            "score": 999, "num_comments": 200, "subreddit": "tea", "created_utc": None,
            "author": "u", "selftext": "", "date": "2026-07-02",
            "engagement": {"score": 999, "num_comments": 200, "upvote_ratio": None},
            "relevance": 0.0, "why_relevant": "Reddit listing (arctic-shift)",
            "metadata": {"post_id": "xyz"},
        }
        with mock.patch.object(rl.http, "get_text", return_value=None), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[offtopic_post]):
            # Empty query = global discover, no keyword gate.
            result = rl.fetch_discovery_listings(["tea"], query="", depth="quick")
        # No keyword gate → post survives. But arctic is recency-only, so shreddit
        # errors for failed sort lanes are preserved.
        assert result["items"] == [offtopic_post]
        assert result["errors"]  # shreddit errors preserved despite arctic supplement


class TestSortLaneErrorPreservation:
    """Verify errors are cleared per (sub, sort) pair, not per subreddit."""

    def test_shreddit_partial_success_keeps_failed_sort_errors(self):
        """One sort succeeds, another fails → only the failed lane's error is kept.

        This is the key test: shreddit rising succeeds for a sub, shreddit top fails,
        arctic supplements with recency posts. The failed top error is preserved
        because arctic is recency-only and cannot claim to have recovered a "top" lane.
        """
        # Shreddit returns posts for "rising" but None for "top".
        def shreddit_response(url, *args, **kwargs):
            if "rising" in url:
                return _html()  # success for rising
            return None  # fail for top

        arctic_post = {
            "id": "", "title": "extra from arctic", "url": "https://www.reddit.com/r/technology/comments/arctic/x/",
            "score": 100, "num_comments": 10, "subreddit": "technology", "created_utc": None,
            "author": "u", "selftext": "", "date": "2026-07-02",
            "engagement": {"score": 100, "num_comments": 10, "upvote_ratio": None},
            "relevance": 0.5, "why_relevant": "Reddit listing (arctic-shift)",
            "metadata": {"post_id": "arctic"},
        }
        with mock.patch.object(rl.http, "get_text", side_effect=shreddit_response), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[arctic_post]):
            result = rl.fetch_discovery_listings(["technology"], query="netherlands", depth="quick")

        # Shreddit rising succeeded → no error for rising.
        # Shreddit top failed → error for top is preserved.
        # Arctic supplement cannot clear shreddit errors (recency-only).
        rising_errors = [e for e in result["errors"] if "rising" in e.lower()]
        top_errors = [e for e in result["errors"] if " top:" in e.lower()]
        assert not rising_errors, "successful rising lane should have no error"
        assert top_errors, "failed top lane error should be preserved"
        # Posts from both shreddit and arctic should be in the result.
        assert len(result["items"]) > 1

    def test_arctic_does_not_recover_shreddit_sort_lanes(self):
        """Arctic supplement adds posts but cannot clear shreddit sort-lane errors."""
        arctic_post = {
            "id": "", "title": "foobar topic", "url": "https://www.reddit.com/r/foobar/comments/abc/x/",
            "score": 500, "num_comments": 50, "subreddit": "foobar", "created_utc": None,
            "author": "u", "selftext": "", "date": "2026-07-02",
            "engagement": {"score": 500, "num_comments": 50, "upvote_ratio": None},
            "relevance": 0.5, "why_relevant": "Reddit listing (arctic-shift)",
            "metadata": {"post_id": "abc"},
        }
        # Shreddit fails for both subs; arctic supplements for foobar only.
        with mock.patch.object(rl.http, "get_text", return_value=None), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[arctic_post]):
            result = rl.fetch_discovery_listings(["foo", "foobar"], query="topic", depth="quick")
        # Arctic is recency-only — it cannot recover failed rising/top lanes.
        # ALL shreddit errors should be preserved.
        assert result["items"] == [arctic_post]
        foo_errors = [e for e in result["errors"] if e.lower().startswith("r/foo ")]
        assert foo_errors, "shreddit errors for r/foo should be preserved"
        foobar_errors = [e for e in result["errors"] if e.lower().startswith("r/foobar ")]
        assert foobar_errors, "arctic cannot clear shreddit errors — foobar errors preserved"


class TestMatchesDiscoveryDomainParity:
    """Verify the copied _matches_discovery_domain stays in sync with pipeline.py."""

    def test_parity_with_pipeline_implementation(self):
        # Import both implementations and verify they agree on test cases.
        from lib import pipeline
        test_cases = [
            ("matcha", "matcha farm tour", True),
            ("matcha", "best oolong guide", False),
            ("AI", "New AI model release", True),  # "ai" is generic but no anchors → use domain_terms
            ("OpenClaw", "My OpenClaw setup", True),
            ("OpenClaw", "Generic post about nothing", False),
            ("Stripe payments", "Stripe is great", True),
            ("bias", "cognitive bias research", True),  # no naive stem corruption
        ]
        for domain, text, expected in test_cases:
            pipeline_result = pipeline._matches_discovery_domain(domain, text)
            listing_result = rl._matches_discovery_domain(domain, text)
            assert pipeline_result == listing_result, (
                f"Parity mismatch for ({domain!r}, {text!r}): "
                f"pipeline={pipeline_result}, listing={listing_result}"
            )
            assert pipeline_result == expected, (
                f"Expected {expected} for ({domain!r}, {text!r}), got {pipeline_result}"
            )



_JS_CHALLENGE_PAGE = (
    "<html><head><title>Reddit</title></head><body>"
    '<form hidden method="GET" action="/rising/">'
    '<input type="hidden" name="solution" />'
    '<input type="hidden" name="js_challenge" value="1"/>'
    '<input type="hidden" name="jsc_token" value="abc123"/>'
    "</form></body></html>"
)
_INTERSTITIAL = "Unrecognized response (Reddit listing interstitial: HTTP 2xx with no post cards)"


def _old_thing(fullname, title, *, score="120", comments="45", promoted="false", nsfw="false",
               sub_type="public", timestamp="1797631748000", title_class="title may-blank"):
    pid = fullname.split("_", 1)[1]
    return (
        f'<div class=" thing id-{fullname} odd link " data-fullname="{fullname}" '
        f'data-author="poster" data-subreddit="technology" data-subreddit-type="{sub_type}" '
        f'data-timestamp="{timestamp}" '
        f'data-permalink="/r/technology/comments/{pid}/slug/" data-score="{score}" '
        f'data-comments-count="{comments}" data-promoted="{promoted}" data-nsfw="{nsfw}">'
        f'<div class="entry"><p class="title"><a class="{title_class}" href="/x">{title}</a></p></div>'
        "</div>"
    )


def _old_page(*things, side=""):
    return (
        '<html><body class="listing-page loggedin">'
        f'<div class="side">{side}</div>'
        '<div id="siteTable" class="sitetable linklisting">' + "".join(things) + "</div>"
        '<div class="nav-buttons"></div>'
        f"<div class='footer'>{side}</div></body></html>"
    )


class TestJsChallenge:
    def test_rall_js_challenge_is_an_interstitial_not_schema_drift(self):
        problem = rl._listing_body_problem("all", _JS_CHALLENGE_PAGE)
        assert problem == "Reddit listing interstitial: HTTP 2xx with no post cards"

    def test_subreddit_js_challenge_is_an_interstitial(self):
        assert rl._listing_body_problem("technology", _JS_CHALLENGE_PAGE) == (
            "Reddit listing interstitial: HTTP 2xx with no post cards"
        )


class TestParseOldListing:
    def test_parses_scores_comments_and_dates(self):
        page = _old_page(_old_thing("t3_aaa111", "First &amp; best"), _old_thing("t3_bbb222", "Second", score="7"))
        posts = rl.parse_old_listing(page, query="best")
        assert [p["title"] for p in posts] == ["First & best", "Second"]
        top = posts[0]
        assert top["score"] == 120 and top["engagement"]["score"] == 120
        assert top["num_comments"] == 45
        assert top["subreddit"] == "technology"
        assert top["url"] == "https://www.reddit.com/r/technology/comments/aaa111/slug/"
        assert top["metadata"]["post_id"] == "aaa111"
        assert top["date"] == "2026-12-18"
        assert top["created_utc"] == 1797631748.0
        assert top["why_relevant"] == "Reddit listing"

    def test_skips_promoted_nsfw_and_private_communities(self):
        page = _old_page(
            _old_thing("t3_ccc333", "Ad", promoted="true"),
            _old_thing("t3_ddd444", "Adult", nsfw="true"),
            _old_thing("t3_fff666", "Members only", sub_type="private"),
            _old_thing("t3_ggg777", "Paid", sub_type="gold_restricted"),
            _old_thing("t3_eee555", "Kept"),
        )
        assert [p["title"] for p in rl.parse_old_listing(page)] == ["Kept"]

    def test_reads_only_the_main_listing(self):
        page = _old_page(_old_thing("t3_eee555", "Kept"), side=_old_thing("t3_hhh888", "Sidebar"))
        assert [p["title"] for p in rl.parse_old_listing(page)] == ["Kept"]
        assert rl.parse_old_listing(_old_thing("t3_iii999", "No listing")) == []

    def test_ignores_comment_things_and_empty_pages(self):
        comment = '<div class=" thing comment" data-fullname="t1_zzz" data-permalink="/r/x/comments/1/y/z/"><a class="title">c</a></div>'
        assert rl.parse_old_listing(_old_page(comment)) == []
        assert rl.parse_old_listing("") == []
        assert rl.parse_old_listing(_JS_CHALLENGE_PAGE) == []

    def test_bad_timestamp_drops_the_date_not_the_listing(self):
        page = _old_page(
            _old_thing("t3_jjj000", "Odd time", timestamp="99999999999999999999"),
            _old_thing("t3_kkk111", "Normal"),
        )
        posts = rl.parse_old_listing(page)
        assert [p["title"] for p in posts] == ["Odd time", "Normal"]
        assert posts[0]["date"] is None and posts[0]["created_utc"] is None
        assert posts[1]["date"] == "2026-12-18"

    def test_title_class_order_and_missing_title(self):
        page = _old_page(
            _old_thing("t3_lll222", "Reordered", title_class="may-blank title outbound"),
            _old_thing("t3_mmm333", "", title_class="nope"),
        )
        assert [p["title"] for p in rl.parse_old_listing(page)] == ["Reordered"]


class _FakeSession:
    alive = True

    def __init__(self, status=200, body=""):
        self.status, self.body, self.urls = status, body, []

    def fetch(self, url, *, accept="text/html", deadline=None, cancel=None):
        self.urls.append(url)
        return self.status, self.body


class _ScriptedSession(_FakeSession):
    """Answers each fetch from a list of (url fragment, status, body), first match wins,
    consuming one-shot entries so a retry can see a different answer."""

    def __init__(self, script):
        super().__init__()
        self.script = list(script)

    def fetch(self, url, *, accept="text/html", deadline=None, cancel=None):
        self.urls.append(url)
        for i, (frag, status, body, once) in enumerate(self.script):
            if frag in url:
                if once:
                    self.script.pop(i)
                return status, body
        return 404, ""


class TestRallSessionFallback:
    """Keyless r/all gets a JS challenge; with config, those lanes retry through
    the consented Reddit login (old.reddit) and their errors clear."""

    def _run(self, session, config=None, subs=("all",)):
        with mock.patch.object(rl, "_fetch_one_with_status", return_value=([], _INTERSTITIAL)), \
             mock.patch("lib.reddit_session.session_for", return_value=session), \
             mock.patch("lib.reddit_session._record") as record, \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[]):
            result = rl.fetch_discovery_listings(list(subs), query="", config=config)
        return result, record

    def test_config_retries_rall_lanes_through_the_login(self):
        session = _FakeSession(body=_old_page(_old_thing("t3_aaa111", "Big story")))
        result, _ = self._run(session, config={"x": 1})
        assert [p["title"] for p in result["items"]] == ["Big story"]
        assert result["errors"] == []
        assert sorted(session.urls) == [
            "https://old.reddit.com/r/all/rising/",
            "https://old.reddit.com/r/all/top/?t=week",
        ]

    def test_without_config_the_login_is_never_used(self):
        session = _FakeSession(body=_old_page(_old_thing("t3_aaa111", "Big story")))
        result, _ = self._run(session, config=None)
        assert session.urls == []
        assert result["items"] == []
        assert result["errors"] and all("interstitial" in e for e in result["errors"])

    def test_pinned_scrapecreators_does_not_resolve_the_browser_session(self):
        config = {
            "LAST30DAYS_REDDIT_BACKEND": "scrapecreators",
            "SCRAPECREATORS_API_KEY": "dummy-scrapecreators-key",
            "REDDIT_BROWSER_CONSENT": "true",
            "REDDIT_FROM_BROWSER": "firefox",
        }
        with mock.patch.object(rl, "_fetch_one_with_status", return_value=([], _INTERSTITIAL)), \
             mock.patch("lib.reddit_session.session_for", return_value=None) as session_for, \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[]):
            result = rl.fetch_discovery_listings(["all", "technology"], query="", config=config)

        session_for.assert_not_called()
        assert result["items"] == []
        assert len(result["errors"]) == 4

    def test_blocked_named_subreddits_use_the_login_lane(self):
        session = _FakeSession(body=_old_page(_old_thing("t3_aaa111", "Big story")))
        result, _ = self._run(session, config={"x": 1}, subs=("LocalLLaMA",))
        assert [p["title"] for p in result["items"]] == ["Big story"]
        assert result["errors"] == []
        assert sorted(session.urls) == [
            "https://old.reddit.com/r/LocalLLaMA/rising/",
            "https://old.reddit.com/r/LocalLLaMA/top/?t=week",
        ]

    def test_lanes_that_worked_keylessly_are_not_retried(self):
        session = _FakeSession(body=_old_page(_old_thing("t3_aaa111", "Big story")))
        with mock.patch.object(rl, "_fetch_one_with_status", return_value=([{"url": "u1", "title": "t"}], None)), \
             mock.patch("lib.reddit_session.session_for", return_value=session), \
             mock.patch("lib.reddit_arctic.fetch_listings", return_value=[]):
            result = rl.fetch_discovery_listings(["tea"], query="", config={"x": 1})
        assert session.urls == []
        assert result["errors"] == []

    def test_old_listing_url_rejects_bad_input(self):
        import pytest
        with pytest.raises(ValueError):
            rl._old_listing_url("../evil", "top", "week")
        with pytest.raises(ValueError):
            rl._old_listing_url("tea", "sideways", "week")

    def test_logged_out_page_keeps_the_error_and_marks_the_session(self):
        page = _old_page(_old_thing("t3_aaa111", "Big story")).replace(" loggedin", "")
        result, record = self._run(_FakeSession(body=page), config={"x": 1})
        assert result["items"] == []
        assert result["errors"]
        assert record.call_args_list and record.call_args_list[0].args[1] == "session-expired"

    def test_one_forbidden_feed_stays_local_to_that_feed(self):
        good = _old_page(_old_thing("t3_aaa111", "Big story"))
        session = _ScriptedSession([
            ("/r/privatesub/", 403, '{"reason": "private"}', False),
            ("/r/tea/", 200, good, False),
        ])
        result, record = self._run(session, config={"x": 1}, subs=("privatesub", "tea"))
        assert [p["title"] for p in result["items"]] == ["Big story"]
        assert all(c.args[1] != "session-expired" for c in record.call_args_list)
        assert any("/r/tea/" in u for u in session.urls)
        assert any("privatesub" in e for e in result["errors"])

    def test_logged_out_403_marks_the_session(self):
        session = _FakeSession(status=403, body="<p>Try logging in or creating an account</p>")
        result, record = self._run(session, config={"x": 1})
        assert result["items"] == [] and result["errors"]
        assert any(c.args[1] == "session-expired" for c in record.call_args_list)

    def test_429_is_retried_once_then_marks_the_session_throttled(self):
        session = _FakeSession(status=429, body="slow down")
        result, record = self._run(session, config={"x": 1})
        assert result["items"] == [] and result["errors"]
        assert any(c.args[1] == "throttled" for c in record.call_args_list)
        assert len([u for u in session.urls if u.endswith("/rising/")]) == 2

    def test_429_then_success_keeps_the_session(self):
        good = _old_page(_old_thing("t3_aaa111", "Big story"))
        session = _ScriptedSession([("/r/all/", 429, "slow down", True), ("/r/all/", 200, good, False)])
        result, record = self._run(session, config={"x": 1})
        assert [p["title"] for p in result["items"]] == ["Big story"]
        assert all(c.args[1] != "throttled" for c in record.call_args_list)

    def test_no_session_or_stopped_run_sends_nothing(self):
        assert self._run(None, config={"x": 1})[0]["items"] == []
        import threading
        cancel = threading.Event()
        cancel.set()
        session = _FakeSession(body=_old_page(_old_thing("t3_aaa111", "Big story")))
        result, _ = self._run(session, config={"_enrich_cancel": cancel})
        assert session.urls == [] and result["items"] == []


OLD_FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "reddit_old_listing_sample.html"


class TestRealOldListingCapture:
    """A sanitised capture of a real logged-in old.reddit.com /r/all/top/?t=week
    page (usernames, titles, slugs, media and vote state replaced), run through
    the session lane's real page check and the real parser."""

    def _page(self):
        return OLD_FIXTURE.read_text(encoding="utf-8")

    def test_capture_passes_the_session_page_check(self):
        from lib import reddit_session
        assert reddit_session.page_state(200, self._page()) == reddit_session.OK
        logged_out = self._page().replace(" loggedin ", " ")
        assert reddit_session.page_state(200, logged_out) == reddit_session.EXPIRED

    def test_capture_parses_every_listed_post(self):
        posts = rl.parse_old_listing(self._page())
        assert [p["title"] for p in posts] == [f"Sample post {n}" for n in range(1, 6)]
        first = posts[0]
        assert first["subreddit"] == "MadeMeSmile"
        assert first["url"] == "https://www.reddit.com/r/MadeMeSmile/comments/1yo7osh/sample_post/"
        assert first["score"] == 207342 and first["num_comments"] == 2658
        assert first["date"] == "2026-12-18"
        assert all(p["score"] > 0 and p["date"] for p in posts)

    def test_capture_through_the_session_fallback(self):
        session = _FakeSession(body=self._page())
        result, record = TestRallSessionFallback()._run(session, config={"x": 1})
        assert len(result["items"]) == 5
        assert result["errors"] == []
        assert [c.args[1] for c in record.call_args_list] == ["ok", "ok"]
