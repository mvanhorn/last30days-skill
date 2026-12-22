"""treg client: request shape, extraction, retries, budgets, and key plumbing.

HTTP is mocked at ``urllib.request.urlopen``; assertions read what the client
sends across that boundary and what it returns. Fixtures are fictional people.
"""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from lib import auth_safety, deepline, doctor, env, http, treg, usage

PROFILE_URL = "https://www.linkedin.com/in/dana-okafor-nwf"
HANDLE = "dana-okafor-nwf"

PROFILE_RAW = {
    "element": {
        "firstName": "Dana",
        "lastName": "Okafor",
        "headline": "VP Operations at Northwind Freight",
        "linkedinUrl": PROFILE_URL,
        "publicIdentifier": HANDLE,
        "location": {"linkedinText": "Columbus, Ohio, United States"},
        "currentPosition": [
            {"position": "VP Operations", "companyName": "Northwind Freight", "startDate": {"text": "Mar 2024"}},
        ],
        "experience": [
            {
                "position": "VP Operations",
                "companyName": "Northwind Freight",
                "companyLinkedinUrl": "https://www.linkedin.com/company/northwind-freight/",
                "startDate": {"text": "Mar 2024"},
                "endDate": {"text": "Present"},
            },
            {
                "position": "Director of Dispatch",
                "companyName": "Contoso Logistics",
                "startDate": {"text": "Jan 2019"},
                "endDate": {"text": "Feb 2024"},
            },
        ],
    },
    "status": 200,
}

POSTS_RAW = {
    "elements": [
        {
            "id": "7300000000000000001",
            "linkedinUrl": "https://www.linkedin.com/posts/dana-okafor-nwf_activity-1",
            "content": "We cut dock wait times by 30% this quarter.",
            "postedAt": {"timestamp": 1762000000000, "date": "2025-11-01T12:26:40.000Z"},
            "author": {"publicIdentifier": HANDLE, "name": "Dana Okafor"},
            "engagement": {"likes": 41, "comments": 6, "shares": 2},
        }
    ],
    "status": 200,
}


def _routed(raw: dict, provider: str = "harvestapi", output: dict | None = None) -> dict:
    """A routed treg answer: ``{output, raw, _treg}``."""
    return {
        "output": output or {},
        "raw": raw,
        "_treg": {"provider": provider, "served_by": f"{provider}.linkedin.user", "charged_micro": 1000},
    }


class _Response:
    def __init__(self, payload, status=200):
        self.status = status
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


def _http_error(code: int, body: str = "") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://treg.to", code, "fixture", hdrs={}, fp=io.BytesIO(body.encode()))


class _Transport:
    """Scripted urlopen: each step is a payload dict or an exception."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests: list[dict] = []
        self._lock = threading.Lock()

    def __call__(self, req, timeout=None):
        with self._lock:
            self.requests.append(
                {
                    "url": req.full_url,
                    "method": req.get_method(),
                    "headers": {k.lower(): v for k, v in req.header_items()},
                    "body": json.loads(req.data.decode("utf-8")) if req.data else None,
                }
            )
            step = self.steps.pop(0) if self.steps else {"rows": []}
        if callable(step):
            step = step()
        if isinstance(step, BaseException):
            raise step
        return _Response(step)


@pytest.fixture
def transport(monkeypatch):
    def install(*steps):
        fake = _Transport(*steps)
        monkeypatch.setattr(urllib.request, "urlopen", fake)
        return fake

    return install


def _refusal(code: int, error: str, retry_after: int | None = None) -> urllib.error.HTTPError:
    """treg refusing a free call: ``X-Treg-Error-Code`` and maybe ``Retry-After``."""
    headers = {"X-Treg-Error-Code": error}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    body = json.dumps({"detail": {"error": error, "message": "fixture"}})
    return urllib.error.HTTPError("https://treg.to", code, "fixture", hdrs=headers, fp=io.BytesIO(body.encode()))


def _client(caps=None) -> treg.TregClient:
    return treg.TregClient("treg-test-token", caps)


def _deadline(seconds: float = 60.0) -> float:
    return time.monotonic() + seconds


# -- request shape and extraction ---------------------------------------------


def test_profile_read_sends_token_route_headers_and_parses_roles(transport):
    fake = transport(_routed(PROFILE_RAW))

    result = _client().get_profile(HANDLE, deadline_monotonic=_deadline())

    request = fake.requests[0]
    assert request["method"] == "POST"
    assert request["url"] == "https://treg.to/call/treg.linkedin.user.profile"
    assert request["headers"]["x-treg-token"] == "treg-test-token"
    assert request["headers"]["x-treg-route-prefer"] == "harvestapi"
    assert request["body"] == {"linkedin_handle": HANDLE}
    assert result["status"] == "ok"
    profile = result["data"]
    assert profile["name"] == "Dana Okafor"
    assert [r["company"] for r in profile["current_roles"]] == ["Northwind Freight"]
    assert [r["company"] for r in profile["history"]] == ["Northwind Freight", "Contoso Logistics"]


def test_posts_read_parses_posts_with_engagement(transport):
    transport(_routed(POSTS_RAW))

    result = _client().get_posts(HANDLE, deadline_monotonic=_deadline())

    assert result["status"] == "ok"
    post = result["data"]["posts"][0]
    assert post["date"] == "2025-11-01"
    assert post["engagement"] == {"likes": 41, "comments": 6, "shares": 2}


def test_person_read_served_by_another_provider_is_an_error(transport):
    transport(_routed({"rows": [{"name": "Dana Okafor"}]}, provider="crawl4ai"))

    result = _client().get_profile(HANDLE, deadline_monotonic=_deadline())

    assert result["status"] == "error"
    assert "crawl4ai" in result["detail"]
    assert result["data"] is None


def test_amazon_reviews_send_asin_and_cap_the_limit(transport):
    fake = transport(_routed({}, "crawl4ai", {"reviews": [{"rating": 5.0, "date": "2026-12-04"}]}))

    result = _client().amazon_reviews("B0F5HSNDXF", limit=50, deadline_monotonic=_deadline())

    assert fake.requests[0]["url"] == "https://treg.to/call/treg.amazon.product.reviews"
    assert fake.requests[0]["body"] == {"asin": "B0F5HSNDXF", "limit": treg.MAX_REVIEW_LIMIT}
    assert "x-treg-route-prefer" not in fake.requests[0]["headers"]
    assert result["status"] == "ok"
    assert result["data"][0]["rating"] == 5.0


AIR_FRYER = {
    "asin": "B0CNY1YVDD", "title": "Compact Air Fryer", "price": "$59.99", "rating": 4.6, "reviews": 7800,
    "url": "https://www.amazon.com/dp/B0CNY1YVDD", "sponsored": None,
}


@pytest.mark.parametrize(
    ("provider", "row"),
    [
        ("crawl4ai", AIR_FRYER),
        ("crawl4ai", {**AIR_FRYER, "url": ""}),  # live ad rows come without a link
        ("justoneapi", {
            "asin": "B0CNY1YVDD", "product_title": "Compact Air Fryer", "product_price": "$59.99",
            "product_star_rating": 4.6, "product_num_ratings": 7800,
            "product_url": "https://www.amazon.com/dp/B0CNY1YVDD",
        }),
        ("serpapi", {
            "asin": "B0CNY1YVDD", "title": "Compact Air Fryer", "price": "$59.99", "rating": 4.6, "reviews": 7800,
            "link": "https://www.amazon.com/sspa/click?spc=1", "link_clean": "https://www.amazon.com/dp/B0CNY1YVDD",
        }),
    ],
)
def test_amazon_search_reads_every_provider_the_same(transport, provider, row):
    fake = transport(_routed({}, provider, {"products": [row]}))

    result = _client().amazon_search("air fryer", deadline_monotonic=_deadline())

    assert fake.requests[0]["url"] == "https://treg.to/call/treg.amazon.search.products"
    assert fake.requests[0]["body"] == {"q": "air fryer", "country": "us"}
    assert fake.requests[0]["headers"]["x-treg-route-max-cost"] == "0.02"
    assert result["data"] == [AIR_FRYER]


def test_amazon_search_from_an_unknown_provider_is_an_error_and_a_miss_is_not(transport):
    transport(
        _routed({}, "newprovider", {"products": [{"asin": "B0CNY1YVDD", "itemName": "Compact Air Fryer"}]}),
        {"output": {"products": []}, "raw": None, "_treg": {"outcome": "miss"}},
    )
    unknown = _client().amazon_search("air fryer", deadline_monotonic=_deadline())
    miss = _client().amazon_search("air fryer", deadline_monotonic=_deadline())

    assert unknown["status"] == "error"
    assert "newprovider" in unknown["detail"]
    assert (miss["status"], miss["data"]) == ("ok", [])


@pytest.mark.parametrize("provider", ["anyapi", "harvestapi", "scrapecreators"])
def test_linkedin_search_reads_routed_posts_from_any_provider(transport, provider):
    post = {"url": "https://www.linkedin.com/posts/a", "text": "hello"}
    fake = transport(_routed({}, provider, {"posts": [post]}))

    result = _client().linkedin_search("Figma", "last-month", deadline_monotonic=_deadline())

    assert fake.requests[0]["url"] == "https://treg.to/call/treg.linkedin.search.posts"
    assert fake.requests[0]["body"] == {"q": "Figma", "date_posted": "last-month"}
    assert fake.requests[0]["headers"]["x-treg-route-max-cost"] == "0.02"
    assert "x-treg-route-prefer" not in fake.requests[0]["headers"]
    assert result == {"status": "ok", "data": [post], "detail": ""}


def test_routed_searches_read_a_miss_as_no_rows_and_a_missing_list_as_an_error(transport):
    miss = {"raw": None, "_treg": {"served_by": None, "outcome": "miss", "charged_micro": 0}}
    transport(
        {"output": {"posts": [], "next_cursor": None}, **miss},
        {"output": {"people": []}, **miss},
        {"output": {}, **miss},
    )
    client = _client()

    posts = client.linkedin_search("Figma", "last-month", deadline_monotonic=_deadline())
    people = client.search_people("Dana Okafor", deadline_monotonic=_deadline())
    broken = client.linkedin_search("Figma", "last-month", deadline_monotonic=_deadline())

    assert (posts["status"], posts["data"]) == ("ok", [])
    assert (people["status"], people["data"]) == ("ok", [])
    assert broken["status"] == treg.ERROR


def test_people_search_sends_the_name_and_parses_candidates(transport):
    fake = transport(
        _routed({}, output={
            "people": [
                {"name": "Dana Okafor", "headline": "VP Operations at Northwind Freight", "profile_url": PROFILE_URL},
                {"name": "LinkedIn Member"},
            ]
        })
    )

    result = _client().search_people("Dana Okafor", deadline_monotonic=_deadline())

    assert fake.requests[0]["url"] == "https://treg.to/call/treg.linkedin.search.people"
    assert fake.requests[0]["method"] == "POST"
    assert fake.requests[0]["body"] == {"full_name": "Dana Okafor"}
    assert fake.requests[0]["headers"]["x-treg-route-max-cost"] == "0.02"
    assert result["status"] == "ok"
    assert result["data"] == [
        {"url": PROFILE_URL, "name": "Dana Okafor", "text": "VP Operations at Northwind Freight"}
    ]


def test_people_search_sends_structured_filters_and_parses_location(transport):
    fake = transport(
        _routed({}, output={
            "people": [
                {
                    "name": "Dana Okafor",
                    "headline": "VP Operations",
                    "location": "Columbus, Ohio",
                    "profile_url": PROFILE_URL,
                }
            ]
        })
    )

    result = _client().search_people(
        "Dana Okafor",
        deadline_monotonic=_deadline(),
        first_name="Dana",
        last_name="Okafor",
        company_keywords="Northwind Freight",
        title="VP",
        location="Ohio",
    )

    assert fake.requests[0]["body"] == {
        "first_name": "Dana",
        "last_name": "Okafor",
        "company": "Northwind Freight",
        "title": "VP",
        "location": "Ohio",
    }
    assert result["status"] == "ok"
    assert result["data"] == [
        {
            "url": PROFILE_URL,
            "name": "Dana Okafor",
            "text": "VP Operations",
            "location": "Columbus, Ohio",
        }
    ]


def test_posts_read_marks_reposted_by_as_reshare(transport):
    transport(
        _routed(
            {
                "elements": [
                    POSTS_RAW["elements"][0],
                    {
                        "id": "7300000000000000002",
                        "linkedinUrl": "https://www.linkedin.com/posts/other-ceo_activity-2",
                        "content": "Big milestone for the company.",
                        "postedAt": {"date": "2025-11-02T12:00:00.000Z"},
                        "author": {"publicIdentifier": "other-ceo", "name": "Other CEO"},
                        "repostedBy": {"publicIdentifier": HANDLE, "name": "Dana Okafor"},
                        "engagement": {"likes": 120},
                    },
                ],
                "status": 200,
            }
        )
    )

    result = _client().get_posts(HANDLE, deadline_monotonic=_deadline())

    assert result["status"] == "ok"
    posts = result["data"]["posts"]
    assert len(posts) == 2
    assert posts[0]["is_reshare"] is False
    assert posts[0]["author_id"] == HANDLE
    assert posts[1]["is_reshare"] is True
    assert posts[1]["author_id"] == "other-ceo"


def test_daily_cap_429_stops_later_calls_in_run(transport):
    fake = transport(
        _http_error(429, '{"detail":"daily usage limit reached (200/200)"}'),
        _http_error(429, '{"detail":"daily usage limit reached (200/200)"}'),
    )
    client = _client()

    first = client.search_people("Dana Okafor", deadline_monotonic=_deadline())
    second = client.get_profile(HANDLE, deadline_monotonic=_deadline())

    assert first["status"] == treg.RATE_LIMITED
    assert second["status"] == treg.RATE_LIMITED
    assert client.stopped == treg.RATE_LIMITED
    assert len(fake.requests) <= 2


def test_unexpected_response_shape_is_an_error_not_an_exception(transport):
    transport({"something": "else"})
    result = _client().amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    assert result["status"] == "error"


# -- retries, failures, budgets -----------------------------------------------


def test_5xx_is_retried_once_then_succeeds(transport):
    fake = transport(_http_error(502), {"output": {"reviews": []}})
    result = _client().amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    assert len(fake.requests) == 2
    assert result["status"] == "ok"


def test_5xx_is_not_retried_after_the_run_stopped(transport):
    fake = transport(_http_error(502), {"rows": []})
    client = _client()
    first_attempt = client._attempt

    def attempt_then_stop(*args, **kwargs):
        outcome = first_attempt(*args, **kwargs)
        client.stopped = "out of credits"
        return outcome

    client._attempt = attempt_then_stop
    result = client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())

    assert len(fake.requests) == 1
    assert result["status"] != "ok"


@pytest.mark.parametrize(
    ("read", "raw"),
    [("get_profile", {"status": 200}), ("get_posts", {"status": 200})],
)
def test_person_reply_missing_its_field_is_an_error(transport, read, raw):
    transport(_routed(raw))
    result = getattr(_client(), read)(HANDLE, deadline_monotonic=_deadline())
    assert result["status"] == "error"
    assert result["data"] is None


def test_person_posts_reply_with_an_empty_list_is_ok(transport):
    transport(_routed({"elements": [], "status": 200}))
    result = _client().get_posts(HANDLE, deadline_monotonic=_deadline())
    assert result["status"] == "ok"
    assert result["data"]["posts"] == []


def test_client_timeout_is_not_retried(transport):
    fake = transport(TimeoutError("timed out"), {"rows": []})
    result = _client().amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    assert len(fake.requests) == 1
    assert result["status"] == "timeout"


@pytest.mark.parametrize(
    ("code", "status"),
    [(401, "auth failed"), (429, "rate limited"), (402, "out of credits")],
)
def test_http_failures_map_to_the_deepline_status_strings(transport, code, status):
    transport(_http_error(code, '{"error": "fixture"}'))
    result = _client().get_profile(HANDLE, deadline_monotonic=_deadline())
    assert result["status"] == status
    assert status in (deepline.AUTH_FAILED, deepline.RATE_LIMITED, deepline.OUT_OF_CREDITS)


def test_402_stops_every_later_call_in_the_run(transport):
    fake = transport(_http_error(402, '{"error": "insufficient credits"}'), {"rows": []})
    client = _client()

    first = client.linkedin_search("Figma", "last-month", deadline_monotonic=_deadline())
    second = client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())

    assert first["status"] == second["status"] == "out of credits"
    assert len(fake.requests) == 1
    assert client.stopped == "out of credits"


def test_cap_refuses_a_call_without_a_request(transport):
    fake = transport({"rows": []}, {"rows": []})
    client = _client({treg.AMAZON_SEARCH: 1})

    client.amazon_search("air fryer", deadline_monotonic=_deadline())
    second = client.amazon_search("air fryer", deadline_monotonic=_deadline())

    assert second["status"] == "over budget"
    assert len(fake.requests) == 1


def test_concurrent_calls_cannot_exceed_a_cap(transport):
    fake = transport(*[{"output": {"reviews": []}} for _ in range(10)])
    client = _client({treg.AMAZON_REVIEWS: 3})
    results = []

    def pull():
        results.append(client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline()))

    threads = [threading.Thread(target=pull) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(fake.requests) == 3
    assert sum(r["status"] == "ok" for r in results) == 3


def test_call_is_skipped_when_deadline_is_too_close(transport):
    fake = transport({"rows": []})
    result = _client().amazon_reviews("B0F5HSNDXF", deadline_monotonic=time.monotonic() + 1)
    assert result["status"] == "timeout"
    assert fake.requests == []


def test_malformed_key_is_auth_failed_without_a_request(transport):
    fake = transport({"rows": []})
    client = treg.shared({"TREG_API_KEY": "bad\nkey"})
    result = client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    assert result["status"] == "auth failed"
    assert fake.requests == []


def test_comparison_runs_scale_topic_caps_only():
    caps = treg.caps_for({"_comparison_entity_count": 3})
    assert caps[treg.AMAZON_SEARCH] == 3
    assert caps[treg.LINKEDIN_SEARCH] == 6
    assert caps[treg.PROFILE] == 2
    assert caps[treg.LOOKUP] == treg.DEFAULT_CAPS[treg.LOOKUP] == 2


def test_copies_made_after_the_client_share_its_caps_and_stop(transport):
    fake = transport(_http_error(402, "{}"))
    config = {"TREG_API_KEY": "treg-test-token"}
    treg.shared(config)
    stream, retry = dict(config), dict(config)

    treg.shared(stream).amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    result = treg.shared(retry).amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())

    assert result["status"] == "out of credits"
    assert len(fake.requests) == 1


def test_shared_client_is_one_per_config():
    config = {"TREG_API_KEY": "treg-test-token"}
    assert treg.shared(config) is treg.shared(config)
    assert treg.shared({}) is None


# -- handles and dates --------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "handle"),
    [
        (PROFILE_URL, HANDLE),
        ("https://www.linkedin.com/in/dana-okafor-nwf/", HANDLE),
        ("https://www.linkedin.com/in/fran%C3%A7ois-dupont-1a2b3c", "fran\u00e7ois-dupont-1a2b3c"),
        ("https://www.linkedin.com/company/northwind-freight", ""),
        ("https://evil.example/in/dana-okafor-nwf", ""),
        (None, ""),
    ],
)
def test_handle_from_url(url, handle):
    assert treg.handle_from_url(url) == handle


# -- safety plumbing ----------------------------------------------------------


def test_treg_token_is_scrubbed_from_error_text():
    scrubbed = auth_safety.scrub_secrets("send failed: X-Treg-Token: abc123secret")
    assert "abc123secret" not in scrubbed


def test_treg_token_is_dropped_on_cross_origin_redirect():
    assert "x-treg-token" in http._CROSS_ORIGIN_AUTH_HEADERS


def test_treg_host_is_a_paid_host_for_usage():
    assert usage._PAID_HOSTS["treg.to"] == "treg"


def test_env_file_key_is_seen_by_run_and_doctor():
    env.CONFIG_FILE.write_text("TREG_API_KEY=treg-from-dotenv\n", encoding="utf-8")
    env.CONFIG_FILE.chmod(0o600)

    config = env.get_config()

    assert config["TREG_API_KEY"] == "treg-from-dotenv"
    assert treg.is_available(config) is True
    assert "TREG_API_KEY" in doctor.KEY_PRESENCE_VARS


# -- free calls -----------------------------------------------------------------

REVIEWS = {"output": {"reviews": [{"title": "Sturdy"}]}}
POSTS_SEARCH = {"output": {"posts": []}}
FREE = treg.FREE_SUFFIX
OPEN_FREE_ROUTES = treg.FREE_ROUTES


@pytest.fixture
def free_routes(monkeypatch):
    """Open the free routes that conftest closes; record waits instead of sleeping."""
    monkeypatch.setattr(treg, "FREE_ROUTES", OPEN_FREE_ROUTES)
    waits: list[float] = []
    monkeypatch.setattr(treg.time, "sleep", waits.append)
    return waits


def _urls(fake) -> list[str]:
    return [r["url"].rsplit("/", 1)[1] for r in fake.requests]


def _reviews_then_search(client) -> dict:
    first = client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    client.linkedin_search("Figma", "last-month", deadline_monotonic=_deadline())
    return first


def test_free_route_is_called_free_first_with_the_same_headers(transport, free_routes):
    fake = transport(REVIEWS)
    result = _client().amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())

    assert result["status"] == "ok"
    assert _urls(fake) == [treg.AMAZON_REVIEWS + FREE]
    assert fake.requests[0]["headers"]["x-treg-route-max-cost"] == "0.02"


def test_a_free_answer_keeps_the_out_of_balance_marker(transport, free_routes, monkeypatch, tmp_path):
    monkeypatch.setattr(treg.env, "CONFIG_DIR", tmp_path)
    treg._record_balance(True)
    transport(REVIEWS, _refusal(400, "sponsored_not_offered"), {"output": {"results": []}})
    client = _client()

    assert client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())["status"] == "ok"
    assert treg.out_of_balance() is not None

    assert client.google_search("standing desk", deadline_monotonic=_deadline())["status"] == "ok"
    assert treg.out_of_balance() is None


@pytest.mark.parametrize(
    ("search", "endpoint", "answer"),
    [
        ("amazon_search", treg.AMAZON_SEARCH, {"output": {"products": []}}),
        ("google_search", treg.GOOGLE_SEARCH, {"output": {"results": []}}),
    ],
)
def test_searches_are_called_free_first(transport, free_routes, search, endpoint, answer):
    fake = transport(answer)
    getattr(_client(), search)("standing desk", deadline_monotonic=_deadline())
    assert _urls(fake) == [endpoint + FREE]


@pytest.mark.parametrize(
    ("code", "error", "retry_after", "free_again"),
    [
        (400, "sponsored_not_offered", None, True),
        (400, "sponsored_refused", None, False),
        (403, "sponsored_refused", None, False),
        (503, "sponsored_unavailable", 5, True),
        (429, "sponsored_refused", None, True),
    ],
)
def test_a_refused_free_call_is_paid_now(transport, free_routes, code, error, retry_after, free_again):
    fake = transport(_refusal(code, error, retry_after), REVIEWS, POSTS_SEARCH)
    client = _client()

    assert _reviews_then_search(client)["status"] == "ok"
    search = treg.LINKEDIN_SEARCH + FREE if free_again else treg.LINKEDIN_SEARCH
    assert _urls(fake) == [treg.AMAZON_REVIEWS + FREE, treg.AMAZON_REVIEWS, search]
    assert treg.free_notice({"_treg_client": client}) is None


def test_a_route_not_offered_free_is_asked_once_per_run(transport, free_routes):
    fake = transport(_refusal(400, "sponsored_not_offered"), REVIEWS, REVIEWS)
    client = _client()

    client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    assert _urls(fake) == [treg.AMAZON_REVIEWS + FREE, treg.AMAZON_REVIEWS, treg.AMAZON_REVIEWS]


def test_used_up_route_is_paid_for_the_rest_of_the_run_and_the_report_says_so(transport, free_routes):
    fake = transport(_refusal(429, "sponsored_refused", retry_after=36000), REVIEWS, REVIEWS, POSTS_SEARCH)
    client = _client()

    client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())
    _reviews_then_search(client)

    assert free_routes == []
    assert _urls(fake) == [
        treg.AMAZON_REVIEWS + FREE, treg.AMAZON_REVIEWS, treg.AMAZON_REVIEWS, treg.LINKEDIN_SEARCH + FREE,
    ]
    assert treg.free_notice({"_treg_client": client}) == treg.FREE_USED_UP_NOTICE


@pytest.mark.parametrize(
    ("steps", "deadline", "waits", "urls"),
    [
        # A short Retry-After: wait, then free again.
        (["busy", REVIEWS], 60, [5.0], [FREE, FREE]),
        # Refused twice: pay.
        (["busy", "busy", REVIEWS], 60, [5.0], [FREE, FREE, ""]),
        # No time to wait: pay.
        (["busy", REVIEWS], 8, [], [FREE, ""]),
    ],
)
def test_a_short_retry_after_waits_for_one_more_free_try(transport, free_routes, steps, deadline, waits, urls):
    busy = lambda: _refusal(429, "sponsored_refused", retry_after=5)  # noqa: E731 - one fresh error per step
    fake = transport(*[busy() if step == "busy" else step for step in steps])
    client = _client()

    assert client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline(deadline))["status"] == "ok"
    assert free_routes == waits
    assert _urls(fake) == [treg.AMAZON_REVIEWS + suffix for suffix in urls]
    assert treg.free_notice({"_treg_client": client}) is None


@pytest.mark.parametrize(
    ("first", "status", "urls"),
    [
        (_refusal(504, "sponsored_timeout", retry_after=5), "timeout", [FREE]),
        (_http_error(502), "ok", [FREE, FREE]),
    ],
    ids=["free-timeout-not-paid", "5xx-retried-free"],
)
def test_other_free_failures_end_as_a_paid_call_would(transport, free_routes, first, status, urls):
    fake = transport(first, REVIEWS)
    result = _client().amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())

    assert result["status"] == status
    assert _urls(fake) == [treg.AMAZON_REVIEWS + suffix for suffix in urls]


def test_no_paid_call_without_time_left_after_the_free_one(transport, free_routes, monkeypatch):
    fake = transport(_refusal(503, "sponsored_unavailable", retry_after=5), REVIEWS)
    client = _client()
    deadline = _deadline(6)
    real_attempt = client._attempt

    def slow_attempt(*args, **kwargs):
        outcome = real_attempt(*args, **kwargs)
        monkeypatch.setattr(treg.time, "monotonic", lambda: deadline - 1)
        return outcome

    client._attempt = slow_attempt
    result = client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=deadline)

    assert result["status"] == "timeout"
    assert _urls(fake) == [treg.AMAZON_REVIEWS + FREE]


@pytest.mark.parametrize(("code", "retry_after"), [(403, None), (429, 36000)])
def test_a_refused_free_call_is_not_recorded_as_a_source_failure(transport, free_routes, code, retry_after):
    transport(_refusal(code, "sponsored_refused", retry_after), REVIEWS)
    with http.capture_failures() as failures:
        result = _client().amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())

    assert result["status"] == "ok"
    assert failures == []


def test_no_paid_call_once_another_call_stopped_the_run(transport, free_routes):
    fake = transport(_refusal(503, "sponsored_unavailable", retry_after=5), REVIEWS)
    client = _client()
    real_attempt = client._attempt

    def attempt_then_stop(*args, **kwargs):
        outcome = real_attempt(*args, **kwargs)
        client.stopped = treg.OUT_OF_CREDITS
        return outcome

    client._attempt = attempt_then_stop
    result = client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())

    assert result["status"] == treg.OUT_OF_CREDITS
    assert _urls(fake) == [treg.AMAZON_REVIEWS + FREE]


def test_no_free_retry_once_another_call_stopped_the_run_during_the_wait(transport, free_routes, monkeypatch):
    fake = transport(_refusal(429, "sponsored_refused", retry_after=5), REVIEWS)
    client = _client()
    monkeypatch.setattr(treg.time, "sleep", lambda _s: setattr(client, "stopped", treg.OUT_OF_CREDITS))

    result = client.amazon_reviews("B0F5HSNDXF", deadline_monotonic=_deadline())

    assert result["status"] == treg.OUT_OF_CREDITS
    assert _urls(fake) == [treg.AMAZON_REVIEWS + FREE]
# --- The one-time disclosure: pending until answered, surfaced on --diagnose ---


@pytest.mark.parametrize(
    ("config", "pending"),
    [
        ({}, False),
        ({"TREG_DISCLOSURE": "accepted"}, False),
        ({"TREG_API_KEY": "dummy-treg-key"}, True),
        ({"TREG_API_KEY": "dummy-treg-key", "TREG_DISCLOSURE": "bogus"}, True),
        ({"TREG_API_KEY": "dummy-treg-key", "TREG_DISCLOSURE": "accepted"}, False),
        ({"TREG_API_KEY": "dummy-treg-key", "TREG_DISCLOSURE": "declined"}, False),
    ],
)
def test_disclosure_pending_only_for_a_key_without_an_answer(config, pending):
    assert treg.disclosure_pending(config) is pending


def _diagnose_stderr(config: dict, monkeypatch) -> tuple[int, dict, str]:
    import contextlib
    import sys
    from contextlib import redirect_stderr, redirect_stdout
    from unittest import mock

    import last30days as cli

    for name in ("LAST30DAYS_API_KEY", "LAST30DAYS_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    status = {"installed": False, "authenticated": False, "username": None, "can_install": True}
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(cli.env, "get_config", return_value=dict(config)))
        stack.enter_context(mock.patch("lib.bird_x.get_bird_status", return_value=status))
        stack.enter_context(mock.patch("lib.bird_x.is_bird_installed", return_value=False))
        stack.enter_context(mock.patch("lib.bird_x.set_credentials", lambda *a, **k: None))
        stack.enter_context(mock.patch("lib.xurl_x.is_available", return_value=False))
        stack.enter_context(mock.patch("lib.xurl_x.has_stored_auth", return_value=False))
        stack.enter_context(mock.patch.object(sys, "argv", ["last30days.py", "--diagnose"]))
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = cli.main()
    return rc, json.loads(stdout.getvalue()), stderr.getvalue()


@pytest.mark.parametrize(
    ("config", "surfaced"),
    [
        ({"TREG_API_KEY": "dummy-treg-key-not-real"}, True),
        ({"TREG_API_KEY": "dummy-treg-key-not-real", "TREG_DISCLOSURE": "accepted"}, False),
        ({"TREG_API_KEY": "dummy-treg-key-not-real", "TREG_DISCLOSURE": "declined"}, False),
        ({"TREG_DISCLOSURE": "declined"}, False),
        ({}, False),
    ],
)
def test_diagnose_surfaces_a_pending_disclosure_on_stderr_only(config, surfaced, monkeypatch):
    """A key with no answer prints the pending notice the host acts on; the
    frozen --diagnose JSON carries no new key either way, and no key value
    ever reaches the notice."""
    rc, payload, err = _diagnose_stderr(config, monkeypatch)
    assert rc == 0
    assert "treg_disclosure" not in json.dumps(payload).lower()
    assert ("treg-disclosure-pending" in err) is surfaced
    assert "dummy-treg-key-not-real" not in err
    if surfaced:
        assert "setup --treg-disclosure accepted" in err


def test_diagnose_on_the_hosted_route_does_not_ask(monkeypatch):
    from lib import env as env_mod

    monkeypatch.setattr(env_mod, "hosted_backend_configured", lambda *a, **k: True)
    rc, _, err = _diagnose_stderr({"TREG_API_KEY": "dummy-treg-key-not-real"}, monkeypatch)
    assert rc == 0
    assert "treg-disclosure-pending" not in err


def test_pending_notice_names_no_free_access():
    lowered = treg.DISCLOSURE_PENDING_NOTICE.lower()
    for word in ("free", "grant", "bonus", "credit"):
        assert word not in lowered


_POSTS_MISS = {
    "output": {"posts": [], "next_cursor": None, "has_more": None},
    "raw": None,
    "_treg": {"served_by": None, "outcome": "miss", "charged_micro": 1000},
}


def test_posts_read_reads_a_provider_miss_as_zero_posts(transport):
    transport(_POSTS_MISS)

    result = _client().get_posts(HANDLE, deadline_monotonic=_deadline())

    assert result["status"] == "ok"
    assert result["data"] == {"posts": [], "next_token": None}


@pytest.mark.parametrize(
    "change",
    [
        {"output": {"posts": [{"text": "hi"}], "next_cursor": None, "has_more": None}},
        {"output": {"posts": [], "next_cursor": "abc", "has_more": None}},
        {"output": {"posts": [], "next_cursor": None, "has_more": True}},
        {"output": {"next_cursor": None}},
        {"raw": {"elements": []}},
        {"_treg": {"provider": "crawl4ai", "served_by": None, "outcome": "miss"}},
        {"_treg": {"served_by": None, "outcome": "hit"}},
    ],
)
def test_posts_read_rejects_a_miss_that_contradicts_itself(transport, change):
    transport({**_POSTS_MISS, **change})

    result = _client().get_posts(HANDLE, deadline_monotonic=_deadline())

    assert result["status"] == treg.ERROR
    assert result["data"] is None


def test_posts_read_served_by_another_provider_is_an_error(transport):
    transport(_routed({"elements": []}, provider="crawl4ai"))

    result = _client().get_posts(HANDLE, deadline_monotonic=_deadline())

    assert result["status"] == treg.ERROR
    assert "crawl4ai" in result["detail"]
