"""treg client: one key for Amazon reviews, LinkedIn search, and person reads.

treg (https://treg.to) is an API gateway. Every call is

    POST https://treg.to/call/<endpoint-id>
    X-Treg-Token: <key>
    {json body}

Routed ``treg.*`` endpoints answer ``{output, raw, _treg}`` and accept
``X-Treg-Route-*`` headers. Direct provider endpoints (``crawl4ai.*``,
``anyapi.*``, ``harvestapi.*``) answer the provider's own payload at the top
level, at a fixed price, and take no route headers.

Every call is paid, so one ``TregClient`` is shared by the whole run (see
``shared``): its per-endpoint caps, call counts and stop flag sit behind a
lock, because Amazon review pulls run in a thread pool and comparison peers
run in parallel. A 402 stops every later call in the run. Failures come back
as named status strings (the same values ``deepline`` uses), never as
exceptions.

Retries: only a 5xx is retried. A client-side timeout is not, because the
provider may already have billed the call and treg documents no idempotency
key.

Privacy: the client never logs a body, a handle or a query, and person-name
lookups are marked sensitive so the shared HTTP layer keeps them out of its
diagnostics and fixture capture.
"""

from __future__ import annotations

import datetime
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import unquote, urlsplit

from . import auth_safety, deepline, health, http, log

API_BASE = "https://treg.to/call"
KEY_VAR = "TREG_API_KEY"

# Endpoints. Amazon search calls the crawl4ai provider directly so one
# provider shape needs one mapper; the routed id would waterfall to
# providers with different row shapes.
AMAZON_SEARCH = "crawl4ai.amazon.search.products"
AMAZON_REVIEWS = "crawl4ai.amazon.product.reviews"
LINKEDIN_SEARCH = "anyapi.linkedin.search.posts"
PROFILE = "treg.linkedin.user.profile"
POSTS = "treg.linkedin.user.posts"
LOOKUP = "harvestapi.linkedin.profile.search"

# The provider whose payload the person-read parsers understand. treg's
# Route-Prefer header is a preference, not a pin, so answers from any other
# provider are refused rather than parsed into an empty profile.
PERSON_PROVIDER = "harvestapi"

# Route headers for the routed person reads.
_PERSON_ROUTE_HEADERS = {
    "X-Treg-Route-Prefer": PERSON_PROVIDER,
    "X-Treg-Route-Max-Cost": "0.02",
}

# Per-run paid-call caps. The topic-search caps scale with the number of
# comparison entities, because those sources run once per comparison peer.
DEFAULT_CAPS: Dict[str, int] = {
    AMAZON_SEARCH: 1,
    AMAZON_REVIEWS: 5,
    LINKEDIN_SEARCH: 2,
    POSTS: 2,
    PROFILE: 2,
    LOOKUP: 2,
}
_PER_ENTITY = frozenset({AMAZON_SEARCH, AMAZON_REVIEWS, LINKEDIN_SEARCH, POSTS})

# The reviews tool takes ``limit`` up to 100 at one fixed price; 50 answers in
# about 3s live and matches what the Bright Data lane pulled per product.
MAX_REVIEW_LIMIT = 50

ATTEMPT_TIMEOUT_SECONDS = 30.0
MIN_ATTEMPT_SECONDS = 5.0

OK = deepline.OK
AUTH_FAILED = deepline.AUTH_FAILED
OUT_OF_CREDITS = deepline.OUT_OF_CREDITS
RATE_LIMITED = deepline.RATE_LIMITED
TIMEOUT = deepline.TIMEOUT
ERROR = deepline.ERROR
OVER_BUDGET = deepline.OVER_BUDGET

_CLIENT_KEY = "_treg_client"
_SHARED_LOCK = threading.Lock()

_HANDLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_%.]{1,99}$")


def _log(msg: str) -> None:
    log.source_log("treg", msg, tty_only=False)


def _key(config: Dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    return auth_safety.normalize_header_token(config.get(KEY_VAR))


def is_available(config: Dict[str, Any]) -> bool:
    """The single availability check shared by the run and doctor."""
    return bool(str(config.get(KEY_VAR) or "").strip())


def caps_for(config: Dict[str, Any]) -> Dict[str, int]:
    entities = max(1, int(config.get("_comparison_entity_count") or 1))
    return {
        endpoint: cap * entities if endpoint in _PER_ENTITY else cap
        for endpoint, cap in DEFAULT_CAPS.items()
    }


def shared(config: Dict[str, Any]) -> Optional["TregClient"]:
    """The run's one client, created on first use and kept on ``config``.

    Returns None when no key is configured.
    """
    if not is_available(config):
        return None
    with _SHARED_LOCK:
        client = config.get(_CLIENT_KEY)
        if not isinstance(client, TregClient):
            token, error = _key(config)
            client = TregClient(token or "", caps_for(config), key_error=error)
            config[_CLIENT_KEY] = client
        return client


def handle_from_url(url: Any) -> str:
    """The profile slug from a LinkedIn ``/in/<slug>`` URL, or "".

    Only a URL that passes the LinkedIn profile URL check yields a handle,
    so an unvalidated URL never reaches treg.
    """
    from . import linkedin

    if not isinstance(url, str) or not linkedin._is_valid_linkedin_profile_url(url):
        return ""
    parts = [p for p in urlsplit(url.strip()).path.split("/") if p]
    if len(parts) < 2 or parts[0].lower() != "in":
        return ""
    if not _HANDLE_RE.match(parts[1]):
        return ""
    return unquote(parts[1])


def _result(status: str, data: Any = None, detail: str = "") -> Dict[str, Any]:
    return {"status": status, "data": data, "detail": detail}


def _served_by(response: Dict[str, Any]) -> str:
    meta = response.get("_treg") if isinstance(response.get("_treg"), dict) else {}
    return str(meta.get("provider") or "")


def _wrap_raw(response: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A routed person read's harvestapi payload, shaped for the Deepline parsers.

    ``deepline._payload_data`` reads ``result.data`` and refuses treg's raw
    top-level ``status: 200``, so the raw payload is wrapped rather than
    passed as is.
    """
    if _served_by(response) != PERSON_PROVIDER:
        return None
    raw = response.get("raw")
    if not isinstance(raw, dict):
        return None
    return {"result": {"data": raw}}


class TregClient:
    """One run's treg access: budget, stop rule, and call log.

    ``events`` lists ``{"endpoint", "status"}`` per call outcome, plus
    ``charged_micro`` when treg reported a charge. No inputs are recorded.
    """

    def __init__(
        self,
        api_key: str,
        caps: Optional[Dict[str, int]] = None,
        *,
        key_error: Optional[str] = None,
    ):
        self.api_key = api_key
        self.key_error = key_error
        self.caps = dict(DEFAULT_CAPS if caps is None else caps)
        self._calls: Dict[str, int] = {}
        self._lock = threading.Lock()
        self.stopped: Optional[str] = None
        self.events: List[Dict[str, Any]] = []

    def calls_made(self, endpoint: str) -> int:
        with self._lock:
            return self._calls.get(endpoint, 0)

    # -- Amazon ---------------------------------------------------------

    def amazon_search(self, keyword: str, *, deadline_monotonic: Optional[float]) -> Dict[str, Any]:
        """Search amazon.com products. ``data`` is the provider row list."""
        return self.call(
            AMAZON_SEARCH, {"keywords": keyword, "country": "us"}, deadline_monotonic=deadline_monotonic,
            extract=_rows,
        )

    def amazon_reviews(
        self, asin: str, *, limit: int = MAX_REVIEW_LIMIT, deadline_monotonic: Optional[float],
    ) -> Dict[str, Any]:
        """Recent reviews of one amazon.com product. ``data`` is the row list."""
        body = {"product": asin, "limit": max(1, min(int(limit), MAX_REVIEW_LIMIT))}
        return self.call(
            AMAZON_REVIEWS, body, deadline_monotonic=deadline_monotonic,
            extract=_rows,
        )

    # -- LinkedIn -------------------------------------------------------

    def linkedin_search(
        self, query: str, date_posted: str, *, deadline_monotonic: Optional[float],
    ) -> Dict[str, Any]:
        """LinkedIn post search. ``data`` is the provider post list."""
        return self.call(
            LINKEDIN_SEARCH, {"query": query, "datePosted": date_posted},
            deadline_monotonic=deadline_monotonic, extract=_linkedin_posts,
        )

    def get_profile(self, handle: str, *, deadline_monotonic: Optional[float]) -> Dict[str, Any]:
        """Read a profile. ``data`` is ``deepline.parse_profile`` output."""
        return self.call(
            PROFILE, {"linkedin_handle": handle}, deadline_monotonic=deadline_monotonic,
            headers=_PERSON_ROUTE_HEADERS, extract=_person(deepline.parse_profile, "element", dict),
        )

    def get_posts(self, handle: str, *, deadline_monotonic: Optional[float]) -> Dict[str, Any]:
        """Read a profile's recent posts. ``data`` is ``deepline.parse_posts`` output."""
        return self.call(
            POSTS, {"linkedin_handle": handle}, deadline_monotonic=deadline_monotonic,
            headers=_PERSON_ROUTE_HEADERS, extract=_person(deepline.parse_posts, "elements", list),
        )

    def search_people(
        self,
        full_name: str = "",
        *,
        deadline_monotonic: Optional[float],
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        company_keywords: Optional[str] = None,
        current_company: Optional[str] = None,
        title: Optional[str] = None,
        location: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Profiles matching a name and optional HarvestAPI filters.

        ``data`` is a list of ``{"url", "name", "text"}`` candidates (with
        optional ``"location"`` from ``location.linkedinText``). When
        ``first_name`` and ``last_name`` are supplied they are sent as
        ``firstName``/``lastName`` query params; otherwise ``search`` is sent.
        ``company_keywords`` filters by keywords in company name
        (``keywordsCompany``); ``current_company`` takes a LinkedIn company ID
        or company URL (``currentCompany``).
        """
        # GET with query parameters only: treg rejects a POST, or any
        # request body, on this endpoint with HTTP 400.
        params: Dict[str, Any] = {"page": 1}
        if first_name and first_name.strip() and last_name and last_name.strip():
            params["firstName"] = first_name.strip()
            params["lastName"] = last_name.strip()
        elif full_name and full_name.strip():
            params["search"] = full_name.strip()
        if company_keywords and company_keywords.strip():
            params["keywordsCompany"] = company_keywords.strip()
        if current_company and current_company.strip():
            params["currentCompany"] = current_company.strip()
        if title and title.strip():
            params["title"] = title.strip()
        if location and location.strip():
            params["location"] = location.strip()
        return self.call(
            LOOKUP, None, params=params,
            deadline_monotonic=deadline_monotonic, sensitive=True, extract=_people,
            method="GET",
        )

    # -- transport ------------------------------------------------------

    def _claim(self, endpoint: str) -> Optional[Dict[str, Any]]:
        """Reserve one call, or the result that refuses it."""
        with self._lock:
            if self.stopped:
                return _result(self.stopped, detail="treg stopped for this run")
            if self._calls.get(endpoint, 0) >= self.caps.get(endpoint, 0):
                return _result(OVER_BUDGET, detail="per-run call cap reached")
            self._calls[endpoint] = self._calls.get(endpoint, 0) + 1
        return None

    def _finish(self, endpoint: str, result: Dict[str, Any], started: float, charged: Any = None) -> Dict[str, Any]:
        event: Dict[str, Any] = {"endpoint": endpoint, "status": result["status"]}
        if isinstance(charged, int):
            event["charged_micro"] = charged
        with self._lock:
            self.events.append(event)
        _log(f"{endpoint}: {result['status']} ({time.monotonic() - started:.1f}s)")
        return result

    def call(
        self,
        endpoint: str,
        body: Optional[Dict[str, Any]],
        *,
        deadline_monotonic: Optional[float],
        extract: Callable[[Dict[str, Any]], Any],
        headers: Optional[Dict[str, str]] = None,
        params: Optional[Dict[str, Any]] = None,
        sensitive: bool = False,
        method: str = "POST",
    ) -> Dict[str, Any]:
        started = time.monotonic()
        if self.key_error or not self.api_key:
            return self._finish(endpoint, _result(AUTH_FAILED, detail="invalid TREG_API_KEY format"), started)
        if not _time_for_attempt(deadline_monotonic):
            return self._finish(endpoint, _result(TIMEOUT, detail="not enough time left to start"), started)
        refused = self._claim(endpoint)
        if refused is not None:
            return self._finish(endpoint, refused, started)

        request_headers = {"X-Treg-Token": self.api_key}
        if method != "GET":
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        url = f"{API_BASE}/{endpoint}"

        outcome: Dict[str, Any] = _result(ERROR)
        for attempt in range(2):
            if attempt and (self.stopped or not _time_for_attempt(deadline_monotonic)):
                break
            outcome, retry = self._attempt(
                url, body, params, request_headers, deadline_monotonic, sensitive, method,
            )
            if not retry:
                break
        if outcome["status"] != OK:
            return self._finish(endpoint, outcome, started)

        response = outcome["data"]
        charged = None
        if isinstance(response, dict) and isinstance(response.get("_treg"), dict):
            charged = response["_treg"].get("charged_micro")
        data = extract(response) if isinstance(response, dict) else None
        if data is None:
            served = _served_by(response) if isinstance(response, dict) else ""
            detail = f"unexpected response from {served}" if served else "unexpected response shape"
            return self._finish(endpoint, _result(ERROR, detail=detail), started, charged)
        return self._finish(endpoint, _result(OK, data), started, charged)

    def _attempt(self, url, body, params, headers, deadline_monotonic, sensitive, method="POST"):
        attempt_deadline = time.monotonic() + ATTEMPT_TIMEOUT_SECONDS
        if deadline_monotonic is not None:
            attempt_deadline = min(attempt_deadline, deadline_monotonic)
        try:
            response = http.request(
                method,
                url,
                headers=dict(headers),
                json_data=None if method == "GET" else (body if body is not None else {}),
                params=params,
                timeout=ATTEMPT_TIMEOUT_SECONDS,
                retries=1,
                max_429_retries=1,
                deadline_monotonic=attempt_deadline,
                sensitive_url=sensitive,
            )
        except http.HTTPError as exc:
            return self._failure(exc)
        except Exception as exc:  # noqa: BLE001 - a transport failure is a status, never a raise
            detail = auth_safety.scrub_secrets(f"{type(exc).__name__}: {exc}", [self.api_key])
            return _result(ERROR, detail=detail), False
        return _result(OK, response), False

    def _failure(self, exc: "http.HTTPError"):
        code = exc.status_code
        state = exc.outcome_state
        detail = auth_safety.scrub_secrets(f"HTTP {code}" if code else str(state or ""), [self.api_key])
        if state == health.PAYMENT_REQUIRED or code == 402:
            with self._lock:
                self.stopped = OUT_OF_CREDITS
            return _result(OUT_OF_CREDITS, detail=detail), False
        if state == health.AUTH_FAILED:
            return _result(AUTH_FAILED, detail=detail), False
        if state == health.RATE_LIMITED:
            body_text = str(getattr(exc, "body", "") or "").lower()
            if "daily_cap_reached" in body_text or "daily usage limit" in body_text:
                with self._lock:
                    self.stopped = RATE_LIMITED
            return _result(RATE_LIMITED, detail=detail), False
        if state == health.TIMEOUT:
            return _result(TIMEOUT, detail=detail), False
        if code is not None and 500 <= code < 600:
            return _result(ERROR, detail=detail), True
        return _result(ERROR, detail=detail), False


def _time_for_attempt(deadline_monotonic: Optional[float]) -> bool:
    if deadline_monotonic is None:
        return True
    return deadline_monotonic - time.monotonic() >= MIN_ATTEMPT_SECONDS


# -- response extraction ------------------------------------------------------


def _rows(response: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """Provider rows at top-level ``rows`` (crawl4ai) or ``data.rows``."""
    rows = response.get("rows")
    if rows is None and isinstance(response.get("data"), dict):
        rows = response["data"].get("rows")
    if not isinstance(rows, list):
        return None
    return [row for row in rows if isinstance(row, dict)]


def _linkedin_posts(response: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """anyapi post rows at ``output.data.posts``."""
    output = response.get("output")
    data = output.get("data") if isinstance(output, dict) else None
    posts = data.get("posts") if isinstance(data, dict) else None
    if posts is None and isinstance(data, dict):
        return []
    if not isinstance(posts, list):
        return None
    return [post for post in posts if isinstance(post, dict)]


def _person(parse: Callable[[Dict[str, Any]], Dict[str, Any]], field: str, kind: type):
    """Extract a person read, refusing a reply whose ``field`` is missing.

    A missing field would parse as an empty profile or no posts and read as
    success; an explicit empty posts list is still a real answer.
    """
    def extract(response: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        wrapped = _wrap_raw(response)
        if wrapped is None or not isinstance(wrapped["result"]["data"].get(field), kind):
            return None
        return parse(wrapped)
    return extract


def _people(response: Dict[str, Any]) -> Optional[List[Dict[str, str]]]:
    elements = response.get("elements")
    if not isinstance(elements, list):
        return None
    people: List[Dict[str, str]] = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        url = str(element.get("linkedinUrl") or "")
        if not url:
            continue
        name = " ".join(
            str(element.get(k) or "").strip() for k in ("firstName", "lastName")
        ).strip() or str(element.get("name") or "")
        position = element.get("currentPosition")
        position_text = ""
        if isinstance(position, list):
            position_text = " ".join(
                str(p.get("companyName") or "") for p in position if isinstance(p, dict)
            )
        # The live search row carries the title as one string instead
        # ("Principal Product Manager at Wasabi").
        if not position_text and isinstance(element.get("position"), str):
            position_text = element["position"].strip()
        text = " ".join(t for t in (str(element.get("headline") or ""), position_text) if t)
        entry: Dict[str, str] = {"url": url, "name": name, "text": text}
        loc = element.get("location")
        if isinstance(loc, dict):
            loc_text = str(loc.get("linkedinText") or "").strip()
            if loc_text:
                entry["location"] = loc_text
        people.append(entry)
    return people


def iso_date_from_epoch(value: Any) -> str:
    """``YYYY-MM-DD`` (UTC) from epoch seconds or milliseconds, else ""."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    seconds = float(value) / 1000.0 if value > 1e11 else float(value)
    try:
        return datetime.datetime.fromtimestamp(seconds, tz=datetime.timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""
