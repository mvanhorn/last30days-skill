"""twitterapi.io X search source for the v3.0.0 last30days pipeline.

Uses the twitterapi.io REST API (https://api.twitterapi.io) advanced-search
endpoint to search X/Twitter with engagement metrics (likes, retweets,
replies, quotes, views, bookmarks). Requires TWITTERAPI_IO_API_KEY, an API key
from twitterapi.io.

The endpoint accepts the standard X search operators (``since:``/``until:``,
``from:``, ``@handle``, ``-from:``), so the engine-owned date filters and
handle lanes work as they do for xquik. It has no result-count parameter:
each page returns about 20 tweets, and further pages are reached by following
``next_cursor`` while ``has_next_page`` is true. Page count per query is
capped so a request never fans out past what ``limit`` needs.

Coverage: results older than about a week may be sampled rather than
exhaustive, so treat counts from older parts of the window as a lower bound.

This module deliberately mirrors ``xquik`` (query sanitising, depth config,
deadline/cancel handling, fatal 401/403/402, 429 early stop, failure-state
reporting, probe cache, from:/@mention lanes) and reuses its pure helpers.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from . import health, http, log
from .dates import x_date_filters
from .relevance import token_overlap_relevance as _compute_relevance
from .x_api import _clean_handle, is_own_post
from .xquik import (
    _clean_tweet_id,
    _safe_int,
    _sanitize_topic_query,
    _url_encode,
    expand_xquik_queries,
)

# Per-process probe cache: (state, reason). state is "unset" until probed, then
# True (funded/working) | False (auth/payment failure) | None (inconclusive).
_probe_cache: tuple = ("unset", "")

# Depth configurations: number of results to collect per query (same budgets
# as xquik so either key-based backend yields comparable coverage).
DEPTH_CONFIG = {
    "quick": {"limit": 10, "queries": 1},
    "default": {"limit": 20, "queries": 2},
    "deep": {"limit": 40, "queries": 3},
}

_BASE_URL = "https://api.twitterapi.io"
_SEARCH_PATH = "/twitter/tweet/advanced_search"

# Approximate tweets per advanced_search page. Used only to size the page cap.
PAGE_SIZE = 20

_NAME = "twitterapi.io"


def _log(msg: str):
    log.source_log("TwitterAPI.io", msg, tty_only=False)


def max_pages_for(limit: int) -> int:
    """Page cap for one query: enough pages to reach ``limit``, plus one spare.

    The spare page covers tweets dropped by dedupe or the date-window filter.
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = PAGE_SIZE
    return max(1, math.ceil(max(1, limit) / PAGE_SIZE) + 1)


def expand_twitterapi_queries(topic: str, depth: str) -> List[str]:
    """Generate query variants based on depth (same variants as xquik).

    Returns 1 query for quick, up to 2 for default, up to 3 for deep.
    """
    cap = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])["queries"]
    return expand_xquik_queries(topic, "deep")[:cap]


def _search_url(q: str, cursor: str = "") -> str:
    url = f"{_BASE_URL}{_SEARCH_PATH}?query={_url_encode(q)}&queryType=Top"
    if cursor:
        url += f"&cursor={_url_encode(cursor)}"
    return url


def _stopped(deadline: float | None, cancel: Any) -> bool:
    return (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    )


def search_twitterapi(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: str = "",
    deadline: float | None = None,
    cancel: Any = None,
) -> Dict[str, Any]:
    """Search X via the twitterapi.io advanced-search endpoint.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: Inclusive end date (YYYY-MM-DD)
        depth: Research depth - "quick", "default", or "deep"
        token: twitterapi.io API key
        deadline: Optional shared wall-clock deadline (``time.monotonic()``
            instant) from the X backend chain. Queries and pages past the
            deadline are never started; the per-request timeout/retry pair
            still bounds each call.

    Returns:
        Dict with "items" list and optional "error" string.
    """
    if not token:
        return {"items": [], "error": "No TWITTERAPI_IO_API_KEY configured"}

    cfg = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    queries = expand_twitterapi_queries(topic, depth)
    all_items: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    failures: List[str] = []
    failure_states: List[tuple[str, str]] = []
    stop_reasons: List[str] = []
    window = (from_date, to_date)
    date_filters = x_date_filters(from_date, to_date)

    for query_text in queries:
        if _stopped(deadline, cancel):
            _log("chain deadline reached; skipping remaining queries")
            return {"items": all_items, "error": f"{_NAME} research cancelled or timed out"}
        safe_query = _sanitize_topic_query(query_text)
        if not safe_query:
            continue
        q = f"{safe_query} {date_filters}"
        items, auth_error = _execute_search(
            q, cfg["limit"], token,
            label=safe_query, id_prefix="TA",
            seen_ids=seen_ids, relevance_query=query_text,
            index_offset=len(all_items),
            deadline_monotonic=deadline,
            failure_out=failures,
            failure_states_out=failure_states,
            stop_reasons=stop_reasons,
            max_429_retries=1,
            include_label_in_failure=False,
            cancel=cancel,
            window=window,
        )
        if auth_error:
            # Auth/payment failure is fatal for the whole source (401/403, or
            # 402 unpaid) — return it so the caller settles honestly instead
            # of silently empty.
            return {"items": [], "error": auth_error}
        all_items.extend(items)
        if stop_reasons:
            if "rate_limited" in stop_reasons:
                _log("rate limited (HTTP 429); skipping remaining queries")
            break

    if _stopped(deadline, cancel):
        return {"items": all_items, "error": f"{_NAME} research cancelled or timed out"}
    if not all_items and (failure_states or failures):
        if failure_states:
            _, winning_error = min(
                failure_states,
                key=lambda pair: health.FAILURE_SPECIFICITY.get(pair[0], 9),
            )
        else:
            winning_error = failures[0]
        return {"items": [], "error": winning_error}
    return {"items": all_items}


def _classify_http_error(
    exc: http.HTTPError,
    label: str,
    label_suffix: str,
    record_failure,
    stop_reasons: Optional[List[str]],
) -> str | None:
    """Classify one failed page request the way ``xquik._execute_search`` does.

    Returns the fatal auth/payment error string, or None after recording a
    non-fatal failure (429, timeout, 5xx, other HTTP status).
    """
    status = getattr(exc, "status_code", None)
    if status == 402:
        # Unpaid key or no credits left — fatal for the source. The detail
        # carries the "payment required" marker that http.classify_failure
        # maps to PAYMENT_REQUIRED.
        return f"{_NAME} key unpaid: payment required (402)"
    if status in (401, 403):
        return f"{_NAME} auth failed ({status})"
    _log(f"HTTP error for '{label}': {exc}")
    if status == 429:
        exc_text = str(exc)
        lowered = exc_text.lower()
        has_rate_limit_marker = any(
            marker in lowered
            for marker in ("http 429", "status 429", "rate limit", "too many requests")
        )
        msg = (
            f"{_NAME} HTTP error{label_suffix}: {exc_text}"
            if has_rate_limit_marker
            else f"{_NAME} HTTP 429 rate limit{label_suffix}: {exc_text}"
        )
        record_failure(health.RATE_LIMITED, msg)
        if stop_reasons is not None:
            stop_reasons.append("rate_limited")
        return None
    if isinstance(exc, http.DeadlineExceeded):
        record_failure(health.TIMEOUT, f"{_NAME} timed out{label_suffix}: {exc}")
        if stop_reasons is not None:
            stop_reasons.append("deadline")
        return None
    exc_state = getattr(exc, "outcome_state", None)
    if exc_state == health.TIMEOUT:
        exc_text = str(exc)
        lowered = exc_text.lower()
        msg = (
            f"{_NAME} HTTP error{label_suffix}: {exc_text}"
            if "timed out" in lowered or "timeout" in lowered
            else f"{_NAME} timed out{label_suffix}: {exc_text}"
        )
        record_failure(health.TIMEOUT, msg)
        return None
    state = exc_state or http.classify_failure(status_code=status, message=str(exc))
    record_failure(state, f"{_NAME} HTTP error{label_suffix}: {exc}")
    return None


def _classify_other_error(exc: Exception, label: str, label_suffix: str, record_failure) -> None:
    _log(f"Error for '{label}': {exc}")
    exc_text = str(exc)
    lowered = exc_text.lower()
    if isinstance(exc, TimeoutError):
        msg = (
            f"{_NAME} request failed{label_suffix}: {exc_text}"
            if "timed out" in lowered or "timeout" in lowered
            else f"{_NAME} timed out{label_suffix}: {exc_text or 'TimeoutError'}"
        )
        record_failure(health.TIMEOUT, msg)
    elif isinstance(exc, OSError):
        record_failure(health.UNREACHABLE, f"{_NAME} request failed{label_suffix}: {exc}")
    else:
        record_failure(
            http.classify_failure(message=exc_text),
            f"{_NAME} request failed{label_suffix}: {exc}",
        )


def _execute_search(
    q: str,
    limit: int,
    token: str,
    *,
    label: str,
    id_prefix: str,
    seen_ids: set[str],
    relevance_query: str,
    index_offset: int = 0,
    deadline_monotonic: float | None = None,
    failure_out: Optional[List[str]] = None,
    failure_states_out: Optional[List[tuple[str, str]]] = None,
    stop_reasons: Optional[List[str]] = None,
    max_429_retries: Optional[int] = None,
    include_label_in_failure: bool = True,
    cancel: Any = None,
    window: Optional[tuple[str, str]] = None,
    max_pages: Optional[int] = None,
) -> tuple[List[Dict[str, Any]], str | None]:
    """Run one paginated search and parse up to ``limit`` tweets.

    Returns ``(items, auth_error)``. ``auth_error`` is a non-empty string only
    on a fatal auth/payment failure (401/403/402) on any page; transient/HTTP
    errors log and return what earlier pages produced with ``None`` so one
    bad lane never discards another's results.

    Pages are followed through ``next_cursor`` while ``has_next_page`` is true,
    until ``limit`` items are collected or ``max_pages`` (default
    ``max_pages_for(limit)``) pages were fetched. A non-fatal failure on any
    page (429, 5xx, network error, unparseable payload) is appended to
    ``failure_out`` / ``failure_states_out`` and stops pagination, keeping the
    items from earlier pages. The deadline and ``cancel`` are checked before
    every page after the first.
    ``relevance_query`` (the topic) is what items are scored against — for the
    handle lanes that differs from the search query (``from:handle``).
    ``index_offset`` keeps item ids unique across calls that share an
    accumulator (multi-query topic search, per-handle lanes).
    """
    label_suffix = f" for '{label}'" if include_label_in_failure else ""

    def _record_failure(state: str, msg: str) -> None:
        if failure_out is not None:
            failure_out.append(msg)
        if failure_states_out is not None:
            failure_states_out.append((state, msg))

    page_cap = max_pages if max_pages is not None else max_pages_for(limit)
    items: List[Dict[str, Any]] = []
    cursor = ""
    seen_cursors: set[str] = set()
    _log(f"Searching: {label}")
    for page in range(page_cap):
        if page > 0 and _stopped(deadline_monotonic, cancel):
            break
        try:
            get_kwargs: Dict[str, Any] = {
                "headers": {"X-API-Key": token},
                "timeout": 30,
                "retries": 2,
                "deadline_monotonic": deadline_monotonic,
                "cancel": cancel,
            }
            if max_429_retries is not None:
                get_kwargs["max_429_retries"] = max_429_retries
            response = http.get(_search_url(q, cursor), **get_kwargs)
        except http.HTTPError as exc:
            auth_error = _classify_http_error(exc, label, label_suffix, _record_failure, stop_reasons)
            if auth_error:
                return [], auth_error
            break
        except Exception as exc:
            _classify_other_error(exc, label, label_suffix, _record_failure)
            break

        if not isinstance(response, dict):
            _log(f"Unexpected response payload for '{label}' (got {type(response).__name__})")
            _record_failure(
                health.SCHEMA_DRIFT,
                f"{_NAME} returned unexpected payload{label_suffix} "
                f"(got {type(response).__name__})",
            )
            break

        # A missing "tweets" field is schema drift (or an error body), not an
        # empty page, so report it instead of returning "no results".
        tweets = response.get("tweets")
        if not isinstance(tweets, list):
            _record_failure(
                health.SCHEMA_DRIFT,
                f"{_NAME} returned no tweets array{label_suffix} "
                f"(got {type(tweets).__name__})",
            )
            break
        for tweet in tweets:
            if len(items) >= limit:
                break
            if not isinstance(tweet, dict):
                continue
            tweet_id = _clean_tweet_id(tweet.get("id"))
            if not tweet_id or tweet_id in seen_ids:
                continue
            item = _parse_tweet(
                tweet,
                index_offset + len(items),
                relevance_query,
                id_prefix=id_prefix,
                window=window,
            )
            if item:
                seen_ids.add(tweet_id)
                items.append(item)

        if len(items) >= limit:
            break
        next_cursor = response.get("next_cursor")
        if (
            response.get("has_next_page") is not True
            or not isinstance(next_cursor, str)
            or not next_cursor
            or next_cursor in seen_cursors
        ):
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return items, None


# True when a tweet URL is authored by ``handle`` (their own post). Used by
# the ABOUT lane to drop the subject's own tweets so only mentions *by
# others* remain; the implementation is ``x_api.is_own_post``.
_is_own = is_own_post


def _validated_handle(raw: Any, lane: str) -> str:
    """Validate an X handle against X's handle grammar before query interpolation."""
    if not isinstance(raw, str):
        _log(f"Skipping invalid non-string handle in {lane} lane")
        return ""
    handle = _clean_handle(raw)
    if not handle:
        _log(f"Skipping invalid handle in {lane} lane")
    return handle


def search_handles(
    handles: List[str],
    topic: str,
    from_date: str,
    to_date: str,
    *,
    count_per: int = 8,
    token: str = "",
    failure_out: Optional[List[str]] = None,
    deadline: float | None = None,
    cancel: Any = None,
) -> List[Dict[str, Any]]:
    """FROM lane: tweets authored BY each handle (their own timeline).

    The topic is NOT AND'd into the query — the raw timeline is pulled and
    ``topic`` is used for relevance ranking only (mirrors
    ``xquik.search_handles``). Returns a flat list of item dicts.

    When ``failure_out`` is provided, any failure reason is appended — the
    fatal auth/payment one that stops the lane, and the per-handle transient
    ones that do not — so the caller can distinguish a failed request from a
    handle that posted nothing.
    """
    if not token or not handles:
        return []
    items: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_handles: set[str] = set()
    window = (from_date, to_date)
    date_filters = x_date_filters(from_date, to_date)
    for raw in handles:
        if _stopped(deadline, cancel):
            if failure_out is not None:
                failure_out.append(f"{_NAME} research cancelled or timed out")
            break
        handle = _validated_handle(raw, "from:")
        if not handle:
            continue
        handle_key = handle.lower()
        if handle_key in seen_handles:
            continue
        seen_handles.add(handle_key)
        q = f"from:{handle} {date_filters}"
        got, auth_error = _execute_search(
            q, count_per, token,
            label=f"from:{handle}", id_prefix="TF",
            seen_ids=seen_ids, relevance_query=topic,
            index_offset=len(items),
            failure_out=failure_out,
            deadline_monotonic=deadline,
            cancel=cancel,
            window=window,
        )
        if auth_error:
            # Fatal auth/payment failure — stop, keep what we have, and surface
            # the reason so an empty lane is not read as "posted nothing".
            if failure_out is not None:
                failure_out.append(auth_error)
            break
        items.extend(got)
    return items


def search_mentions(
    handles: List[str],
    from_date: str,
    to_date: str,
    *,
    topic: str = "",
    count_per: int = 5,
    token: str = "",
    failure_out: Optional[List[str]] = None,
    deadline: float | None = None,
    cancel: Any = None,
) -> List[Dict[str, Any]]:
    """ABOUT lane: tweets mentioning each handle, authored by OTHERS.

    Queries ``@handle -from:handle`` then drops the handle's own tweets
    (``_is_own``) so only third-party mentions remain. Returns a flat list of
    item dicts. ``failure_out`` behaves as in ``search_handles``.
    """
    if not token or not handles:
        return []
    items: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_handles: set[str] = set()
    window = (from_date, to_date)
    date_filters = x_date_filters(from_date, to_date)
    for raw in handles:
        if _stopped(deadline, cancel):
            if failure_out is not None:
                failure_out.append(f"{_NAME} research cancelled or timed out")
            break
        handle = _validated_handle(raw, "@")
        if not handle:
            continue
        handle_key = handle.lower()
        if handle_key in seen_handles:
            continue
        seen_handles.add(handle_key)
        q = f"@{handle} -from:{handle} {date_filters}"
        got, auth_error = _execute_search(
            q, count_per, token,
            label=f"@{handle}", id_prefix="TM",
            seen_ids=seen_ids, relevance_query=topic,
            index_offset=len(items),
            failure_out=failure_out,
            deadline_monotonic=deadline,
            cancel=cancel,
            window=window,
        )
        if auth_error:
            if failure_out is not None:
                failure_out.append(auth_error)
            break
        items.extend(it for it in got if not _is_own(it.get("url", ""), handle))
    return items


def probe_works(token: str, timeout: int = 8) -> Optional[bool]:
    """Cheap runtime check that the twitterapi.io key actually returns data.

    Mirrors ``xquik.probe_works``: returns True (funded/working), False (a
    clear auth/payment failure — 401/403, or 402 when the key is configured
    but unpaid or out of credits), or None (inconclusive: timeout / transient
    HTTP) so callers fail open. One page, no retries. The human-readable
    reason is available via ``probe_reason()``. Cached per process so
    repeated diagnose calls don't re-probe.
    """
    global _probe_cache
    if _probe_cache[0] != "unset":
        return _probe_cache[0]
    if not token:
        _probe_cache = (False, "no TWITTERAPI_IO_API_KEY configured")
        return False
    from datetime import timedelta
    since = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
    # @x (the platform's own account) posts frequently, so a no-error response
    # means the key works even if this particular window is quiet.
    q = f"from:x since:{since}"
    try:
        request_headers = {"X-API-Key": token}
        http.get(_search_url(q), headers=request_headers, timeout=timeout, retries=0)
    except http.HTTPError as exc:
        status = getattr(exc, "status_code", None)
        if status == 402:
            _probe_cache = (False, f"{_NAME} key unpaid: payment required (402)")
        elif status in (401, 403):
            _probe_cache = (False, f"{_NAME} auth failed ({status})")
        else:
            # 5xx / unexpected status — inconclusive, don't report a false-down.
            _probe_cache = (None, f"{_NAME} probe inconclusive ({status})")
        return _probe_cache[0]
    except Exception as exc:
        _probe_cache = (None, f"{_NAME} probe inconclusive ({type(exc).__name__})")
        return None
    _probe_cache = (True, "ok")
    return True


def probe_reason() -> str:
    """Human-readable reason for the last ``probe_works`` result (or '')."""
    return _probe_cache[1]


def parse_twitterapi_response(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract items from a ``search_twitterapi`` result dict."""
    if not isinstance(response, dict):
        return []
    items = response.get("items", [])
    return items if isinstance(items, list) else []


def _parse_date(created_at: Any) -> str | None:
    """Return YYYY-MM-DD (UTC) from an X-style or ISO-8601 timestamp, or None."""
    if not isinstance(created_at, str) or not created_at:
        return None
    try:
        if len(created_at) > 10 and created_at[10] == "T":
            dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        else:
            dt = datetime.strptime(created_at, "%a %b %d %H:%M:%S %z %Y")
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def _parse_tweet(
    tweet: Dict[str, Any],
    index: int,
    query: str,
    id_prefix: str = "TA",
    window: Optional[tuple[str, str]] = None,
) -> Dict[str, Any] | None:
    """Parse a single tweet from the API response into the standard item format.

    twitterapi.io carries the handle in ``author.userName`` (xquik uses
    ``author.username``). The canonical URL is rebuilt from the validated
    handle and id rather than trusting the response's ``url`` field.
    """
    if not isinstance(tweet, dict):
        return None
    author = tweet.get("author")
    if not isinstance(author, dict):
        return None
    raw_username = author.get("userName")
    username = _clean_handle(raw_username) if isinstance(raw_username, str) else ""
    tweet_id = _clean_tweet_id(tweet.get("id"))
    if not username or not tweet_id:
        return None
    url = f"https://x.com/{username}/status/{tweet_id}"

    date = _parse_date(tweet.get("createdAt"))
    if window is not None and date:
        window_from, window_to = window
        if window_from and date < window_from:
            return None
        if window_to and date > window_to:
            return None

    text = str(tweet.get("text") or "").strip()[:500]

    # Leading-run @mentions = who the post is directed at (reply target).
    from .query import leading_mentions
    mentioned_handles = leading_mentions(text)

    engagement = {
        "likes": _safe_int(tweet.get("likeCount")),
        "reposts": _safe_int(tweet.get("retweetCount")),
        "replies": _safe_int(tweet.get("replyCount")),
        "quotes": _safe_int(tweet.get("quoteCount")),
        "views": _safe_int(tweet.get("viewCount")),
        "bookmarks": _safe_int(tweet.get("bookmarkCount")),
    }

    return {
        "id": f"{id_prefix}{index + 1}",
        "text": text,
        "url": url,
        "author_handle": username,
        "date": date,
        "engagement": engagement,
        "mentioned_handles": mentioned_handles,
        "relevance": _compute_relevance(query, text) if query else 0.7,
        "why_relevant": "",
    }
