import unittest
from unittest import mock

from lib.linkedin import (
    _best_author_match,
    _extract_posts,
    _int_field,
    _parse_date,
    enrich_articles,
    parse_linkedin_response,
    parse_person_profile,
    parse_profile_articles,
    read_profile,
    search_linkedin,
)


class TestParseLinkedinResponse(unittest.TestCase):
    def _make_post(self, **overrides):
        # Mirrors the live ScrapeCreators /v1/linkedin/search/posts post object:
        # body in `description`, timestamp in `datePublished`, author as a nested
        # dict, engagement in `likeCount`/`commentCount`, comments as a list.
        base = {
            "url": "https://www.linkedin.com/posts/example_123",
            "datePublished": "2026-06-01T12:30:00.000Z",
            "description": "Excited to share our latest product update.",
            "author": {
                "name": "Jane Doe",
                "url": "https://www.linkedin.com/in/janedoe",
                "followers": 1234,
            },
            "comments": [{"author": "Bob", "text": "nice", "linkedinUrl": "x"}],
            "likeCount": 42,
            "commentCount": 5,
        }
        base.update(overrides)
        return base

    def test_real_shape_post_parses_all_fields(self):
        items = parse_linkedin_response({"posts": [self._make_post()]})
        self.assertEqual(1, len(items))
        item = items[0]
        self.assertEqual("https://www.linkedin.com/posts/example_123", item["url"])
        self.assertEqual("Excited to share our latest product update.", item["text"])
        self.assertEqual("Jane Doe", item["author"])
        self.assertEqual("https://www.linkedin.com/in/janedoe", item["author_url"])
        self.assertEqual("2026-06-01", item["date"])
        self.assertEqual(42, item["engagement"]["likes"])
        self.assertEqual(5, item["engagement"]["comments"])
        self.assertFalse(item["is_article"])

    def test_description_and_datepublished_only_parses_nonempty(self):
        # Regression guard for the exact bug that shipped: the live API uses
        # `description` + `datePublished`, and a parser keyed on `text`/`date`
        # dropped every post (10 raw -> 0 items). This must stay non-empty.
        raw = {
            "description": "body via description field",
            "datePublished": "2026-06-10T09:00:00Z",
            "url": "https://www.linkedin.com/posts/abc",
        }
        items = parse_linkedin_response({"posts": [raw]})
        self.assertEqual(1, len(items))
        self.assertEqual("body via description field", items[0]["text"])
        self.assertEqual("2026-06-10", items[0]["date"])

    def test_empty_posts_returns_empty_list(self):
        self.assertEqual([], parse_linkedin_response({"posts": []}))
        self.assertEqual([], parse_linkedin_response({}))

    def test_post_without_text_is_skipped(self):
        raw = self._make_post()
        del raw["description"]
        items = parse_linkedin_response({"posts": [raw]})
        self.assertEqual([], items)

    def test_non_dict_post_is_skipped(self):
        items = parse_linkedin_response({"posts": ["not-a-dict", None]})
        self.assertEqual([], items)

    def test_author_as_dict(self):
        raw = self._make_post(author={"name": "Jane Doe", "full_name": "Jane M Doe"})
        items = parse_linkedin_response({"posts": [raw]})
        self.assertEqual("Jane Doe", items[0]["author"])

    def test_author_dict_falls_back_to_full_name(self):
        raw = self._make_post(author={"full_name": "Jane M Doe"})
        items = parse_linkedin_response({"posts": [raw]})
        self.assertEqual("Jane M Doe", items[0]["author"])

    def test_author_missing_defaults_to_empty_string(self):
        raw = self._make_post()
        del raw["author"]
        items = parse_linkedin_response({"posts": [raw]})
        self.assertEqual("", items[0]["author"])

    def test_id_falls_back_to_generated_index(self):
        # The live post object carries no top-level id/urn; the parser
        # synthesizes a stable per-index id.
        raw = self._make_post()
        items = parse_linkedin_response({"posts": [raw]})
        self.assertEqual("LI1", items[0]["id"])

    def test_explicit_urn_used_as_id(self):
        raw = self._make_post(urn="urn:li:activity:999")
        items = parse_linkedin_response({"posts": [raw]})
        self.assertEqual("urn:li:activity:999", items[0]["id"])

    def test_alternate_field_names(self):
        raw = {
            "postId": "p1",
            "content": "alternate field names",
            "postUrl": "https://example.com/p1",
            "authorName": "Alt Author",
            "postedAt": "2026-05-15T10:00:00Z",
            "likesCount": 10,
            "commentsCount": 3,
            "shares": 1,
        }
        items = parse_linkedin_response({"posts": [raw]})
        item = items[0]
        self.assertEqual("p1", item["id"])
        self.assertEqual("alternate field names", item["text"])
        self.assertEqual("https://example.com/p1", item["url"])
        self.assertEqual("Alt Author", item["author"])
        self.assertEqual("2026-05-15", item["date"])
        self.assertEqual(10, item["engagement"]["likes"])
        self.assertEqual(3, item["engagement"]["comments"])
        self.assertEqual(1, item["engagement"]["reposts"])


class TestExtractPosts(unittest.TestCase):
    def test_extracts_from_posts_key(self):
        self.assertEqual([{"a": 1}], _extract_posts({"posts": [{"a": 1}]}))

    def test_extracts_from_items_key(self):
        self.assertEqual([{"a": 1}], _extract_posts({"items": [{"a": 1}]}))

    def test_extracts_from_data_key(self):
        self.assertEqual([{"a": 1}], _extract_posts({"data": [{"a": 1}]}))

    def test_extracts_from_results_key(self):
        self.assertEqual([{"a": 1}], _extract_posts({"results": [{"a": 1}]}))

    def test_non_dict_response_returns_empty(self):
        self.assertEqual([], _extract_posts(["not", "a", "dict"]))
        self.assertEqual([], _extract_posts(None))

    def test_no_matching_key_returns_empty(self):
        self.assertEqual([], _extract_posts({"unexpected": [1, 2, 3]}))


class TestParseDate(unittest.TestCase):
    def test_extracts_date_from_iso_string(self):
        self.assertEqual("2026-06-01", _parse_date("2026-06-01T12:30:00Z"))

    def test_plain_date_string(self):
        self.assertEqual("2026-06-01", _parse_date("2026-06-01"))

    def test_none_returns_none(self):
        self.assertIsNone(_parse_date(None))

    def test_empty_string_returns_none(self):
        self.assertIsNone(_parse_date(""))

    def test_no_date_pattern_returns_none(self):
        self.assertIsNone(_parse_date("not a date"))


class TestIntField(unittest.TestCase):
    def test_returns_first_present_key(self):
        self.assertEqual(5, _int_field({"likes": 5, "likesCount": 10}, "likes", "likesCount"))

    def test_falls_back_to_second_key(self):
        self.assertEqual(10, _int_field({"likesCount": 10}, "likes", "likesCount"))

    def test_missing_all_keys_returns_zero(self):
        self.assertEqual(0, _int_field({}, "likes", "likesCount"))

    def test_non_numeric_value_returns_zero(self):
        self.assertEqual(0, _int_field({"likes": "not-a-number"}, "likes"))

    def test_string_numeric_value_is_coerced(self):
        self.assertEqual(7, _int_field({"likes": "7"}, "likes"))


class TestSearchLinkedin(unittest.TestCase):
    def test_no_token_returns_empty_without_network_call(self):
        with mock.patch("lib.linkedin.http.request") as mock_request:
            result = search_linkedin("AI agents", "2026-05-27", "2026-06-26", token="")
            self.assertEqual({"posts": []}, result)
            mock_request.assert_not_called()

    def test_successful_search_returns_capped_posts(self):
        raw_posts = [{"text": f"post {i}"} for i in range(20)]
        with mock.patch(
            "lib.linkedin.http.request", return_value={"posts": raw_posts}
        ):
            result = search_linkedin(
                "AI agents", "2026-05-27", "2026-06-26", depth="quick", token="fake-token"
            )
            # "quick" depth caps at 10 results per DEPTH_CONFIG
            self.assertEqual(10, len(result["posts"]))

    def test_search_skips_invalid_rows_before_deduplication(self):
        post = {
            "url": "https://www.linkedin.com/posts/example_123",
            "description": "Figma design update",
        }
        page = {"posts": [None, post, "invalid", post]}
        with mock.patch("lib.linkedin.http.get", return_value=page):
            result = search_linkedin("Figma", "2026-12-01", "2026-12-15", token="dummy-token")

        self.assertEqual(result["posts"], [post])
        texts = [item["text"] for item in parse_linkedin_response(result)]
        self.assertEqual(texts, ["Figma design update"])

    def test_invalid_page_leaves_quota_for_next_cursor(self):
        posts = [{"text": f"post {i}"} for i in range(10)]
        pages = [{"posts": [None, []], "cursor": "next"}, {"posts": posts}]
        with (
            mock.patch("lib.linkedin._buckets_for_window", return_value=["last-month"]),
            mock.patch("lib.linkedin.http.get", side_effect=pages) as get,
        ):
            result = search_linkedin(
                "Figma", "2026-12-01", "2026-12-15", depth="quick", token="dummy-token"
            )

        self.assertEqual(get.call_args_list[1].kwargs["params"]["cursor"], "next")
        self.assertEqual(result, {"posts": posts})

    def test_http_error_returns_empty_with_error_message(self):
        from lib import http as http_module

        with mock.patch(
            "lib.linkedin.http.request",
            side_effect=http_module.HTTPError("rate limited", status_code=429),
        ):
            result = search_linkedin(
                "AI agents", "2026-05-27", "2026-06-26", token="fake-token"
            )
            self.assertEqual([], result["posts"])
            self.assertIn("error", result)


class TestDateRangeFiltering(unittest.TestCase):
    def test_filters_out_posts_outside_range(self):
        posts = [
            {"text": "in range", "date": "2026-06-15"},
            {"text": "too old", "date": "2026-01-01"},
        ]
        items = parse_linkedin_response(
            {"posts": posts}, from_date="2026-05-27", to_date="2026-06-26"
        )
        self.assertEqual(1, len(items))
        self.assertEqual("in range", items[0]["text"])

    def test_keeps_all_when_none_in_range(self):
        # Graceful fallback: SC doesn't always return a parseable date, so if
        # the filter would drop everything, keep the unfiltered set instead
        # of returning zero results.
        posts = [
            {"text": "old post", "date": "2026-01-01"},
            {"text": "older post", "date": "2025-12-01"},
        ]
        items = parse_linkedin_response(
            {"posts": posts}, from_date="2026-05-27", to_date="2026-06-26"
        )
        self.assertEqual(2, len(items))

    def test_no_filtering_when_dates_not_provided(self):
        posts = [{"text": "any date", "date": "2020-01-01"}]
        items = parse_linkedin_response({"posts": posts})
        self.assertEqual(1, len(items))

    def test_posts_without_date_excluded_from_in_range_but_not_counted_as_failure(self):
        posts = [
            {"text": "has date in range", "date": "2026-06-15"},
            {"text": "no date at all"},
        ]
        items = parse_linkedin_response(
            {"posts": posts}, from_date="2026-05-27", to_date="2026-06-26"
        )
        # Only the dated, in-range post survives; the undated one isn't
        # counted toward "in range" and gets dropped since in_range is non-empty.
        self.assertEqual(1, len(items))
        self.assertEqual("has date in range", items[0]["text"])


class TestArticleDetection(unittest.TestCase):
    def test_pulse_url_tagged_as_article_and_boosted(self):
        raw = {
            "description": "long-form piece",
            "datePublished": "2026-06-10",
            "url": "https://www.linkedin.com/pulse/wtf-is-a-loop-matt-van-horn-abc",
        }
        item = parse_linkedin_response({"posts": [raw]})[0]
        self.assertTrue(item["is_article"])
        self.assertEqual(0.9, item["relevance"])

    def test_posts_url_not_article_default_relevance(self):
        raw = {
            "description": "ordinary status update",
            "datePublished": "2026-06-10",
            "url": "https://www.linkedin.com/posts/example_123",
        }
        item = parse_linkedin_response({"posts": [raw]})[0]
        self.assertFalse(item["is_article"])
        self.assertEqual(0.5, item["relevance"])


class TestProfileArticles(unittest.TestCase):
    def _profile(self, **overrides):
        base = {
            "name": "Matt Van Horn",
            "articles": [
                {
                    "headline": "WTF Is a Loop? Part 2",
                    "url": "https://www.linkedin.com/pulse/wtf-loop-part-2-abc",
                    "datePublished": "2026-06-20T21:06:18.000+00:00",
                    "articleBody": "",
                },
                {
                    "headline": "Every Agentic Engineering Hack I Know",
                    "url": "https://www.linkedin.com/pulse/every-hack-def",
                    "datePublished": "2026-06-04T02:31:36.000+00:00",
                    "articleBody": "",
                },
            ],
        }
        base.update(overrides)
        return base

    def test_articles_parse_as_high_signal(self):
        items = parse_profile_articles(self._profile())
        self.assertEqual(2, len(items))
        for it in items:
            self.assertTrue(it["is_article"])
            self.assertEqual(0.9, it["relevance"])
            self.assertEqual("Matt Van Horn", it["author"])
        self.assertEqual("WTF Is a Loop? Part 2", items[0]["text"])

    def test_articles_respect_date_range(self):
        items = parse_profile_articles(
            self._profile(), from_date="2026-06-15", to_date="2026-06-26"
        )
        self.assertEqual(1, len(items))
        self.assertEqual("WTF Is a Loop? Part 2", items[0]["text"])

    def test_empty_or_missing_articles(self):
        self.assertEqual([], parse_profile_articles({"name": "X"}))
        self.assertEqual([], parse_profile_articles({"name": "X", "articles": []}))

    def test_article_without_headline_skipped(self):
        prof = {"name": "X", "articles": [{"url": "u", "datePublished": "2026-06-10"}]}
        self.assertEqual([], parse_profile_articles(prof))


class TestBestAuthorMatch(unittest.TestCase):
    _MVH = "https://www.linkedin.com/in/mattvanhorn"
    _DT = "https://www.linkedin.com/in/daisuketanaka"
    _ERIC = "https://www.linkedin.com/in/ericosiu"

    def test_exact_person_topic_matches(self):
        items = [{"author": "Matt Van Horn", "author_url": self._MVH}]
        self.assertEqual(self._MVH, _best_author_match(items, "Matt Van Horn"))

    def test_name_contained_in_longer_topic(self):
        items = [{"author": "Matt Van Horn", "author_url": self._MVH}]
        self.assertEqual(
            self._MVH, _best_author_match(items, "what is Matt Van Horn building")
        )

    def test_single_word_topic_never_enriches(self):
        # "AI" is one token — a keyword topic, not a person.
        items = [{"author": "Daisuke Tanaka", "author_url": self._DT}]
        self.assertEqual("", _best_author_match(items, "AI"))

    def test_no_substring_false_positive_across_token_boundaries(self):
        # Regression for the Greptile finding: a topic token must not match
        # inside an unrelated author's name. "ai" must not hit "daisuke".
        items = [{"author": "Daisuke Tanaka", "author_url": self._DT}]
        self.assertEqual("", _best_author_match(items, "AI agents"))

    def test_picks_matching_author_not_first(self):
        items = [
            {"author": "Eric Siu", "author_url": self._ERIC},
            {"author": "Matt Van Horn", "author_url": self._MVH},
        ]
        self.assertEqual(self._MVH, _best_author_match(items, "Matt Van Horn loops"))


class TestEnrichArticles(unittest.TestCase):
    def _person_items(self):
        # Parsed post items as enrich_articles receives them: a person-topic
        # search returns posts authored by the subject.
        return [
            {"author": "Eric Siu", "author_url": "https://www.linkedin.com/in/ericosiu"},
            {"author": "Matt Van Horn", "author_url": "https://www.linkedin.com/in/mattvanhorn"},
        ]

    def test_person_topic_enriches_via_one_profile_call(self):
        profile = {
            "name": "Matt Van Horn",
            "articles": [
                {"headline": "WTF Is a Loop?", "url": "https://www.linkedin.com/pulse/a", "datePublished": "2026-06-20"},
            ],
        }
        with mock.patch(
            "lib.linkedin.http.request", return_value=profile
        ) as mock_request:
            arts = enrich_articles(
                self._person_items(), "Matt Van Horn", token="fake",
                from_date="2026-05-27", to_date="2026-06-26",
            )
            self.assertEqual(1, len(arts))
            self.assertTrue(arts[0]["is_article"])
            self.assertEqual(0.9, arts[0]["relevance"])
            # Bounded: exactly one profile call.
            self.assertEqual(1, mock_request.call_count)
            # And it fetched the matching author's profile, not the first author.
            called_profile = mock_request.call_args.kwargs["params"]["url"]
            self.assertIn("mattvanhorn", called_profile)

    def test_keyword_topic_makes_no_profile_call(self):
        with mock.patch("lib.linkedin.http.request") as mock_request:
            arts = enrich_articles(
                self._person_items(), "AI agents", token="fake",
                from_date="2026-05-27", to_date="2026-06-26",
            )
            self.assertEqual([], arts)
            mock_request.assert_not_called()

    def test_no_token_no_call(self):
        with mock.patch("lib.linkedin.http.request") as mock_request:
            arts = enrich_articles(self._person_items(), "Matt Van Horn", token="")
            self.assertEqual([], arts)
            mock_request.assert_not_called()

    def test_profile_error_returns_empty(self):
        from lib import http as http_module

        with mock.patch(
            "lib.linkedin.http.request",
            side_effect=http_module.HTTPError("boom", status_code=500),
        ):
            arts = enrich_articles(self._person_items(), "Matt Van Horn", token="fake")
            self.assertEqual([], arts)

    def test_pinned_person_profile_is_read_instead_of_a_matching_author(self):
        # A person run already pinned the subject's profile: a same-name post
        # author elsewhere must never be re-resolved as the subject.
        pinned = "https://www.linkedin.com/in/matt-pinned"
        with mock.patch(
            "lib.linkedin.http.request", return_value={"name": "Matt Van Horn", "articles": []}
        ) as mock_request:
            enrich_articles(
                self._person_items(), "Matt Van Horn", token="fake", person_url=pinned,
            )
            self.assertEqual(pinned, mock_request.call_args.kwargs["params"]["url"])

    def test_unconfirmed_person_run_reads_no_author_profile(self):
        with mock.patch("lib.linkedin.http.request") as mock_request:
            arts = enrich_articles(
                self._person_items(), "Matt Van Horn", token="fake", person_url="",
            )
            self.assertEqual([], arts)
            mock_request.assert_not_called()

    def test_no_author_url_no_call(self):
        items = [{"author": "Matt Van Horn", "author_url": ""}]
        with mock.patch("lib.linkedin.http.request") as mock_request:
            arts = enrich_articles(items, "Matt Van Horn", token="fake")
            self.assertEqual([], arts)
            mock_request.assert_not_called()


class TestPersonProfile(unittest.TestCase):
    """The ScrapeCreators profile read for a person run: posts and links only."""

    PROFILE = {
        "success": True,
        "name": "Dana Okafor",
        "location": "Columbus, Ohio",
        "websites": [{"url": "https://danaokafor.example"}, "https://github.com/dokafor"],
        "experience": [{"name": "Northwind Freight", "member": {"title": "*****"}}],
        "recentPosts": [
            {"title": "Dock wait times are down", "link": "https://www.linkedin.com/posts/a",
             "datePublished": "2026-11-02T08:00:00Z", "activityType": "Shared by Dana Okafor"},
            {"title": "A colleague's launch", "link": "https://www.linkedin.com/posts/b",
             "activityType": "Reposted by Dana Okafor"},
            {"title": "Someone else's post", "link": "https://www.linkedin.com/posts/c",
             "activityType": "Liked by Dana Okafor"},
        ],
    }

    def test_masked_titles_never_become_roles(self):
        parsed = parse_person_profile(self.PROFILE)
        self.assertEqual([], parsed["current_roles"])
        self.assertEqual([], parsed["history"])
        self.assertNotIn("*****", repr(parsed))

    def test_keeps_own_posts_and_reshares_not_likes(self):
        posts = parse_person_profile(self.PROFILE)["posts"]
        self.assertEqual(["https://www.linkedin.com/posts/a", "https://www.linkedin.com/posts/b"],
                         [p["url"] for p in posts])
        self.assertEqual("2026-11-02", posts[0]["date"])
        self.assertEqual([False, True], [p["is_reshare"] for p in posts])

    def test_links_come_from_listed_websites(self):
        self.assertEqual(
            ["https://danaokafor.example", "https://github.com/dokafor"],
            parse_person_profile(self.PROFILE)["websites"],
        )

    def test_read_failure_is_a_status(self):
        from lib import http as http_module

        with mock.patch(
            "lib.linkedin.http.request",
            side_effect=http_module.HTTPError("boom", status_code=500),
        ):
            result = read_profile("https://www.linkedin.com/in/dana-okafor", "fake")
        self.assertEqual("failed", result["status"])
        self.assertIsNone(result["data"])


class TestLinkedinPlanner(unittest.TestCase):
    def test_planner_capability(self):
        from lib import planner

        self.assertEqual(
            {"discussion", "social"},
            planner.SOURCE_CAPABILITIES.get("linkedin"),
        )


# --- treg backend -----------------------------------------------------------
#
# HTTP is mocked at urllib.request.urlopen, as in tests/test_treg.py. The
# fixtures under tests/fixtures/treg are fictional people and URLs.

import datetime as _dt  # noqa: E402
import json as _json  # noqa: E402
import urllib.error as _urlerror  # noqa: E402
import urllib.request as _urlrequest  # noqa: E402
from io import BytesIO as _BytesIO  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

import pytest  # noqa: E402

from lib import linkedin as _linkedin  # noqa: E402
from lib import normalize as _normalize  # noqa: E402
from lib import signals as _signals  # noqa: E402

_FIXTURES = _Path(__file__).resolve().parent / "fixtures" / "treg"
_FROM, _TO = "2026-11-09", "2026-12-09"
_TREG_CONFIG = {"TREG_API_KEY": "treg-test-token", "INCLUDE_SOURCES": "linkedin"}

_PERSON_POSTS = {
    "output": {},
    "raw": {
        "elements": [
            {
                "id": "7600000000000000021",
                "linkedinUrl": "https://www.linkedin.com/posts/noor-castellanos-example_activity-21",
                "content": "What our platform team learned from a year of weekly releases.",
                "postedAt": {"timestamp": 1764600000000, "date": "2025-12-01T14:40:00.000Z"},
                "author": {"publicIdentifier": "noor-castellanos-example", "name": "Noor Castellanos"},
                "engagement": {"likes": 88, "comments": 9, "shares": 4},
            },
            {
                "id": "7600000000000000022",
                "linkedinUrl": "https://www.linkedin.com/pulse/weekly-releases-noor-castellanos-example",
                "content": "Weekly releases, a field guide.",
                "postedAt": {"timestamp": 1796292000000, "date": "2026-12-03T10:00:00.000Z"},
                "author": {"publicIdentifier": "noor-castellanos-example", "name": "Noor Castellanos"},
                "engagement": {"likes": 120, "comments": 14, "shares": 6},
            },
            {
                "id": "7600000000000000023",
                "linkedinUrl": "https://www.linkedin.com/posts/someone-else-example_activity-23",
                "content": "A reshared post.",
                "postedAt": {"timestamp": 1796292000000, "date": "2026-12-03T10:00:00.000Z"},
                "author": {"publicIdentifier": "someone-else-example", "name": "Someone Else"},
                "repostedBy": {"name": "Noor Castellanos"},
            },
        ],
        "status": 200,
    },
    "_treg": {"provider": "harvestapi", "charged_micro": 2000},
}


def _fixture(name):
    return _json.loads((_FIXTURES / name).read_text())


def _http_402():
    return _urlerror.HTTPError("https://treg.to", 402, "fixture", hdrs={}, fp=_BytesIO(b"{}"))


class _Resp:
    def __init__(self, payload):
        self.status = 200
        self._body = _json.dumps(payload).encode("utf-8")
        self.headers = {}

    def read(self, size=-1):
        return self._body

    def geturl(self):
        return ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Transport:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append({
            "url": req.full_url,
            "body": _json.loads(req.data.decode("utf-8")) if req.data else None,
        })
        step = self.steps.pop(0) if self.steps else {"output": {"data": {"posts": []}}}
        if isinstance(step, BaseException):
            raise step
        return _Resp(step)


@pytest.fixture
def treg_transport(monkeypatch):
    def install(*steps):
        fake = _Transport(*steps)
        monkeypatch.setattr(_urlrequest, "urlopen", fake)
        return fake

    return install


def _treg_items(topic="Figma", config=None):
    config = dict(config or _TREG_CONFIG)
    result = _linkedin.search_linkedin_treg(topic, _FROM, _TO, config)
    return result, _linkedin.parse_linkedin_response(result, from_date=_FROM, to_date=_TO)


def test_treg_rows_become_items_with_author_url_date_and_engagement(treg_transport):
    fake = treg_transport(_fixture("linkedin_search_figma.json"))

    result, items = _treg_items()

    assert fake.requests[0]["url"] == "https://treg.to/call/treg.linkedin.search.posts"
    assert fake.requests[0]["body"]["q"] == "Figma"
    assert "error" not in result
    by_author = {item["author"]: item for item in items}
    top = by_author["Priya Halvorsen"]
    assert top["author"] == "Priya Halvorsen"
    assert top["author_url"] == "https://www.linkedin.com/in/priya-halvorsen-example"
    assert top["url"].startswith("https://www.linkedin.com/posts/priya-halvorsen-example_")
    assert top["date"] == "2026-12-02"
    assert top["engagement"]["likes"] == 1667
    assert top["engagement"]["comments"] == 100
    assert top["is_article"] is False
    article = by_author["Tomas Ekwueme"]
    assert article["is_article"] is True
    assert article["relevance"] > top["relevance"]


def test_treg_out_of_window_post_is_dropped_by_date_filter(treg_transport):
    treg_transport(_fixture("linkedin_search_figma.json"))

    result, _ = _treg_items()
    raw = _linkedin.parse_linkedin_response(result)  # no window: the parser keeps all
    assert "Rafael Osei" in {item["author"] for item in raw}

    normalized = _normalize.normalize_source_items("linkedin", raw, _FROM, _TO)
    kept = _normalize.filter_by_date_range(normalized, _FROM, _TO)
    urls = {item.url for item in kept}
    assert not any("rafael-osei-example" in url for url in urls)
    assert any("priya-halvorsen-example" in url for url in urls)


def test_treg_off_topic_row_scores_below_related_row(treg_transport):
    treg_transport(_fixture("linkedin_search_figma.json"))

    _, items = _treg_items()
    normalized = _normalize.normalize_source_items("linkedin", items, _FROM, _TO)
    scored = _signals.annotate_stream(normalized, "Figma", "balanced_recent", reference_date=_TO)
    relevance = {item.url: item.local_relevance for item in scored}
    related = next(v for k, v in relevance.items() if "priya-halvorsen-example" in k)
    off_topic = next(v for k, v in relevance.items() if "lena-marchetti-example" in k)
    assert off_topic < related


@pytest.mark.parametrize(
    "from_date, expected",
    [
        ("2026-12-09", "last-day"),
        ("2026-12-03", "last-week"),
        ("2026-11-09", "last-month"),
        ("2026-08-01", "last-year"),
    ],
)
def test_treg_date_posted_covers_the_window(from_date, expected):
    today = _dt.date(2026, 12, 9)
    assert _linkedin.treg_date_posted(from_date, "2026-12-09", today=today) == expected


def test_treg_search_sends_the_window_bucket(treg_transport, monkeypatch):
    fake = treg_transport(_fixture("linkedin_search_figma.json"))
    monkeypatch.setattr(_linkedin, "treg_date_posted", lambda f, t: "last-week")

    _treg_items()

    assert fake.requests[0]["body"] == {"q": "Figma", "date_posted": "last-week"}


def test_treg_402_ends_lane_as_payment_required(treg_transport):
    from lib import pipeline, schema

    treg_transport(_http_402())

    result, items = _treg_items()

    assert items == []
    assert result["posts"] == []
    outcome = pipeline._result_outcome_artifact("linkedin", result)["_source_outcome"]
    assert outcome["state"] == schema.PAYMENT_REQUIRED


def test_treg_author_matching_topic_reads_their_posts_once(treg_transport):
    config = dict(_TREG_CONFIG)
    fake = treg_transport(_fixture("linkedin_search_person.json"), _PERSON_POSTS)

    result = _linkedin.search_linkedin_treg("Noor Castellanos", _FROM, _TO, config)
    items = _linkedin.parse_linkedin_response(result, from_date=_FROM, to_date=_TO)
    extra = _linkedin.enrich_author_posts_treg(items, "Noor Castellanos", config, _FROM, _TO)

    posts_calls = [r for r in fake.requests if r["url"].endswith("/treg.linkedin.user.posts")]
    assert len(posts_calls) == 1
    assert posts_calls[0]["body"] == {"linkedin_handle": "noor-castellanos-example"}
    # The old post and the reshare are dropped; the in-window /pulse/ post is an article.
    assert [item["url"] for item in extra] == [
        "https://www.linkedin.com/pulse/weekly-releases-noor-castellanos-example"
    ]
    assert extra[0]["is_article"] is True
    assert extra[0]["author"] == "Noor Castellanos"
    assert extra[0]["engagement"] == {"likes": 120, "comments": 14, "reposts": 6}


def test_treg_no_author_match_makes_no_posts_call(treg_transport):
    config = dict(_TREG_CONFIG)
    fake = treg_transport(_fixture("linkedin_search_figma.json"))

    result = _linkedin.search_linkedin_treg("Figma", _FROM, _TO, config)
    items = _linkedin.parse_linkedin_response(result, from_date=_FROM, to_date=_TO)
    extra = _linkedin.enrich_author_posts_treg(items, "Figma", config, _FROM, _TO)

    assert extra == []
    assert len(fake.requests) == 1


def _retrieve_linkedin(config, topic="Figma"):
    from lib import pipeline, schema

    subquery = schema.SubQuery(
        label="primary", search_query=topic, ranking_query=topic, sources=["linkedin"],
    )
    return pipeline._retrieve_stream(
        topic=topic,
        subquery=subquery,
        source="linkedin",
        config=config,
        depth="default",
        date_range=(_FROM, _TO),
        runtime=schema.ProviderRuntime(
            reasoning_provider="mock", planner_model="mock", rerank_model="mock",
        ),
        mock=False,
        raw_topic=topic,
    )


def test_pipeline_runs_linkedin_on_treg_without_scrapecreators(treg_transport):
    fake = treg_transport(_fixture("linkedin_search_figma.json"))

    items, artifact = _retrieve_linkedin(dict(_TREG_CONFIG))

    assert [r["url"] for r in fake.requests] == ["https://treg.to/call/treg.linkedin.search.posts"]
    assert {item["author"] for item in items} >= {"Priya Halvorsen", "Tomas Ekwueme"}
    assert artifact == {}


def test_pipeline_treg_402_is_payment_required_not_an_exception(treg_transport):
    from lib import schema

    treg_transport(_http_402())

    items, artifact = _retrieve_linkedin(dict(_TREG_CONFIG))

    assert items == []
    assert artifact["_source_outcome"]["state"] == schema.PAYMENT_REQUIRED


def test_pipeline_prefers_scrapecreators_when_its_key_is_set(treg_transport):
    fake = treg_transport()
    config = dict(_TREG_CONFIG, SCRAPECREATORS_API_KEY="dummy-sc-key")

    with mock.patch("lib.linkedin.search_linkedin", return_value={"posts": []}) as sc_search, \
            mock.patch("lib.linkedin.enrich_articles", return_value=[]):
        items, _ = _retrieve_linkedin(config)

    assert sc_search.call_count == 1
    assert items == []
    assert fake.requests == []


def test_available_sources_gate_accepts_treg_key():
    from lib import pipeline

    assert "linkedin" in pipeline.available_sources(dict(_TREG_CONFIG))
    assert "linkedin" not in pipeline.available_sources({"TREG_API_KEY": "treg-test-token"})
    assert "linkedin" not in pipeline.available_sources({"INCLUDE_SOURCES": "linkedin"})


def test_doctor_reports_treg_backend_ready():
    from lib import doctor

    record = doctor._linkedin_record(dict(_TREG_CONFIG))
    assert record["status"] == "ok"
    assert record["active_backend"] == "treg"
    assert doctor._linkedin_record({"TREG_API_KEY": "treg-test-token"})["status"] == "opt-in"
    both = doctor._linkedin_record(
        {"SCRAPECREATORS_API_KEY": "dummy-sc-key", "TREG_API_KEY": "treg-test-token",
         "INCLUDE_SOURCES": "linkedin"}
    )
    assert both["status"] == "ok"
    assert both["active_backend"] is None


_TREG_ACCEPTED = {"TREG_API_KEY": "treg-test-token", "TREG_DISCLOSURE": "accepted"}


def test_accepted_treg_with_scrapecreators_searches_on_scrapecreators(treg_transport):
    from lib import pipeline

    fake = treg_transport()
    config = dict(_TREG_ACCEPTED, SCRAPECREATORS_API_KEY="dummy-sc-key")
    assert "linkedin" in pipeline.available_sources(dict(config))

    with mock.patch("lib.linkedin.search_linkedin", return_value={"posts": []}) as sc_search, \
            mock.patch("lib.linkedin.enrich_articles", return_value=[]):
        _retrieve_linkedin(config)

    assert sc_search.call_count == 1
    assert fake.requests == []


@pytest.mark.parametrize("opt_in", [{}, {"INCLUDE_SOURCES": "linkedin"}])
def test_proxy_sentinel_routes_default_on_linkedin_to_treg(treg_transport, opt_in):
    from lib import proxy

    fake = treg_transport(_fixture("linkedin_search_figma.json"))
    config = dict(_TREG_ACCEPTED, SCRAPECREATORS_API_KEY=proxy.SENTINEL, **opt_in)
    with mock.patch("lib.linkedin.search_linkedin", return_value={"posts": []}) as sc_search, \
            mock.patch("lib.linkedin.enrich_articles", return_value=[]):
        _retrieve_linkedin(config)
    if opt_in:
        # Opted in: the hosted ScrapeCreators lane serves, as before.
        assert sc_search.call_count == 1
        assert fake.requests == []
    else:
        # On only through the treg disclosure: treg serves, not the proxy.
        assert sc_search.call_count == 0
        assert [r["url"] for r in fake.requests] == ["https://treg.to/call/treg.linkedin.search.posts"]


def test_run_picks_the_linkedin_backend_with_its_search_list():
    from lib import linkedin, proxy

    config = dict(_TREG_ACCEPTED, SCRAPECREATORS_API_KEY=proxy.SENTINEL)
    assert linkedin.search_backend(config) == linkedin.TREG
    assert linkedin.search_backend(config, ["linkedin"]) == linkedin.SCRAPECREATORS
    assert linkedin.search_backend(dict(config, TREG_DISCLOSURE="declined")) == linkedin.SCRAPECREATORS
    picked = dict(config)
    assert linkedin.run_search_backend(picked, ["reddit", "linkedin"]) == linkedin.SCRAPECREATORS
    # A stream copy keeps the run's choice.
    assert linkedin.run_search_backend(dict(picked)) == linkedin.SCRAPECREATORS


def test_treg_402_leaves_an_out_of_balance_marker_until_a_call_succeeds(treg_transport):
    from lib import treg

    treg_transport(_http_402())
    _retrieve_linkedin(dict(_TREG_ACCEPTED))
    assert treg.out_of_balance()

    treg_transport(_fixture("linkedin_search_figma.json"))
    _retrieve_linkedin(dict(_TREG_ACCEPTED))
    assert treg.out_of_balance() is None


def test_doctor_reports_accepted_treg_linkedin_ready_by_default():
    from lib import doctor

    record = doctor._linkedin_record(dict(_TREG_ACCEPTED))
    assert record["status"] == "ok"
    assert record["active_backend"] == "treg"
    assert "disclosure accepted" in record["note"]
    both = doctor._linkedin_record(dict(_TREG_ACCEPTED, SCRAPECREATORS_API_KEY="dummy-sc-key"))
    assert both["status"] == "ok"
    assert both["active_backend"] == "scrapecreators"


if __name__ == "__main__":
    unittest.main()


def test_oversized_narrow_page_leaves_room_for_covering_bucket():
    recent = [{"text": f"recent post {i}"} for i in range(10)]
    older = {"text": "older post only found by the covering bucket"}
    with mock.patch(
        "lib.linkedin._buckets_for_window", return_value=["last-month", "last-year"]
    ), mock.patch(
        "lib.linkedin.http.get", side_effect=[{"posts": recent}, {"posts": [older]}]
    ) as get:
        result = search_linkedin(
            "AI agents", "2026-05-27", "2026-06-26", depth="quick", token="dummy-token",
        )

    assert [call.kwargs["params"]["date_posted"] for call in get.call_args_list] == [
        "last-month", "last-year",
    ]
    assert result["posts"] == [*recent[:5], older]


def test_treg_pinned_person_profile_is_read_not_the_matching_author(treg_transport):
    config = dict(_TREG_CONFIG)
    fake = treg_transport(_fixture("linkedin_search_person.json"), _PERSON_POSTS)

    result = _linkedin.search_linkedin_treg("Noor Castellanos", _FROM, _TO, config)
    items = _linkedin.parse_linkedin_response(result, from_date=_FROM, to_date=_TO)
    _linkedin.enrich_author_posts_treg(
        items, "Noor Castellanos", config, _FROM, _TO,
        person_url="https://www.linkedin.com/in/noor-pinned",
    )

    posts_calls = [r for r in fake.requests if r["url"].endswith("/treg.linkedin.user.posts")]
    assert [call["body"] for call in posts_calls] == [{"linkedin_handle": "noor-pinned"}]


def test_treg_unconfirmed_person_run_reads_no_author_posts(treg_transport):
    config = dict(_TREG_CONFIG)
    fake = treg_transport(_fixture("linkedin_search_person.json"), _PERSON_POSTS)

    result = _linkedin.search_linkedin_treg("Noor Castellanos", _FROM, _TO, config)
    items = _linkedin.parse_linkedin_response(result, from_date=_FROM, to_date=_TO)
    extra = _linkedin.enrich_author_posts_treg(items, "Noor Castellanos", config, _FROM, _TO, person_url="")

    assert extra == []
    assert len(fake.requests) == 1


def test_pinned_person_profile_follows_the_person_run_identity():
    from lib import person as _person
    from lib import pipeline as _pipeline

    assert _pipeline._pinned_person_profile({}) is None
    ctx = _person.PersonContext(full_name="Noor Castellanos")
    assert _pipeline._pinned_person_profile({"_person": ctx}) == ""
    ctx.linkedin_url = "https://www.linkedin.com/in/noor-pinned"
    ctx.set_identity(_person.IDENTITY_UNCERTAIN)
    assert _pipeline._pinned_person_profile({"_person": ctx}) == ""
    ctx.set_identity(_person.IDENTITY_HEDGED)
    assert _pipeline._pinned_person_profile({"_person": ctx}) == "https://www.linkedin.com/in/noor-pinned"
    ctx.set_identity(_person.IDENTITY_CONFIRMED)
    assert _pipeline._pinned_person_profile({"_person": ctx}) == "https://www.linkedin.com/in/noor-pinned"


@pytest.mark.parametrize(
    "from_date, expected",
    [
        ("2026-12-09", ["last-day"]),
        ("2026-12-08", ["last-day", "last-week"]),
        ("2026-12-03", ["last-day", "last-week"]),
        ("2026-12-02", ["last-week", "last-month"]),
    ],
)
def test_buckets_for_window_inclusive_age_boundary(from_date, expected):
    today = _dt.date(2026, 12, 9)
    assert _linkedin._buckets_for_window(from_date, "2026-12-09", "last-month", today=today) == expected


def test_search_linkedin_clamps_page_timeout_and_drops_retry_near_budget_deadline():
    # SEARCH_BUDGET_SECONDS=120, PAGE_TIMEOUT=30, MIN_PAGE_TIMEOUT=5.
    # Start at t=100 -> deadline=220.
    # Page 1: t=100 (remaining=120) -> timeout=30, retries=2
    # Page 2: t=170 (remaining=50 <= 30*2+2) -> timeout=30, retries=1
    # Page 3: t=208 (remaining=12 < 30) -> timeout=12, retries=1
    # Page 4: t=218 (remaining=2 < MIN_PAGE_TIMEOUT) -> timeout=5, retries=1
    times = iter([100.0, 100.0, 170.0, 208.0, 218.0])
    responses = [
        {"posts": [{"url": "https://lnkd/1", "text": "p1"}], "cursor": "c2"},
        {"posts": [{"url": "https://lnkd/2", "text": "p2"}], "cursor": "c3"},
        {"posts": [{"url": "https://lnkd/3", "text": "p3"}], "cursor": "c4"},
        {"posts": []},
    ]
    with mock.patch("lib.linkedin._buckets_for_window", return_value=["last-month"]), \
            mock.patch("lib.linkedin.time.monotonic", side_effect=lambda: next(times)), \
            mock.patch("lib.linkedin.http.get", side_effect=responses) as get:
        result = search_linkedin("AI agents", "2026-11-09", "2026-12-09", token="dummy-token")

    assert len(result["posts"]) == 3
    calls = [(c.kwargs["timeout"], c.kwargs["retries"]) for c in get.call_args_list]
    assert calls == [(30.0, 2), (30.0, 1), (12.0, 1), (5.0, 1)]


def test_search_linkedin_no_posts_found_404_does_not_leak_to_outer_failure_sink():
    from lib import http as _http

    def raise_empty_404(*_args, **_kwargs):
        exc = _http.HTTPError("Not Found", status_code=404, body='{"message": "No posts found"}')
        _http._record_failure(exc)
        raise exc

    with mock.patch("lib.linkedin._buckets_for_window", return_value=["last-month"]), \
            mock.patch("lib.linkedin.http.get", side_effect=raise_empty_404):
        with _http.capture_failures() as outer_failures:
            result = search_linkedin("niche topic", "2026-11-09", "2026-12-09", token="dummy-token")

    assert result == {"posts": []}
    assert outer_failures == []


def test_treg_errors_classify_to_expected_pipeline_outcome_states():
    from lib import health as _health
    from lib import pipeline as _pipeline
    from lib import treg as _treg

    expected = {
        _treg.OUT_OF_CREDITS: _health.PAYMENT_REQUIRED,
        _treg.AUTH_FAILED: _health.AUTH_FAILED,
        _treg.RATE_LIMITED: _health.RATE_LIMITED,
        _treg.TIMEOUT: _health.TIMEOUT,
        _treg.OVER_BUDGET: _health.ERROR,
    }
    assert set(_linkedin._TREG_ERRORS) == set(expected)
    for status, expected_state in expected.items():
        artifact = _pipeline._result_outcome_artifact(
            "linkedin", {"posts": [], "error": _linkedin._TREG_ERRORS[status]},
        )
        assert artifact["_source_outcome"]["state"] == expected_state


def test_buckets_for_window_uses_utc_today_across_timezones(monkeypatch):
    from types import SimpleNamespace

    def freeze(utc_now: _dt.datetime, local_day: _dt.date) -> None:
        class FrozenDate(_dt.date):
            @classmethod
            def today(cls):
                return local_day

        class FrozenDateTime(_dt.datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is not None:
                    return utc_now.astimezone(tz)
                return _dt.datetime(local_day.year, local_day.month, local_day.day, 4, 0)

        monkeypatch.setattr(
            _linkedin,
            "datetime",
            SimpleNamespace(date=FrozenDate, datetime=FrozenDateTime, timezone=_dt.timezone),
        )

    # East of UTC (e.g. UTC+8 at 04:00 local while UTC is still 2026-03-01):
    # a 30-day UTC window (2026-01-30..2026-03-01) has age_days=31 and must stay in last-month.
    freeze(_dt.datetime(2026, 3, 1, 20, 0, tzinfo=_dt.timezone.utc), _dt.date(2026, 3, 2))
    assert _linkedin._buckets_for_window("2026-01-30", "2026-03-01", "last-month") == [
        "last-week",
        "last-month",
    ]
    assert _linkedin.treg_date_posted("2026-01-30", "2026-03-01") == "last-month"

    # West of UTC (e.g. UTC-8 at 17:00 local while UTC is already 2026-03-02):
    # a 1-day UTC window (2026-03-01..2026-03-02) has age_days=2 and must include last-week.
    freeze(_dt.datetime(2026, 3, 2, 1, 0, tzinfo=_dt.timezone.utc), _dt.date(2026, 3, 1))
    assert _linkedin._buckets_for_window("2026-03-01", "2026-03-02", "last-month") == [
        "last-day",
        "last-week",
    ]
    assert _linkedin.treg_date_posted("2026-03-01", "2026-03-02") == "last-week"
