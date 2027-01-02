"""treg client: one key for Amazon reviews, LinkedIn search, and person reads.

treg (https://treg.to) is an API gateway. Every call is

    POST https://treg.to/call/<endpoint-id>
    X-Treg-Token: <key>
    {json body}

Routed ``treg.*`` endpoints pick the provider, answer ``{output, raw, _treg}``
and accept ``X-Treg-Route-*`` headers. The LinkedIn searches and the Amazon
reviews answer the same row keys whichever provider served them; the
Amazon search answers each provider's own (see ``_PRODUCT_FIELDS``).

Calls are paid from the treg balance, so one ``TregClient`` is shared by the
whole run (see ``shared``): its per-endpoint caps, call counts and stop flag
sit behind a lock, because Amazon review pulls run in a thread pool and
comparison peers run in parallel. A 402 stops every later call in the run.
Failures come back as named status strings (the same values ``deepline``
uses), never as exceptions.

Free calls: treg serves ``FREE_ROUTES`` free up to a daily limit. Calls go to
``<route>:free`` first and are paid only when treg refuses the free call (see
``TregClient._call_free``). A route treg does not offer free costs one extra
round trip per run.

Retries: only a 5xx is retried. A client-side timeout is not, because the
provider may already have billed the call and treg documents no idempotency
key.

Privacy: the client never logs a body, a handle or a query, and person-name
lookups are marked sensitive so the shared HTTP layer keeps them out of its
diagnostics and fixture capture.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import unquote, urlsplit

import json
from datetime import datetime, timezone

from . import auth_safety, deepline, env, health, http, log, private_files

API_BASE = "https://treg.to/call"
KEY_VAR = "TREG_API_KEY"
DISCLOSURE_VAR = "TREG_DISCLOSURE"
DISCLOSURE_ACCEPTED = "accepted"
DISCLOSURE_DECLINED = "declined"
BALANCE_FILENAME = "treg-balance.json"

AMAZON_SEARCH = "treg.amazon.search.products"
AMAZON_REVIEWS = "treg.amazon.product.reviews"
LINKEDIN_SEARCH = "treg.linkedin.search.posts"
PROFILE = "treg.linkedin.user.profile"
POSTS = "treg.linkedin.user.posts"
LOOKUP = "treg.linkedin.search.people"
GOOGLE_SEARCH = "treg.google.serp.organic"

# The provider whose payload the person-read parsers understand. treg's
# Route-Prefer header is a preference, not a pin, so answers from any other
# provider are refused rather than parsed into an empty profile.
PERSON_PROVIDER = "harvestapi"

FREE_ROUTES = frozenset({AMAZON_SEARCH, AMAZON_REVIEWS, LINKEDIN_SEARCH, POSTS, PROFILE, LOOKUP, GOOGLE_SEARCH})
FREE_SUFFIX = ":free"
FREE_RETRY_MAX_WAIT_SECONDS = 10.0
_FREE_REFUSED = "free refused"
FREE_USED_UP_NOTICE = (
    "Today's free treg calls for last30days are used up; later treg calls in this run use your "
    "treg balance."
)

_ROUTE_HEADERS = {"X-Treg-Route-Max-Cost": "0.02"}
_PERSON_ROUTE_HEADERS = {**_ROUTE_HEADERS, "X-Treg-Route-Prefer": PERSON_PROVIDER}

DEFAULT_CAPS: Dict[str, int] = {
    AMAZON_SEARCH: 1,
    AMAZON_REVIEWS: 5,
    LINKEDIN_SEARCH: 2,
    POSTS: 2,
    PROFILE: 2,
    LOOKUP: 2,
    GOOGLE_SEARCH: 2,
}
_PER_ENTITY = frozenset({AMAZON_SEARCH, AMAZON_REVIEWS, LINKEDIN_SEARCH, POSTS})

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


def disclosure(config: Dict[str, Any]) -> str:
    """The saved disclosure answer: "accepted", "declined", or "" (not yet asked).

    Any other value reads as not yet asked, so a typo never turns defaults on.
    """
    value = str(config.get(DISCLOSURE_VAR) or "").strip().lower()
    return value if value in (DISCLOSURE_ACCEPTED, DISCLOSURE_DECLINED) else ""


def is_accepted(config: Dict[str, Any]) -> bool:
    """A treg key with the disclosure accepted: LinkedIn runs by default and
    person runs read through treg without a LinkedIn opt-in. Without it the
    key keeps v4.10.0 behavior (every lane opt-in)."""
    return is_available(config) and disclosure(config) == DISCLOSURE_ACCEPTED


def disclosure_pending(config: Dict[str, Any]) -> bool:
    """A treg key whose one-time disclosure has not been answered yet."""
    return is_available(config) and not disclosure(config)


DISCLOSURE_PENDING_NOTICE = (
    "[last30days] treg-disclosure-pending: a TREG_API_KEY is set but the one-time "
    "treg question is unanswered, so LinkedIn and Amazon stay opt-in. Ask its "
    "existing-key question (setup-wizard.md, \"treg offer\") and record the answer with "
    "`setup --treg-disclosure accepted` or `declined`."
)


def _balance_path():
    return env.CONFIG_DIR / BALANCE_FILENAME if env.CONFIG_DIR is not None else None


def out_of_balance() -> Optional[str]:
    """When the last treg answer was a 402, its time (ISO 8601); else None."""
    path = _balance_path()
    if path is None or not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("state") != health.PAYMENT_REQUIRED:
        return None
    return str(payload.get("at") or "") or None


def balance_marker_state() -> str:
    """The marker's presence and mtime ("" when absent), for cache keys."""
    path = _balance_path()
    try:
        return f"{path.stat().st_mtime_ns}" if path is not None and path.exists() else ""
    except OSError:
        return ""


def _record_balance(out: bool) -> None:
    """Persist (or clear) the out-of-balance marker doctor reads. Never raises."""
    path = _balance_path()
    if path is None:
        return
    try:
        if out:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            private_files.replace_private_text(
                path, json.dumps({"state": health.PAYMENT_REQUIRED, "at": at}),
            )
        elif path.exists():
            path.unlink()
    except OSError as exc:
        _log(f"could not save treg balance state: {type(exc).__name__}")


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


def _treg_meta(response: Dict[str, Any]) -> Dict[str, Any]:
    meta = response.get("_treg")
    return meta if isinstance(meta, dict) else {}


def _served_by(response: Dict[str, Any]) -> str:
    return str(_treg_meta(response).get("provider") or "")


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
        self._free = True
        self._free_spent: set[str] = set()
        self.free_used_up = False
        self._balance_checked = False

    def calls_made(self, endpoint: str) -> int:
        with self._lock:
            return self._calls.get(endpoint, 0)

    def amazon_search(
        self,
        keyword: str,
        *,
        deadline_monotonic: Optional[float],
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Search amazon.com products. ``data`` is the ``_products`` list."""
        return self.call(
            AMAZON_SEARCH, {"q": keyword, "country": "us"}, deadline_monotonic=deadline_monotonic,
            headers=_ROUTE_HEADERS, extract=_products, cancel=cancel,
        )

    def amazon_reviews(
        self,
        asin: str,
        *,
        limit: int = MAX_REVIEW_LIMIT,
        deadline_monotonic: Optional[float],
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Recent reviews of one amazon.com product. ``data`` is the row list."""
        body = {"asin": asin, "limit": max(1, min(int(limit), MAX_REVIEW_LIMIT))}
        return self.call(
            AMAZON_REVIEWS, body, deadline_monotonic=deadline_monotonic,
            headers=_ROUTE_HEADERS, extract=_output_rows("reviews"), cancel=cancel,
        )

    def linkedin_search(
        self,
        query: str,
        date_posted: str,
        *,
        deadline_monotonic: Optional[float],
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """LinkedIn post search. ``data`` is the routed post list."""
        return self.call(
            LINKEDIN_SEARCH, {"q": query, "date_posted": date_posted},
            deadline_monotonic=deadline_monotonic, headers=_ROUTE_HEADERS,
            extract=_output_rows("posts"), cancel=cancel,
        )

    def get_profile(
        self,
        handle: str,
        *,
        deadline_monotonic: Optional[float],
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Read a profile. ``data`` is ``deepline.parse_profile`` output."""
        return self.call(
            PROFILE, {"linkedin_handle": handle}, deadline_monotonic=deadline_monotonic,
            headers=_PERSON_ROUTE_HEADERS, extract=_person(deepline.parse_profile, "element", dict),
            cancel=cancel,
        )

    def get_posts(
        self,
        handle: str,
        *,
        deadline_monotonic: Optional[float],
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Read a profile's recent posts. ``data`` is ``deepline.parse_posts`` output."""
        return self.call(
            POSTS, {"linkedin_handle": handle}, deadline_monotonic=deadline_monotonic,
            headers=_PERSON_ROUTE_HEADERS, extract=_posts, cancel=cancel,
        )

    def search_people(
        self,
        full_name: str = "",
        *,
        deadline_monotonic: Optional[float],
        cancel: Optional[threading.Event] = None,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        company_keywords: Optional[str] = None,
        title: Optional[str] = None,
        location: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Profiles matching a name and optional filters.

        ``data`` is a list of ``{"url", "name", "text"}`` candidates (with
        optional ``"location"``). When ``first_name`` and ``last_name`` are
        supplied they are sent instead of ``full_name``. ``company_keywords``
        filters by words in a company's name; treg asks only providers that
        apply the filters sent.
        """
        body: Dict[str, Any] = {}
        if first_name and first_name.strip() and last_name and last_name.strip():
            body["first_name"] = first_name.strip()
            body["last_name"] = last_name.strip()
        elif full_name and full_name.strip():
            body["full_name"] = full_name.strip()
        for key, value in (("company", company_keywords), ("title", title), ("location", location)):
            if value and value.strip():
                body[key] = value.strip()
        return self.call(
            LOOKUP, body, deadline_monotonic=deadline_monotonic,
            headers=_ROUTE_HEADERS, sensitive=True, extract=_people, cancel=cancel,
        )

    def google_search(
        self,
        query: str,
        *,
        deadline_monotonic: Optional[float],
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Google organic results. ``data`` is the routed row list
        (``url``, ``title``, ``snippet``). The query may hold a person's name,
        so the call is marked sensitive."""
        return self.call(
            GOOGLE_SEARCH, {"q": query}, deadline_monotonic=deadline_monotonic,
            headers=_ROUTE_HEADERS, sensitive=True, extract=_output_rows("results"),
            cancel=cancel,
        )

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
        body: Dict[str, Any],
        *,
        deadline_monotonic: Optional[float],
        extract: Callable[[Dict[str, Any]], Any],
        headers: Optional[Dict[str, str]] = None,
        sensitive: bool = False,
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        if self.key_error or not self.api_key:
            return self._finish(endpoint, _result(AUTH_FAILED, detail="invalid TREG_API_KEY format"), started)
        if _cancelled(cancel):
            return self._finish(endpoint, _result(TIMEOUT, detail="treg request cancelled"), started)
        if not _time_for_attempt(deadline_monotonic):
            return self._finish(endpoint, _result(TIMEOUT, detail="not enough time left to start"), started)
        refused = self._claim(endpoint)
        if refused is not None:
            return self._finish(endpoint, refused, started)

        request_headers = {"X-Treg-Token": self.api_key, "Content-Type": "application/json"}
        request_headers.update(headers or {})
        url = f"{API_BASE}/{endpoint}"

        outcome: Optional[Dict[str, Any]] = None
        paid = False
        if self._free_open(endpoint):
            outcome = self._call_free(
                endpoint, body, request_headers, deadline_monotonic, sensitive, cancel,
            )
        if outcome is None and _cancelled(cancel):
            outcome = _result(TIMEOUT, detail="treg request cancelled")
        if outcome is None and self.stopped:
            outcome = _result(self.stopped, detail="treg stopped for this run")
        if outcome is None and not _time_for_attempt(deadline_monotonic):
            outcome = _result(TIMEOUT, detail="no time left to pay after the free call")
        if outcome is None:
            paid = True
            outcome = self._call_paid(
                url, body, request_headers, deadline_monotonic, sensitive, cancel,
            )
        if outcome["status"] != OK:
            return self._finish(endpoint, outcome, started)
        if paid:
            self._balance_ok()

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

    def _call_paid(
        self, url, body, headers, deadline_monotonic, sensitive, cancel=None,
    ) -> Dict[str, Any]:
        outcome: Dict[str, Any] = _result(ERROR)
        for attempt in range(2):
            if _cancelled(cancel):
                return _result(TIMEOUT, detail="treg request cancelled")
            if attempt and (self.stopped or not _time_for_attempt(deadline_monotonic)):
                break
            outcome, retry = self._attempt(url, body, headers, deadline_monotonic, sensitive, cancel)
            if not retry:
                break
        return outcome

    def _free_open(self, endpoint: str) -> bool:
        with self._lock:
            return self._free and endpoint in FREE_ROUTES and endpoint not in self._free_spent

    def _call_free(
        self, endpoint, body, headers, deadline_monotonic, sensitive, cancel=None,
    ) -> Optional[Dict[str, Any]]:
        """The call made free, or None when it should be paid for instead.

        On treg's refusal (``X-Treg-Error-Code: sponsored_*``): a 429 with a
        short ``Retry-After`` waits and tries free once more; a longer one
        (today's are used up) or ``sponsored_not_offered`` (this route is
        not free) ends free calls on this route for the run; any other 400 or 403
        ends them for the run; a 504 is a timeout, not paid for again, as a paid timeout is not
        retried. Any other failure is the call's own and ends as a paid one
        would (a 5xx is retried once).
        """
        url = f"{API_BASE}/{endpoint}{FREE_SUFFIX}"
        for attempt in range(2):
            if _cancelled(cancel):
                return _result(TIMEOUT, detail="treg request cancelled")
            if attempt and self.stopped:
                return _result(self.stopped, detail="treg stopped for this run")
            with http.tee_failures() as failures:
                outcome, retry = self._attempt(
                    url, body, headers, deadline_monotonic, sensitive, cancel,
                )
                if outcome["status"] == _FREE_REFUSED:
                    failures.clear()
            if outcome["status"] != _FREE_REFUSED:
                if (
                    retry
                    and attempt == 0
                    and not self.stopped
                    and not _cancelled(cancel)
                    and _time_for_attempt(deadline_monotonic)
                ):
                    continue
                return outcome
            if _cancelled(cancel):
                return _result(TIMEOUT, detail="treg request cancelled")
            status, code, wait = outcome["data"]
            if code == "sponsored_timeout":
                return _result(TIMEOUT, detail="free call timed out")
            if status == 429 and wait is not None and wait <= FREE_RETRY_MAX_WAIT_SECONDS:
                if attempt == 0 and not self.stopped and not _cancelled(cancel) and _time_for_attempt(
                    None if deadline_monotonic is None else deadline_monotonic - wait
                ):
                    if cancel is not None:
                        if cancel.wait(wait):
                            return _result(TIMEOUT, detail="treg request cancelled")
                    else:
                        time.sleep(wait)
                    continue
                if _cancelled(cancel):
                    return _result(TIMEOUT, detail="treg request cancelled")
                return None
            with self._lock:
                if code == "sponsored_not_offered":
                    self._free_spent.add(endpoint)
                elif status in (400, 403):
                    self._free = False
                elif status == 429 and wait is not None:
                    self._free_spent.add(endpoint)
                    self.free_used_up = True
            _log(f"{endpoint}: free call refused ({status} {code}), paying for it")
            return None
        return None

    def _attempt(self, url, body, headers, deadline_monotonic, sensitive, cancel=None):
        if _cancelled(cancel):
            return _result(TIMEOUT, detail="treg request cancelled"), False
        attempt_deadline = time.monotonic() + ATTEMPT_TIMEOUT_SECONDS
        if deadline_monotonic is not None:
            attempt_deadline = min(attempt_deadline, deadline_monotonic)
        req_kwargs: Dict[str, Any] = {
            "headers": dict(headers),
            "json_data": body,
            "timeout": ATTEMPT_TIMEOUT_SECONDS,
            "retries": 1,
            "max_429_retries": 1,
            "deadline_monotonic": attempt_deadline,
            "sensitive_url": sensitive,
        }
        if cancel is not None:
            req_kwargs["cancel"] = cancel
        try:
            response = http.request("POST", url, **req_kwargs)
        except http.HTTPError as exc:
            refusal = _free_refusal(exc)
            if refusal is not None:
                return _result(_FREE_REFUSED, refusal), False
            return self._failure(exc)
        except Exception as exc:  # noqa: BLE001 - a transport failure is a status, never a raise
            detail = auth_safety.scrub_secrets(f"{type(exc).__name__}: {exc}", [self.api_key])
            return _result(ERROR, detail=detail), False
        return _result(OK, response), False

    def _balance_ok(self) -> None:
        """A paid answer clears a saved 402 marker, once per client."""
        with self._lock:
            if self._balance_checked or self.stopped == OUT_OF_CREDITS:
                return
            self._balance_checked = True
            _record_balance(False)

    def _failure(self, exc: "http.HTTPError"):
        code = exc.status_code
        state = exc.outcome_state
        detail = auth_safety.scrub_secrets(f"HTTP {code}" if code else str(state or ""), [self.api_key])
        if state == health.PAYMENT_REQUIRED or code == 402:
            with self._lock:
                self.stopped = OUT_OF_CREDITS
                self._balance_checked = True
                _record_balance(True)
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


def _free_refusal(exc: "http.HTTPError") -> Optional[tuple]:
    """``(status, code, Retry-After seconds)`` when treg refused a free call, else None."""
    headers = exc.headers
    code = str(headers.get("X-Treg-Error-Code") or "") if headers is not None else ""
    if not code.startswith("sponsored_"):
        return None
    try:
        wait: Optional[float] = float(headers.get("Retry-After"))
    except (TypeError, ValueError):
        wait = None
    return exc.status_code, code, wait


def free_notice(config: Dict[str, Any]) -> Optional[str]:
    """The report line for a run whose free treg calls ran out, else None."""
    client = config.get(_CLIENT_KEY)
    if isinstance(client, TregClient) and client.free_used_up:
        return FREE_USED_UP_NOTICE
    return None


def _cancelled(cancel: Optional[threading.Event]) -> bool:
    return cancel is not None and cancel.is_set()


def _time_for_attempt(deadline_monotonic: Optional[float]) -> bool:
    if deadline_monotonic is None:
        return True
    return deadline_monotonic - time.monotonic() >= MIN_ATTEMPT_SECONDS


def _output_rows(field: str):
    """Extract a routed search's rows at ``output.<field>``; no hit is ``[]``."""
    def extract(response: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        output = response.get("output")
        rows = output.get(field) if isinstance(output, dict) else None
        if not isinstance(rows, list):
            return None
        return [row for row in rows if isinstance(row, dict)]
    return extract


_PRODUCT_FIELDS = {
    "asin": ("asin",),
    "title": ("title", "product_title"),
    "price": ("price", "product_price"),
    "rating": ("rating", "product_star_rating"),
    "reviews": ("reviews", "product_num_ratings"),
    "url": ("url", "product_url", "link_clean"),
    "sponsored": ("sponsored",),
}


def _products(response: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """Routed Amazon search rows under one set of names.

    None (an error, not an empty search) when no row has an ASIN and a title:
    a provider whose field names are not listed here answered.
    """
    rows = _output_rows("products")(response)
    if not rows:
        return rows
    products = []
    for row in rows:
        product = {
            key: next((row[n] for n in names if row.get(n) not in (None, "")), None)
            for key, names in _PRODUCT_FIELDS.items()
        }
        if not product["asin"] or not product["title"]:
            continue
        product["url"] = product["url"] or f"https://www.amazon.com/dp/{product['asin']}"
        products.append(product)
    return products or None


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


_parse_harvestapi_posts = _person(deepline.parse_posts, "elements", list)


def _posts_miss(response: Dict[str, Any]) -> bool:
    """True for treg's plain "no posts" answer: every provider found nothing.

    Only an answer that agrees with itself counts: an explicit miss, an empty
    posts list, no provider or payload, and nothing more to page through. A
    contradictory one stays an error, so a broken reply never reads as a
    person who posts nothing.
    """
    meta = _treg_meta(response)
    output = response.get("output") if isinstance(response.get("output"), dict) else {}
    return (
        meta.get("outcome") == "miss"
        and not meta.get("provider")
        and response.get("raw") is None
        and output.get("posts") == []
        and not output.get("next_cursor")
        and not output.get("has_more")
    )


def _posts(response: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if _posts_miss(response):
        return {"posts": [], "next_token": None}
    return _parse_harvestapi_posts(response)


def _people(response: Dict[str, Any]) -> Optional[List[Dict[str, str]]]:
    rows = _output_rows("people")(response)
    if rows is None:
        return None
    people: List[Dict[str, str]] = []
    for row in rows:
        if not row.get("profile_url"):
            continue
        entry = {
            "url": str(row["profile_url"]),
            "name": str(row.get("name") or ""),
            "text": str(row.get("headline") or ""),
        }
        if row.get("location"):
            entry["location"] = str(row["location"])
        people.append(entry)
    return people
