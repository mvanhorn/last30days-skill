"""Tests for GitHub source module."""

import json
import unittest
import urllib.parse
from http.client import IncompleteRead
from io import BytesIO
from unittest.mock import patch, MagicMock

from lib import github


class TestResolveToken(unittest.TestCase):
    def test_explicit_token(self):
        self.assertEqual(github._resolve_token("my-token"), "my-token")

    @patch.dict("os.environ", {"GITHUB_TOKEN": "env-token"})
    def test_env_token(self):
        self.assertEqual(github._resolve_token(), "env-token")

    @patch.dict("os.environ", {}, clear=True)
    @patch("subprocess.run")
    def test_gh_cli_fallback(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="gh-token\n")
        # Clear GITHUB_TOKEN from env for this test
        result = github._resolve_token()
        self.assertEqual(result, "gh-token")

    @patch.dict("os.environ", {}, clear=True)
    @patch("subprocess.run", side_effect=FileNotFoundError)
    def test_no_token_available(self, mock_run):
        result = github._resolve_token()
        self.assertIsNone(result)


class TestParseRepoFromUrl(unittest.TestCase):
    def test_issue_url(self):
        url = "https://github.com/facebook/react/issues/123"
        self.assertEqual(github._parse_repo_from_url(url), "facebook/react")

    def test_pr_url(self):
        url = "https://github.com/vercel/next.js/pull/456"
        self.assertEqual(github._parse_repo_from_url(url), "vercel/next.js")

    def test_empty(self):
        self.assertEqual(github._parse_repo_from_url(""), "")


class TestParseDate(unittest.TestCase):
    def test_iso_date(self):
        self.assertEqual(github._parse_date("2026-03-15T12:00:00Z"), "2026-03-15")

    def test_none(self):
        self.assertIsNone(github._parse_date(None))

    def test_empty(self):
        self.assertIsNone(github._parse_date(""))

    def test_rejects_garbage(self):
        """The old naive slicing returned 'hello worl' for 'hello world'. Reject it."""
        self.assertIsNone(github._parse_date("hello world"))
        self.assertIsNone(github._parse_date("not-a-date"))
        self.assertIsNone(github._parse_date("abcdefghij"))

    def test_rejects_invalid_date_values(self):
        """An out-of-range date like 2026-99-99 is not a real date."""
        self.assertIsNone(github._parse_date("2026-99-99"))

    def test_iso_with_offset(self):
        self.assertEqual(github._parse_date("2026-03-15T12:00:00+00:00"), "2026-03-15")

    def test_iso_with_no_colon_offset(self):
        self.assertEqual(github._parse_date("2026-03-15T12:00:00+0000"), "2026-03-15")


class TestSearchGithub(unittest.TestCase):
    @patch.dict("os.environ", {}, clear=True)
    @patch("subprocess.run", side_effect=FileNotFoundError)
    @patch("lib.github._fetch_json", return_value=None)
    def test_no_token_unauth_rate_limited_sets_error(self, mock_fetch, mock_run):
        # No token -> unauthenticated request; on failure (likely anon rate
        # limit) the envelope carries a clear error instead of being silent.
        result = github.search_github("react", "2026-03-01", "2026-03-31", token=None)
        self.assertEqual(result.get("items", []), [])
        self.assertIn("error", result)
        self.assertIn("unauthenticated", result["error"].lower())
        self.assertIn("context", result)
        self.assertEqual(result["context"]["from_date"], "2026-03-01")
        # Unauth requests are capped to the low-rate tier.
        self.assertLessEqual(result["context"]["count"], github.UNAUTH_COUNT_CAP)
        # The request was actually attempted without a token (no early return).
        mock_fetch.assert_called_once()
        self.assertIsNone(mock_fetch.call_args.kwargs.get("token"))

    @patch.dict("os.environ", {}, clear=True)
    @patch("subprocess.run", side_effect=FileNotFoundError)
    @patch("lib.github._fetch_json", return_value={"items": [{"id": 1, "title": "x"}]})
    def test_no_token_unauth_success_returns_items(self, mock_fetch, mock_run):
        result = github.search_github("react", "2026-03-01", "2026-03-31", token=None)
        self.assertEqual(len(result["items"]), 1)
        self.assertNotIn("error", result)

    def test_resolve_token_public_alias(self):
        """resolve_token is the public entry point pipeline uses; _resolve_token stays
        private. Both should return the same value for the same input."""
        self.assertEqual(
            github.resolve_token("explicit-token"),
            github._resolve_token("explicit-token"),
        )
        self.assertEqual(github.resolve_token("explicit-token"), "explicit-token")

    @patch.object(github, "_fetch_json")
    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_search_returns_raw_envelope(self, mock_token, mock_fetch):
        mock_fetch.return_value = {
            "total_count": 1,
            "items": [
                {
                    "html_url": "https://github.com/facebook/react/issues/42",
                    "title": "React Server Components bug",
                    "body": "There is a bug when using RSC with streaming...",
                    "created_at": "2026-03-15T10:00:00Z",
                    "state": "open",
                    "comments": 12,
                    "reactions": {"total_count": 8},
                    "labels": [{"name": "bug"}, {"name": "rsc"}],
                    "user": {"login": "testuser"},
                },
            ],
        }
        # Search returns raw envelope; parse normalizes.
        response = github.search_github("react", "2026-03-01", "2026-03-31")
        self.assertEqual(len(response["items"]), 1)
        self.assertEqual(response["items"][0]["title"], "React Server Components bug")
        self.assertEqual(response["context"]["from_date"], "2026-03-01")

        items = github.parse_github_response(response)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["source"], "github")
        self.assertEqual(item["container"], "facebook/react")
        self.assertEqual(item["title"], "React Server Components bug")
        self.assertEqual(item["date"], "2026-03-15")
        self.assertEqual(item["author"], "testuser")
        self.assertIn("bug", item["metadata"]["labels"])
        self.assertEqual(item["metadata"]["state"], "open")
        self.assertEqual(item["metadata"]["comment_count"], 12)
        self.assertEqual(item["metadata"]["reactions"], 8)
        self.assertEqual(item["engagement"]["reactions"], 8)
        self.assertEqual(item["engagement"]["comments"], 12)
        self.assertFalse(item["metadata"]["is_pr"])

    @patch.object(github, "_fetch_json", return_value={"items": []})
    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_search_is_bounded_by_window_end(self, mock_token, mock_fetch):
        """An --as-of window must not fetch issues created after its end date."""
        github.search_github("react", "2026-05-31", "2026-06-30")
        self.assertTrue(mock_fetch.call_args_list)
        for call in mock_fetch.call_args_list:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(call.args[0]).query)["q"][0]
            self.assertIn("created:2026-05-31..2026-06-30", q)

    @patch.object(github, "_fetch_json", return_value=None)
    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_rate_limit_returns_empty_envelope(self, mock_token, mock_fetch):
        """403 rate limit returns envelope with empty items list."""
        response = github.search_github("react", "2026-03-01", "2026-03-31")
        self.assertEqual(response["items"], [])
        self.assertEqual(github.parse_github_response(response), [])

    @patch.object(github, "_fetch_json")
    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_pr_detected(self, mock_token, mock_fetch):
        mock_fetch.return_value = {
            "total_count": 1,
            "items": [
                {
                    "html_url": "https://github.com/vercel/next.js/pull/99",
                    "title": "Add streaming support",
                    "body": "This PR adds...",
                    "created_at": "2026-03-20T10:00:00Z",
                    "state": "open",
                    "comments": 5,
                    "reactions": {"total_count": 3},
                    "labels": [],
                    "user": {"login": "dev"},
                    "pull_request": {"url": "..."},
                },
            ],
        }
        response = github.search_github("next.js", "2026-03-01", "2026-03-31")
        items = github.parse_github_response(response)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["metadata"]["is_pr"])


class TestParseGithubResponse(unittest.TestCase):
    """Fixture-driven parse tests: feed a synthetic search_github envelope to
    parse_github_response and assert normalized output.

    This contract (search returns dict envelope, parse turns it into a list)
    matches every other source adapter. Before this refactor, search_github
    returned a bare list and there was no parse step, blocking fixture tests.
    """

    _RAW_ENVELOPE = {
        "items": [
            {
                "html_url": "https://github.com/facebook/react/issues/42",
                "title": "React Server Components bug",
                "body": "There is a bug when using RSC with streaming...",
                "created_at": "2026-03-15T10:00:00Z",
                "state": "open",
                "comments": 12,
                "reactions": {"total_count": 8},
                "labels": [{"name": "bug"}, {"name": "rsc"}],
                "user": {"login": "testuser"},
            },
            {
                "html_url": "https://github.com/vercel/next.js/pull/99",
                "title": "Add React streaming support",
                "body": "This PR adds...",
                "created_at": "2026-03-20T10:00:00Z",
                "state": "open",
                "comments": 5,
                "reactions": {"total_count": 3},
                "labels": [],
                "user": {"login": "dev"},
                "pull_request": {"url": "..."},
            },
        ],
        "context": {
            "core": "react",
            "from_date": "2026-03-01",
            "to_date": "2026-03-31",
            "count": 25,
        },
    }

    def test_normalizes_items(self):
        items = github.parse_github_response(self._RAW_ENVELOPE)
        self.assertEqual(len(items), 2)
        by_url = {i["url"]: i for i in items}
        issue = by_url["https://github.com/facebook/react/issues/42"]
        self.assertEqual(issue["source"], "github")
        self.assertEqual(issue["container"], "facebook/react")
        self.assertEqual(issue["title"], "React Server Components bug")
        self.assertEqual(issue["date"], "2026-03-15")
        self.assertEqual(issue["author"], "testuser")
        self.assertEqual(issue["engagement"]["reactions"], 8)
        self.assertEqual(issue["engagement"]["comments"], 12)
        self.assertFalse(issue["metadata"]["is_pr"])

    def test_detects_pr(self):
        items = github.parse_github_response(self._RAW_ENVELOPE)
        pr = next(i for i in items if "/pull/" in i["url"])
        self.assertTrue(pr["metadata"]["is_pr"])

    def test_date_filter_drops_outside_window(self):
        envelope = {
            "items": [
                {
                    "html_url": "https://github.com/foo/bar/issues/1",
                    "title": "Too old",
                    "created_at": "2026-01-15T10:00:00Z",
                    "comments": 0, "reactions": {"total_count": 0},
                    "labels": [], "user": {"login": "x"},
                },
                {
                    "html_url": "https://github.com/foo/bar/issues/2",
                    "title": "In window",
                    "created_at": "2026-03-15T10:00:00Z",
                    "comments": 0, "reactions": {"total_count": 0},
                    "labels": [], "user": {"login": "x"},
                },
            ],
            "context": {"core": "foo", "from_date": "2026-03-01",
                        "to_date": "2026-03-31", "count": 25},
        }
        items = github.parse_github_response(envelope)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "In window")

    def test_sorts_by_relevance(self):
        envelope = {
            "items": [
                {"html_url": "https://github.com/foo/bar/issues/1",
                 "title": "Unrelated work", "comments": 0,
                 "reactions": {"total_count": 0}},
                {"html_url": "https://github.com/foo/bar/issues/2",
                 "title": "foo", "comments": 100,
                 "reactions": {"total_count": 500}},
            ],
            "context": {"core": "foo"},
        }
        items = github.parse_github_response(envelope)
        self.assertEqual(
            [item["url"] for item in items],
            ["https://github.com/foo/bar/issues/2", "https://github.com/foo/bar/issues/1"],
        )
        scores = [i.get("relevance", 0) for i in items]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_drops_results_that_do_not_name_the_topic(self):
        envelope = {
            "items": [
                {"html_url": "https://github.com/vercel/next.js/pull/99",
                 "title": "Add streaming support", "comments": 5,
                 "reactions": {"total_count": 3}},
                {"html_url": "https://github.com/vercel/next.js/pull/100",
                 "title": "Add React streaming support", "comments": 0,
                 "reactions": {"total_count": 0}},
            ],
            "context": {"core": "react"},
        }
        items = github.parse_github_response(envelope)
        self.assertEqual(
            [item["url"] for item in items],
            ["https://github.com/vercel/next.js/pull/100"],
        )

    def test_empty_envelope(self):
        self.assertEqual(github.parse_github_response({"items": []}), [])
        self.assertEqual(github.parse_github_response({}), [])


class TestComputeRelevance(unittest.TestCase):
    def test_basic_relevance(self):
        score = github._compute_relevance("react hooks", "React Hooks Tutorial", 0, 10, 5)
        self.assertGreater(score, 0.5)
        self.assertLessEqual(score, 1.0)

    def test_lower_rank_lower_score(self):
        high = github._compute_relevance("react", "React", 0, 0, 0)
        low = github._compute_relevance("react", "React", 20, 0, 0)
        self.assertGreater(high, low)


class TestFetchItemComments(unittest.TestCase):
    def test_bot_detection_uses_type_or_conventional_identity_suffix(self):
        self.assertTrue(github._is_bot_user({"login": "release-helper", "type": "Bot"}))
        self.assertTrue(github._is_bot_user({"login": "dependabot[bot]"}))
        self.assertTrue(github._is_bot_user({"login": "actions", "name": "CI Helper [BOT]"}))
        self.assertFalse(github._is_bot_user({"login": "robotics-team", "type": "User"}))
        self.assertFalse(github._is_bot_user(None))
        self.assertFalse(github._is_bot_user({}))

    @patch.object(github, "_fetch_json")
    def test_non_positive_limit_skips_request(self, mock_fetch):
        self.assertEqual(
            github._fetch_item_comments(
                "https://github.com/example/project/issues/9",
                max_comments=0,
            ),
            [],
        )
        mock_fetch.assert_not_called()

    @patch.object(github, "_fetch_json")
    def test_requests_largest_page_without_unsupported_sort(self, mock_fetch):
        mock_fetch.return_value = []

        github._fetch_item_comments(
            "https://github.com/example/project/issues/9",
        )

        self.assertEqual(
            mock_fetch.call_args.args[0],
            "https://api.github.com/repos/example/project/issues/9/comments?per_page=100",
        )
        self.assertNotIn("sort=", mock_fetch.call_args.args[0])
        self.assertNotIn("direction=", mock_fetch.call_args.args[0])
        self.assertIsNone(mock_fetch.call_args.kwargs.get("token"))

    @patch.object(github, "_fetch_json")
    def test_filters_bots_and_stably_ranks_humans_by_reactions(self, mock_fetch):
        mock_fetch.return_value = [
            {
                "body": "Early low-signal response",
                "reactions": {"total_count": 5},
                "user": {"login": "alice", "type": "User"},
            },
            {
                "body": "Automated release summary",
                "reactions": {"total_count": 100},
                "user": {"login": "release-helper", "type": "Bot"},
            },
            {
                "body": "Dependency update",
                "reactions": {"total_count": 90},
                "user": {"login": "dependabot[bot]"},
            },
            {
                "body": "First tied human response",
                "reactions": {"total_count": 21},
                "user": {"login": "bruno", "type": "User"},
            },
            {
                "body": "Workflow report",
                "reactions": {"total_count": 80},
                "user": {"login": "actions", "name": "CI Helper [BOT]"},
            },
            {
                "body": "Highest-signal human response",
                "reactions": {"total_count": 34},
                "user": {"login": "carol"},
            },
            {
                "body": "Second tied human response",
                "reactions": {"total_count": 21},
                "user": {"login": "dana"},
            },
            {
                "body": "Deleted author's useful response",
                "reactions": {"total_count": 13},
                "user": None,
            },
        ]

        comments = github._fetch_item_comments(
            "https://github.com/example/project/issues/9",
            max_comments=3,
        )

        self.assertEqual(
            comments,
            [
                {
                    "score": 34,
                    "excerpt": "Highest-signal human response",
                    "author": "carol",
                },
                {
                    "score": 21,
                    "excerpt": "First tied human response",
                    "author": "bruno",
                },
                {
                    "score": 21,
                    "excerpt": "Second tied human response",
                    "author": "dana",
                },
            ],
        )


class TestPersonPushEventsLane(unittest.TestCase):
    """Person mode must not go dark when PR search returns nothing."""

    @staticmethod
    def _event(
        event_id,
        *,
        actor="kurt",
        repo="kurt/power-bi-agentic-development",
        created_at="2026-07-22T20:28:18Z",
        event_type="PushEvent",
    ):
        return {
            "id": str(event_id),
            "type": event_type,
            "actor": {"login": actor},
            "repo": {"name": repo},
            "created_at": created_at,
        }

    def _run(self):
        with patch.object(github, "_resolve_token", return_value="t"), \
                patch.object(github, "_enrich_own_repo", return_value={}), \
                patch.object(github, "_fetch_repo_info", return_value={
                    "stars": 811,
                    "forks": 119,
                    "description": "Claude Code plugin marketplace for Power BI",
                    "language": "Python",
                    "open_issues": 4,
                }):
            return github.search_github_person(
                "kurt", "2026-06-25", "2026-07-25", token="t",
            )

    def test_unsearchable_account_falls_back_to_actor_push_events(self):
        def fetch(url, **kwargs):
            if "search/issues" in url:
                return None
            return [self._event(1)]

        with patch.object(github, "_fetch_json", side_effect=fetch):
            items = self._run()

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["container"], "kurt/power-bi-agentic-development")
        self.assertEqual(items[0]["date"], "2026-07-22")
        self.assertIn("@kurt pushed", items[0]["title"])
        self.assertIn("recent-push", items[0]["metadata"]["labels"])
        self.assertEqual(items[0]["metadata"]["event_type"], "PushEvent")

    def test_empty_pr_search_falls_back_to_actor_push_events(self):
        def fetch(url, **kwargs):
            if "search/issues" in url:
                return {"total_count": 0, "items": []}
            return [self._event(1, actor="KURT")]

        with patch.object(github, "_fetch_json", side_effect=fetch):
            items = self._run()

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["author"], "KURT")

    def test_other_actor_push_is_rejected(self):
        def fetch(url, **kwargs):
            if "search/issues" in url:
                return {"total_count": 0, "items": []}
            return [self._event(1, actor="collaborator")]

        with patch.object(github, "_fetch_json", side_effect=fetch):
            items = self._run()

        self.assertEqual(items, [])

    def test_discovers_push_on_second_events_page(self):
        first_page = [
            self._event(
                i,
                event_type="WatchEvent",
                created_at=f"2026-07-{24 - (i // 25):02d}T12:00:00Z",
            )
            for i in range(github.PERSON_EVENTS_PER_PAGE)
        ]
        requested_urls = []

        def fetch(url, **kwargs):
            requested_urls.append(url)
            if "search/issues" in url:
                return {"total_count": 0, "items": []}
            if "&page=1" in url:
                return first_page
            if "&page=2" in url:
                return [self._event(101, repo="kurt/page-two")]
            self.fail(f"Unexpected URL: {url}")

        with patch.object(github, "_fetch_json", side_effect=fetch):
            items = self._run()

        self.assertEqual([item["container"] for item in items], ["kurt/page-two"])
        self.assertTrue(any("&page=2" in url for url in requested_urls))

    def test_requests_page_after_three_full_event_pages(self):
        full_page = [
            self._event(
                i,
                event_type="WatchEvent",
                created_at="2026-07-24T12:00:00Z",
            )
            for i in range(github.PERSON_EVENTS_PER_PAGE)
        ]
        requested_pages = []

        def fetch(url, **kwargs):
            if "search/issues" in url:
                return {"total_count": 0, "items": []}
            page = int(url.rsplit("&page=", 1)[1])
            requested_pages.append(page)
            return full_page if page <= 3 else []

        with patch.object(github, "_fetch_json", side_effect=fetch):
            items = self._run()

        self.assertEqual(items, [])
        self.assertEqual(requested_pages, [1, 2, 3, 4])

    def test_stops_paging_at_event_older_than_window(self):
        requested_urls = []

        def fetch(url, **kwargs):
            requested_urls.append(url)
            if "search/issues" in url:
                return {"total_count": 0, "items": []}
            if "&page=1" in url:
                return [
                    self._event(1, event_type="WatchEvent"),
                    self._event(2, created_at="2026-06-24T23:59:59Z"),
                ]
            self.fail("Events paging continued after reaching an old event")

        with patch.object(github, "_fetch_json", side_effect=fetch):
            items = self._run()

        self.assertEqual(items, [])
        event_urls = [url for url in requested_urls if "/events/public" in url]
        self.assertEqual(len(event_urls), 1)

    def test_ranks_all_event_repos_before_applying_depth_cap(self):
        events = [
            self._event(1, repo="kurt/newest", created_at="2026-07-24T12:00:00Z"),
            self._event(2, repo="kurt/recent", created_at="2026-07-23T12:00:00Z"),
            self._event(3, repo="kurt/third", created_at="2026-07-22T12:00:00Z"),
            self._event(4, repo="kurt/high-star", created_at="2026-07-21T12:00:00Z"),
        ]
        stars = {
            "kurt/newest": 3,
            "kurt/recent": 2,
            "kurt/third": 1,
            "kurt/high-star": 10_000,
        }

        def repo_info(repo, token):
            return {
                "stars": stars[repo],
                "forks": 0,
                "description": "",
                "language": "Python",
                "open_issues": 0,
            }

        with patch.object(github, "_fetch_json", return_value=events), \
                patch.object(github, "_fetch_repo_info", side_effect=repo_info), \
                patch.object(github, "_enrich_own_repo", return_value={}) as enrich:
            items = github._person_recent_pushes(
                "kurt",
                "2026-06-25",
                "2026-07-25",
                {"own_repos": 3},
                "t",
            )

        containers = [item["container"] for item in items]
        self.assertIn("kurt/high-star", containers)
        self.assertNotIn("kurt/third", containers)
        self.assertEqual(enrich.call_count, 3)

    def test_aggregates_each_repo_at_its_latest_matching_push(self):
        events = [
            self._event(2, created_at="2026-07-24T12:00:00Z"),
            self._event(1, created_at="2026-07-20T12:00:00Z"),
        ]

        with patch.object(github, "_fetch_json", return_value=events), \
                patch.object(github, "_fetch_repo_info", return_value={}), \
                patch.object(github, "_enrich_own_repo", return_value={}):
            items = github._person_recent_pushes(
                "kurt",
                "2026-06-25",
                "2026-07-25",
                {"own_repos": 5},
                "t",
            )

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["date"], "2026-07-24")
        self.assertEqual(items[0]["metadata"]["event_id"], "2")


class TestPersonVelocityWindow(unittest.TestCase):
    """Person-mode PR counts must cover the requested window, not up to today."""

    def _run(self, from_date, to_date, *, open_response=None):
        queries = []

        def fetch(url, **kwargs):
            if "search/issues" in url:
                query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["q"][0]
                queries.append(query)
                if query.endswith(" is:open"):
                    return open_response
                count = 4 if query.endswith(" is:merged") else 10
                return {"total_count": count, "items": []}
            return []

        with patch.object(github, "_resolve_token", return_value="t"), \
                patch.object(github, "_fetch_json", side_effect=fetch):
            items = github.search_github_person("kurt", from_date, to_date, token="t")
        return queries, items

    def test_pr_searches_end_at_window_end(self):
        queries, _ = self._run("2026-05-31", "2026-06-30")

        self.assertEqual(len(queries), 3)
        for q in queries:
            self.assertIn("created:2026-05-31..2026-06-30", q)
            self.assertEqual(q.count("created:"), 1)

    def test_velocity_label_uses_window_length(self):
        _, items = self._run("2026-07-16", "2026-10-14")

        self.assertIn("CONTRIBUTION VELOCITY (last 90 days)", items[0]["snippet"])

    def test_open_pr_count_excludes_closed_unmerged_prs(self):
        for count in (2, 0):
            with self.subTest(open_prs=count):
                _, items = self._run(
                    "2026-05-31", "2026-06-30",
                    open_response={"total_count": count, "incomplete_results": False},
                )
                self.assertIn(f"10 total PRs submitted, {count} still open", items[0]["snippet"])

    def test_unavailable_open_pr_count_is_omitted(self):
        responses = (None, {"total_count": 2, "incomplete_results": True}, {"total_count": 11})
        for response in responses:
            with self.subTest(response=response):
                _, items = self._run("2026-05-31", "2026-06-30", open_response=response)
                self.assertIn("10 total PRs submitted\n", items[0]["snippet"])
                self.assertNotIn("still open", items[0]["snippet"])

    def test_unreadable_open_pr_response_keeps_person_report(self):
        def fetch(request, timeout):
            parsed = urllib.parse.urlsplit(request.full_url)
            if parsed.path == "/search/repositories":
                return BytesIO(b'{"items":[]}')
            self.assertEqual(parsed.path, "/search/issues")
            query = urllib.parse.parse_qs(parsed.query)["q"][0]
            if query.endswith(" is:open"):
                return open_response
            count = 4 if query.endswith(" is:merged") else 10
            return BytesIO(json.dumps({"total_count": count, "items": []}).encode())

        truncated = MagicMock()
        truncated.__enter__.return_value.read.side_effect = IncompleteRead(b"", 1)
        for case, open_response in (("truncated", truncated), ("invalid UTF-8", BytesIO(b"\xff"))):
            with self.subTest(case=case), patch.object(github.http, "open_request", side_effect=fetch):
                items = github.search_github_person("kurt", "2026-05-31", "2026-06-30", token="t")
                self.assertIn("10 total PRs submitted\n", items[0]["snippet"])
                self.assertNotIn("still open", items[0]["snippet"])



class TestStripSearchQualifiers(unittest.TestCase):
    """Planner-injected GitHub search qualifiers must never reach the query
    builder: search_github appends its own created:>{from_date}, and two
    created: qualifiers collide (GitHub honors the first), which then makes
    the local date filter drop everything (issue #949)."""

    def test_strips_qualifiers_keeps_words(self):
        self.assertEqual(
            github.strip_search_qualifiers(
                "open source ai stars:>1000 created:>2025-03-20"
            ),
            "open source ai",
        )

    def test_plain_word_is_not_a_qualifier_without_colon(self):
        self.assertEqual(
            github.strip_search_qualifiers("ai in healthcare"),
            "ai in healthcare",
        )

    def test_qualifiers_removed_from_mixed_topic(self):
        self.assertEqual(
            github.strip_search_qualifiers("langchain is:issue created:>2026-01-01"),
            "langchain",
        )

    def test_paren_wrapped_qualifier_stripped(self):
        # Wrapper shapes bypassed the strip until the boundary accepted them
        # (issue #952); a surviving created: would collide with the adapter's
        # own window and silently zero out the source (issue #949 class).
        self.assertEqual(
            github.strip_search_qualifiers("(created:>2025-03-20)"),
            "",
        )

    def test_double_quote_wrapped_qualifier_stripped(self):
        self.assertEqual(
            github.strip_search_qualifiers('"created:>2025-03-20"'),
            "",
        )

    def test_single_quote_wrapped_qualifier_stripped(self):
        self.assertEqual(
            github.strip_search_qualifiers("'is:issue'"),
            "",
        )

    def test_bracket_wrapped_qualifier_stripped(self):
        self.assertEqual(
            github.strip_search_qualifiers("[stars:>1000]"),
            "",
        )

    def test_wrapped_qualifier_among_words_leaves_no_empty_pair(self):
        self.assertEqual(
            github.strip_search_qualifiers("ai (created:>2025-03-20) model"),
            "ai model",
        )

    def test_quoted_value_and_wrapped_qualifier_both_stripped(self):
        self.assertEqual(
            github.strip_search_qualifiers('label:"bug fix" (created:>2025-03-20)'),
            "",
        )

    def test_wrapped_and_plain_duplicate_qualifiers_both_stripped(self):
        self.assertEqual(
            github.strip_search_qualifiers("(created:>2025-03-20) created:>2026-01-01"),
            "",
        )

    def test_nested_wrapper_collapses_to_fixpoint(self):
        self.assertEqual(
            github.strip_search_qualifiers("((created:>2025-03-20))"),
            "",
        )

    def test_missing_closer_qualifier_still_stripped(self):
        self.assertEqual(
            github.strip_search_qualifiers("(created:>2025-03-20"), "",
        )

    def test_wrapper_cleanup_preserves_real_topic_text(self):
        for topic, expected in [
            ("ai (foo", "ai (foo"),
            ("ai (foo created:>2025-03-20", "ai (foo"),
            ("(foo) created:>2025-03-20", "(foo)"),
            ('"quoted topic" created:>2025-03-20', '"quoted topic"'),
            ("([foo created:>2025-03-20", "([foo"),
            ("(", "("),
            (")", ")"),
        ]:
            with self.subTest(topic=topic):
                self.assertEqual(github.strip_search_qualifiers(topic), expected)

    def test_quote_wrapped_with_space_inside_does_not_leak_qualifier(self):
        # '"created:>2025-03-20 abc"' has a space in the quoted value, so it is
        # not a single wrapper pair; the qualifier itself must still not reach
        # the query.
        result = github.strip_search_qualifiers('"created:>2025-03-20 abc"')
        self.assertNotIn("created:", result)

    def test_wrapped_qualifier_with_glued_term_preserves_term(self):
        # Mirrors the plain glued-term case: "(created:>2025-03-20,robotics)"
        # must strip the qualifier and keep the term, with no created: leak.
        result = github.strip_search_qualifiers("(created:>2025-03-20,robotics)")
        self.assertIn("robotics", result)
        self.assertNotIn("created:", result)

    def test_case_insensitive_qualifier_only_topic(self):
        self.assertEqual(github.strip_search_qualifiers("Stars:>1000"), "")

    def test_slash_containing_value_consumed(self):
        self.assertEqual(
            github.strip_search_qualifiers("repo:facebook/react bug"),
            "bug",
        )

    def test_qualifier_glued_after_comma_is_stripped(self):
        # A comma-glued qualifier (planner output like "ai,created:>2025-03-20")
        # must not survive to collide with the adapter's own created: window.
        self.assertEqual(
            github.strip_search_qualifiers("ai,created:>2025-03-20"),
            "ai,",
        )

    def test_qualifier_glued_after_semicolon_is_stripped(self):
        self.assertEqual(
            github.strip_search_qualifiers("ai;created:>2025-03-20"),
            "ai;",
        )

    def test_quoted_qualifier_value_fully_consumed(self):
        # label:"bug fix" spans a space; the whole quoted value must be
        # consumed so no stray fragment (e.g. `fix"`) reaches the query.
        self.assertEqual(
            github.strip_search_qualifiers('label:"bug fix" open source'),
            "open source",
        )

    def test_topic_term_glued_after_qualifier_value_is_preserved(self):
        # A topic term glued after a qualifier value ("created:>2025-03-20,
        # robotics") must survive stripping - the value class must stop at
        # the separator instead of greedily eating the following term.
        result = github.strip_search_qualifiers("created:>2025-03-20,robotics")
        self.assertIn("robotics", result)
        self.assertNotIn("created:", result)

    def test_mid_topic_qualifier_with_glued_term_preserves_subject(self):
        result = github.strip_search_qualifiers("ai created:>2025-03-20,robotics")
        self.assertIn("robotics", result)
        self.assertIn("ai", result)
        self.assertNotIn("created:", result)


class TestSearchGithubQualifiers(unittest.TestCase):
    """End-to-end behavior of search_github on qualifier-bearing topics."""

    def _capturing_fetch(self, captured):
        def fake_fetch(url, *args, **kwargs):
            captured["url"] = url
            captured.setdefault("urls", []).append(url)
            return {"total_count": 0, "items": []}
        return fake_fetch

    def _query(self, captured_url):
        return urllib.parse.parse_qs(
            urllib.parse.urlparse(captured_url).query
        )["q"][0]

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_planner_qualifiers_stripped_before_query_build(self, mock_token):
        captured = {}
        with patch.object(github, "_fetch_json", side_effect=self._capturing_fetch(captured)):
            github.search_github(
                "open source ai stars:>1000 created:>2025-03-20",
                "2026-07-01", "2026-07-31",
            )
        queries = [self._query(u) for u in captured["urls"]]
        # Authenticated searches must carry `is:issue` or `is:pull-request`
        # (GitHub 422s without one), so the subject is asserted per sub-query
        # rather than against a single exact string.
        self.assertEqual(len(queries), 2)
        for q in queries:
            self.assertTrue(q.startswith("is:public open source ai created:2026-07-01..2026-07-31"))
            self.assertEqual(q.count("created:"), 1)
            self.assertNotIn("stars:", q)
        self.assertEqual(
            {q.rsplit(" ", 1)[-1] for q in queries},
            {"is:issue", "is:pull-request"},
        )

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_authenticated_search_merges_issues_and_pull_requests(self, mock_token):
        """Both qualifier queries run, and their results are deduped and
        re-sorted by reactions — a plain concatenation would let the second
        query's tail outrank the first query's head."""
        issue = {"id": 1, "reactions": {"total_count": 5}}
        pull = {"id": 2, "reactions": {"total_count": 9}}
        also_issue = {"id": 1, "reactions": {"total_count": 5}}  # cross-query dupe

        def fake_fetch(url, *args, **kwargs):
            q = self._query(url)
            if "is:issue" in q:
                return {"items": [issue]}
            return {"items": [pull, also_issue]}

        with patch.object(github, "_fetch_json", side_effect=fake_fetch):
            envelope = github.search_github("topic", "2026-07-01", "2026-07-31")

        ids = [item["id"] for item in envelope["items"]]
        self.assertEqual(ids, [2, 1], "expected reaction-sorted, deduped merge")

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_authenticated_search_one_partition_fails_keeps_items_and_reports_error(self, mock_token):
        """If one authenticated partition fails (returns None) and the other
        returns items, the surviving items are kept but the envelope carries
        an error so the source is not marked as a clean success."""
        issue = {"id": 1, "reactions": {"total_count": 5}}

        def fake_fetch(url, *args, **kwargs):
            q = self._query(url)
            if "is:issue" in q:
                return {"items": [issue]}
            return None  # PR partition failed

        with patch.object(github, "_fetch_json", side_effect=fake_fetch):
            envelope = github.search_github("topic", "2026-07-01", "2026-07-31")

        self.assertEqual(len(envelope["items"]), 1)
        self.assertEqual(envelope["items"][0]["id"], 1)
        self.assertIn("error", envelope)
        self.assertIn("is:pull-request", envelope["error"])
        self.assertIn("partition", envelope["error"].lower())

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_authenticated_search_both_partitions_fail_is_full_failure(self, mock_token):
        """If both authenticated partitions fail (return None), the envelope
        has empty items and carries an error indicating complete failure."""

        with patch.object(github, "_fetch_json", return_value=None):
            envelope = github.search_github("topic", "2026-07-01", "2026-07-31")

        self.assertEqual(envelope["items"], [])
        self.assertIn("error", envelope)
        self.assertIn("GitHub", envelope["error"])

    @patch.object(github, "_resolve_token", return_value=None)
    def test_unauthenticated_search_omits_qualifier(self, mock_token):
        """Anonymous /search/issues is still grandfathered without a
        qualifier, so the single-query path must stay qualifier-free."""
        captured = {}
        with patch.object(github, "_fetch_json", side_effect=self._capturing_fetch(captured)):
            github.search_github("open source ai", "2026-07-01", "2026-07-31")
        self.assertEqual(len(captured["urls"]), 1)
        q = self._query(captured["urls"][0])
        self.assertNotIn("is:issue", q)
        self.assertNotIn("is:pull-request", q)

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_qualifier_only_topic_skips_network(self, mock_token):
        with patch.object(github, "_fetch_json") as mock_fetch:
            result = github.search_github(
                "created:>2025-03-20", "2026-07-01", "2026-07-31",
            )
        mock_fetch.assert_not_called()
        self.assertEqual(result["items"], [])
        self.assertNotIn("error", result)
        self.assertEqual(result["context"]["from_date"], "2026-07-01")

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_qualifier_key_word_without_colon_survives(self, mock_token):
        captured = {}
        with patch.object(github, "_fetch_json", side_effect=self._capturing_fetch(captured)):
            github.search_github(
                "state of the art ai", "2026-07-01", "2026-07-31",
            )
        q = self._query(captured["url"])
        # `state` is a GitHub qualifier key but appears here without a colon;
        # it must survive extract_core_subject + the qualifier strip.
        self.assertIn("state", q)
        self.assertEqual(q.count("created:"), 1)



    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_comma_glued_qualifier_builds_single_created_query(self, mock_token):
        captured = {}
        with patch.object(github, "_fetch_json", side_effect=self._capturing_fetch(captured)):
            github.search_github(
                "ai,created:>2025-03-20", "2026-07-01", "2026-07-31",
            )
        q = self._query(captured["url"])
        self.assertEqual(q.count("created:"), 1)
        self.assertIn("created:2026-07-01..2026-07-31", q)
        self.assertNotIn("created:>2025-03-20", q)

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_empty_topic_skips_network(self, mock_token):
        with patch.object(github, "_fetch_json") as mock_fetch:
            result = github.search_github("", "2026-07-01", "2026-07-31")
        mock_fetch.assert_not_called()
        self.assertEqual(result["items"], [])
        self.assertNotIn("error", result)

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_glued_term_after_qualifier_value_reaches_query(self, mock_token):
        captured = {}
        with patch.object(github, "_fetch_json", side_effect=self._capturing_fetch(captured)):
            github.search_github(
                "ai created:>2025-03-20,robotics", "2026-07-01", "2026-07-31",
            )
        q = self._query(captured["url"])
        self.assertIn("robotics", q)
        self.assertIn("ai", q)
        self.assertEqual(q.count("created:"), 1)

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_paren_wrapped_qualifier_builds_single_created_query(self, mock_token):
        # Wrapped qualifier (issue #952) must not survive into the query to
        # collide with the adapter's own created: window (issue #949 class).
        # Authenticated search emits is:issue / is:pull-request partitions
        # (GitHub 422s without one); assert the subject per sub-query.
        captured = {}
        with patch.object(github, "_fetch_json", side_effect=self._capturing_fetch(captured)):
            github.search_github(
                "open source ai (created:>2025-03-20)", "2026-07-01", "2026-07-31",
            )
        queries = [self._query(u) for u in captured["urls"]]
        self.assertEqual(len(queries), 2)
        for q in queries:
            self.assertTrue(q.startswith("is:public open source ai created:2026-07-01..2026-07-31"))
            self.assertEqual(q.count("created:"), 1)
            self.assertIn("created:2026-07-01..2026-07-31", q)
            self.assertNotIn("created:>2025-03-20", q)
            self.assertIn("open source", q)
            self.assertIn("ai", q)
        self.assertEqual(
            {q.rsplit(" ", 1)[-1] for q in queries},
            {"is:issue", "is:pull-request"},
        )

    @patch.object(github, "_resolve_token", return_value="test-token")
    def test_quote_wrapped_qualifier_only_topic_skips_network(self, mock_token):
        # A quote-wrapped qualifier-only topic strips to nothing, so the
        # adapter must skip the network (#949/#952) and return a clean
        # no-results envelope rather than ERROR (#953).
        with patch.object(github, "_fetch_json") as mock_fetch:
            result = github.search_github(
                '"created:>2025-03-20"', "2026-07-01", "2026-07-31",
            )
        mock_fetch.assert_not_called()
        self.assertEqual(result["items"], [])
        self.assertNotIn("error", result)


if __name__ == "__main__":
    unittest.main()


def test_snapshot_date_uses_in_window_release_else_window_end():
    from lib import github

    window = ("2026-09-11", "2026-10-11")
    assert github._snapshot_date([{"date": "2026-10-05"}], *window) == "2026-10-05"
    assert github._snapshot_date([{"date": "2022-11-17"}], *window) == "2026-10-11"
    assert github._snapshot_date([], *window) == "2026-10-11"
    assert github._snapshot_date([{"date": None}], *window) == "2026-10-11"


def _project_mode_items(release_date):
    from lib import github

    enrichment = {
        "info": {"stars": 40000, "open_issues": 900, "description": "A terminal", "language": "Zig"},
        "readme": "Ghostty terminal",
        "releases": [{"name": "tip", "date": release_date, "body": ""}],
        "top_issues": {},
    }
    with patch.object(github, "_resolve_token", return_value="t"), \
            patch.object(github, "_enrich_project_repo", return_value=enrichment):
        return github.search_github_project(
            ["ghostty-org/ghostty"], "2026-09-11", "2026-10-11",
        )


def test_snapshot_repo_gets_neutral_freshness_not_window_end_boost():
    # A pinned repo whose newest release predates the window is dated to_date
    # so the date filter keeps it. That date is a read time, not an event: it
    # must rank on neutral freshness, not pin to #1 on maximum freshness.
    from lib import normalize, signals

    window = ("2026-09-11", "2026-10-11")
    raw = _project_mode_items("2022-11-17") + [{
        "id": "GH9",
        "title": "ghostty-org/ghostty issue",
        "url": "https://github.com/ghostty-org/ghostty/issues/1",
        "date": "2026-09-26",
        "source": "github",
        "relevance": 0.9,
        "metadata": {"labels": ["project-mode"], "state": "open"},
    }]
    items = normalize.normalize_source_items("github", raw, *window)
    assert len(items) == 2  # the date filter still keeps the snapshot
    ranked = signals.annotate_stream(items, "ghostty", "balanced_recent", reference_date=window[1])
    by_id = {item.item_id: item for item in ranked}
    snapshot, mid = by_id["GH1"], by_id["GH9"]
    assert snapshot.local_relevance == mid.local_relevance
    assert snapshot.freshness == 50
    assert snapshot.freshness <= mid.freshness  # mid-window scores the 50 midpoint
    assert snapshot.local_rank_score <= mid.local_rank_score + 0.10  # engagement only


def test_in_window_release_keeps_normal_freshness():
    from lib import normalize, signals

    window = ("2026-09-11", "2026-10-11")
    items = normalize.normalize_source_items("github", _project_mode_items("2026-10-09"), *window)
    item = signals.annotate_stream(items, "ghostty", "balanced_recent", reference_date=window[1])[0]
    assert item.published_at == "2026-10-09"
    assert item.freshness > 80
