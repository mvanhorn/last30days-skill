"""Hacker News search via Algolia API (free, no auth required).

Uses hn.algolia.com/api/v1 for story discovery and comment enrichment.
No API key needed - just HTTP calls via stdlib urllib.
"""

import contextvars
import datetime
import html
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout, as_completed
from http.client import HTTPException
from typing import Any, Dict, List, Optional

import re

from . import dates, http, log
from .query import extract_core_subject
from .relevance import token_overlap_relevance

_HN_PREFIXES = re.compile(r"^(Tell HN|Show HN|Ask HN|Launch HN)\s*:\s*", re.IGNORECASE)

ALGOLIA_SEARCH_URL = "https://hn.algolia.com/api/v1/search"
ALGOLIA_SEARCH_BY_DATE_URL = "https://hn.algolia.com/api/v1/search_by_date"
ALGOLIA_ITEM_URL = "https://hn.algolia.com/api/v1/items"
# Official HN Firebase item API — `kids` is in the order the thread displays
# top-level comments (Algolia's /items children do not carry useful points).
FIREBASE_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item"

DEPTH_CONFIG = {
    "quick": 15,
    "default": 30,
    "deep": 60,
}

MIN_STORY_POINTS = 2
HN_OVERFETCH_MULTIPLIER = 2

ENRICH_LIMITS = {
    "quick": 3,
    "default": 5,
    "deep": 10,
}

DISCOVERY_LIMITS = {"quick": 20, "default": 40, "deep": 60}


def _log(msg: str):
    log.source_log("HN", msg, tty_only=False)


def _date_to_unix(date_str: str) -> int:
    """Convert YYYY-MM-DD to Unix timestamp (start of day UTC)."""
    parts = date_str.split("-")
    year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
    dt = datetime.datetime(year, month, day, tzinfo=datetime.timezone.utc)
    return int(dt.timestamp())


def _unix_to_date(ts: int) -> str:
    """Convert Unix timestamp to YYYY-MM-DD."""
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%d")


def _strip_html(text: str) -> str:
    """Strip HTML tags and decode entities from HN comment text."""
    text = re.sub(r'<p>', '\n', text)
    text = re.sub(r'<[^>]+>', '', text)
    return html.unescape(text).strip()


def _story_hits(response: Any) -> list[dict[str, Any]]:
    if not isinstance(response, dict) or not isinstance(response.get("hits"), list):
        raise ValueError("unexpected Hacker News response shape")
    return [
        hit for hit in response["hits"]
        if isinstance(hit, dict) and isinstance(hit.get("title", ""), str)
    ]


def _story_count(value: Any) -> int:
    return value if type(value) is int and value > 0 else 0


def search_hackernews(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Search Hacker News via Algolia API.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'

    Returns:
        Dict with Algolia response (contains 'hits' list).
    """
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return {"hits": [], "error": "Hacker News search cancelled or deadline exceeded"}
    count = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    fetch_count = count * HN_OVERFETCH_MULTIPLIER
    from_ts = _date_to_unix(from_date)
    to_ts = _date_to_unix(to_date) + 86400

    core_flat = _normalize_query(topic)
    _log(f"Searching for '{core_flat}' (raw: '{topic}', since {from_date}, count={count})")

    # Use relevance-sorted search. The HN Algolia index only allows
    # `created_at_i` in numericFilters; `points` is NOT in its
    # `numericAttributesForFiltering`, so a `points>N` clause makes the API
    # return HTTP 400 ("invalid numeric attribute(points)") and zero stories.
    # Low-engagement stories are filtered client-side after overfetching so the
    # invalid numeric filter is not reintroduced.
    # NOTE: restrictSearchableAttributes=title omitted intentionally — it would
    # miss Ask HN/Show HN threads where the topic appears in the body.
    params = {
        "query": core_flat,
        "tags": "story",
        "numericFilters": f"created_at_i>{from_ts},created_at_i<{to_ts}",
        "hitsPerPage": str(fetch_count),
    }
    # Algolia defaults to AND across query tokens, so a 4-5 word theme query
    # matches no stories. Mark all-but-the-first token as optional so Algolia
    # ranks by how many tokens match instead of requiring every one.
    tokens = core_flat.split()
    if len(tokens) > 1:
        params["optionalWords"] = " ".join(tokens[1:])

    from urllib.parse import urlencode
    url = f"{ALGOLIA_SEARCH_URL}?{urlencode(params)}"

    req_kwargs: Dict[str, Any] = {"timeout": 30}
    if deadline is not None:
        req_kwargs["deadline_monotonic"] = deadline
    if cancel is not None:
        req_kwargs["cancel"] = cancel

    try:
        response = http.request("GET", url, **req_kwargs)
        raw_hits = _story_hits(response)
    except http.HTTPError as e:
        _log(f"Search failed: {e}")
        return {"hits": [], "error": str(e)}
    except Exception as e:
        _log(f"Search failed: {e}")
        return {"hits": [], "error": str(e)}

    qualifying_hits = [
        hit for hit in raw_hits
        if _story_count(hit.get("points")) > MIN_STORY_POINTS
    ]
    hits = qualifying_hits[:count]
    dropped_low_engagement = len(raw_hits) - len(qualifying_hits)
    if dropped_low_engagement:
        _log(f"Filtered {dropped_low_engagement}/{len(raw_hits)} low-engagement stories")
    response = {**response, "hits": hits}
    _log(f"Found {len(hits)} stories")
    return response


def fetch_discovery_listings(
    from_date: str,
    to_date: str,
    depth: str = "default",
) -> Dict[str, Any]:
    """Fetch topic-less HN front-page and best-in-window story listings."""
    limit = DISCOVERY_LIMITS.get(depth, DISCOVERY_LIMITS["default"])
    from_ts = _date_to_unix(from_date)
    to_ts = _date_to_unix(to_date) + 86400
    from urllib.parse import urlencode

    urls = [
        f"{ALGOLIA_SEARCH_URL}?{urlencode({'tags': 'front_page', 'hitsPerPage': str(limit)})}",
        f"{ALGOLIA_SEARCH_URL}?{urlencode({
            'tags': 'story',
            'numericFilters': f'created_at_i>{from_ts},created_at_i<{to_ts}',
            'hitsPerPage': str(limit),
        })}",
    ]
    hits: list[dict[str, Any]] = []
    errors: list[str] = []
    for url in urls:
        try:
            response = http.request("GET", url, timeout=30)
            hits.extend(_story_hits(response))
        except Exception as exc:
            errors.append(str(exc))

    seen: set[str] = set()
    unique_hits: list[dict[str, Any]] = []
    for hit in hits:
        object_id = str(hit.get("objectID") or "")
        if not object_id or object_id in seen:
            continue
        seen.add(object_id)
        unique_hits.append(hit)

    items = parse_hackernews_response({"hits": unique_hits}, query="")
    return {"items": items, "errors": errors}


_WORD_BOUNDARY_RE_CACHE: Dict[str, "re.Pattern[str]"] = {}
_EDGE_PUNCT_LEFT = '"\'?!;:()[]{}“”‘’'
_EDGE_PUNCT_RIGHT = '"\'?!.;:()[]{}“”‘’'


def _clean_query_token(token: str) -> str:
    """Strip quotes and edge punctuation while keeping tech symbols (C++, C#, .NET)."""
    cleaned = token.lstrip(_EDGE_PUNCT_LEFT).rstrip(_EDGE_PUNCT_RIGHT)
    if cleaned.startswith(".."):
        cleaned = cleaned.lstrip(".")
    return "" if cleaned == "." else cleaned


def _flatten_query_for_algolia(text: str) -> str:
    """Normalise query for Algolia + post-filter comparison.

    Multi-keyword theme queries frequently contain commas (delimiters),
    hyphens (compound terms like ``ts-bun-node``), planner quotes
    (``"Claude Code"``), or trailing punctuation (``What is Rust?``).
    Flatten them to spaces and strip quotes/edge punctuation so the search
    parameter and the post-filter operate on the same shape while preserving
    symbol-edged tech terms like ``C++``, ``C#``, ``F#``, and ``.NET``.
    """
    raw_tokens = text.replace(",", " ").replace("-", " ").split()
    tokens = [cleaned for tok in raw_tokens if (cleaned := _clean_query_token(tok))]
    return " ".join(tokens)


def _normalize_query(text: str) -> str:
    """Extract core subject and flatten/strip quotes and edge punctuation."""
    flat = _flatten_query_for_algolia(text)
    if not flat:
        return ""
    return _flatten_query_for_algolia(extract_core_subject(flat))


def _word_boundary_pattern(word: str) -> "re.Pattern[str]":
    """Build a cached whole-token regex that works on symbol-edged terms."""
    pattern = _WORD_BOUNDARY_RE_CACHE.get(word)
    if pattern is None:
        if word[-1].isalnum() or word[-1] == "_":
            trailing = r"(?!\w)"
        else:
            trailing = rf"(?![A-Za-z_{re.escape(word[-1])}])"
        pattern = re.compile(rf"(?<!\w){re.escape(word)}{trailing}")
        _WORD_BOUNDARY_RE_CACHE[word] = pattern
    return pattern


def _title_matches_query(title: str, query: str, author: str = "") -> bool:
    """Check if any query token appears as a whole token in the title.

    Returns True when the query is empty (no filter), or when at least one
    query token matches as a whole token in the title after stripping
    "Tell HN:", "Show HN:", "Ask HN:", "Launch HN:" prefixes.

    We previously required *every* token to appear (all-words), which killed
    every Algolia hit on multi-keyword themes like "claude, personal agents,
    agentic infra" because real HN titles never contain all five tokens
    verbatim. Relaxing to any-word matches Algolia's `optionalWords` behaviour
    in `search_hackernews`. Token-overlap relevance scoring at parse time
    demotes hits where only one weak token matched, so the loosened gate
    won't surface noise to the top of the ranking.

    Word-character lookarounds (rather than ``\\b`` or naive substring) prevent
    short tokens like ``ai`` or ``ts`` from matching unrelated words like
    ``email`` or ``artists`` while still matching symbol-edged tech terms like
    ``C++``, ``C#``, ``F#``, and ``.NET``.
    """
    if not query:
        return True
    stripped = _HN_PREFIXES.sub("", title).strip()
    check_text = stripped.lower()
    query_words = [w for w in _normalize_query(query).lower().split() if w]
    if not query_words:
        return True
    for word in query_words:
        if _word_boundary_pattern(word).search(check_text):
            return True
    return False


def parse_hackernews_response(response: Dict[str, Any], query: str = "") -> List[Dict[str, Any]]:
    """Parse Algolia response into normalized item dicts.

    Args:
        response: Algolia search response
        query: Original search query for token-overlap relevance scoring

    Returns:
        List of item dicts ready for normalization.
    """
    try:
        hits = _story_hits(response)
    except ValueError:
        return []
    if query:
        before = len(hits)
        hits = [
            h for h in hits
            if _title_matches_query(h.get("title", ""), query, h.get("author", ""))
            or (
                isinstance(h.get("story_text"), str)
                and _title_matches_query(_strip_html(h["story_text"]), query)
            )
        ]
        dropped = before - len(hits)
        if dropped:
            _log(f"Prefix filter removed {dropped}/{before} false-positive hits for '{query}'")
    items = []

    for i, hit in enumerate(hits):
        object_id = hit.get("objectID", "")
        story_text = hit.get("story_text")
        text = _strip_html(story_text) if isinstance(story_text, str) else ""
        points = _story_count(hit.get("points"))
        num_comments = _story_count(hit.get("num_comments"))
        created_at_i = hit.get("created_at_i")

        date_str = None
        if type(created_at_i) is int and created_at_i:
            try:
                date_str = _unix_to_date(created_at_i)
            except (OSError, OverflowError, ValueError):
                pass

        article_url = hit.get("url") or ""
        hn_url = _hn_item_url(object_id)

        rank_score = max(0.3, 1.0 - (i * 0.02))
        engagement_boost = min(0.2, math.log1p(points) / 40)
        if query:
            content_score = token_overlap_relevance(query, f"{hit.get('title', '')} {text}")
            relevance = min(1.0, 0.6 * rank_score + 0.4 * content_score + engagement_boost)
        else:
            relevance = min(1.0, rank_score * 0.7 + engagement_boost + 0.1)

        items.append({
            "id": object_id,
            "title": hit.get("title", ""),
            "text": text,
            "url": article_url,
            "hn_url": hn_url,
            "author": hit.get("author", ""),
            "date": date_str,
            "engagement": {
                "points": points,
                "comments": num_comments,
            },
            "relevance": round(relevance, 2),
            "why_relevant": f"HN story about {hit.get('title', 'topic')[:60]}",
        })

    return items


def _hn_item_url(item_id: Any) -> str:
    """HN discussion/comment permalink for an item id."""
    return f"https://news.ycombinator.com/item?id={item_id}"


FIREBASE_KIDS_TIMEOUT = 5
FIREBASE_KIDS_RETRIES = 2
FIREBASE_KIDS_BUDGET = 8.0

_hn_budget: contextvars.ContextVar[tuple[Optional[float], Optional[threading.Event]]] = (
    contextvars.ContextVar("hn_kids_budget", default=(None, None))
)


def _fetch_hn_kids(
    object_id: str,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Optional[List[Any]]:
    """Return HN's display order for a story's top-level comments, or None on failure.

    Algolia's `/items/<id>` children list is effectively id-order with `points`
    always null, so sorting by points is a no-op (#1285). The Firebase item
    endpoint returns `kids` in the same order the HN thread UI shows.
    """
    ctx_deadline, ctx_cancel = _hn_budget.get()
    eff_deadline = deadline if deadline is not None else ctx_deadline
    eff_cancel = cancel if cancel is not None else ctx_cancel
    if (eff_cancel is not None and eff_cancel.is_set()) or (
        eff_deadline is not None and time.monotonic() >= eff_deadline
    ):
        return None
    url = f"{FIREBASE_ITEM_URL}/{object_id}.json"
    kid_deadline = time.monotonic() + FIREBASE_KIDS_BUDGET
    if eff_deadline is not None:
        kid_deadline = min(kid_deadline, eff_deadline)
    req_kwargs: Dict[str, Any] = {
        "timeout": FIREBASE_KIDS_TIMEOUT,
        "retries": FIREBASE_KIDS_RETRIES,
        "deadline_monotonic": kid_deadline,
    }
    if eff_cancel is not None:
        req_kwargs["cancel"] = eff_cancel
    try:
        with http.capture_failures():
            data = http.request(
                "GET",
                url,
                **req_kwargs,
            )
    # http.request wraps HTTP and socket errors, but a truncated or non-UTF-8
    # body escapes as IncompleteRead or UnicodeDecodeError.
    except (http.HTTPError, HTTPException, UnicodeDecodeError) as e:
        _log(f"Failed to fetch HN kids for {object_id}: {e}")
        return None
    if not isinstance(data, dict):
        return None
    kids = data.get("kids")
    if not isinstance(kids, list):
        return None
    return kids


def _order_comments_by_kids(
    comments: List[Dict[str, Any]],
    kids: List[Any],
) -> List[Dict[str, Any]]:
    """Reorder Algolia children to match HN `kids` order; unknowns keep relative order."""
    by_id: Dict[Any, Dict[str, Any]] = {}
    for comment in comments:
        cid = comment.get("id")
        if cid is not None and cid not in by_id:
            by_id[cid] = comment
    ordered: List[Dict[str, Any]] = []
    seen = set()
    for kid in kids:
        comment = by_id.get(kid)
        if comment is not None:
            ordered.append(comment)
            seen.add(kid)
    for comment in comments:
        cid = comment.get("id")
        if cid not in seen:
            ordered.append(comment)
    return ordered


def _safe_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _fetch_item_comments(
    object_id: str,
    max_comments: int = 5,
    *,
    as_of: Optional[str] = None,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Fetch top-level comments for a story from Algolia items endpoint.

    Args:
        object_id: HN story ID
        max_comments: Max comments to return

    Returns:
        Dict with 'comments' list and 'comment_insights' list.
    """
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return {"comments": [], "comment_insights": []}
    url = f"{ALGOLIA_ITEM_URL}/{object_id}"
    req_kwargs: Dict[str, Any] = {"timeout": 15}
    if deadline is not None:
        req_kwargs["deadline_monotonic"] = deadline
    if cancel is not None:
        req_kwargs["cancel"] = cancel

    try:
        data = http.request("GET", url, **req_kwargs)
    except Exception as e:
        _log(f"Failed to fetch comments for {object_id}: {e}")
        return {"comments": [], "comment_insights": []}

    if not isinstance(data, dict):
        return {"comments": [], "comment_insights": []}
    raw_children = data.get("children")
    children = raw_children if isinstance(raw_children, list) else []

    real_comments = []
    for child in children:
        if (
            not isinstance(child, dict)
            or not isinstance(child.get("text"), str)
            or not child.get("text")
            or not isinstance(child.get("author"), str)
            or not child.get("author")
        ):
            continue
        created = dates.parse_date(child.get("created_at")) or dates.parse_date(child.get("created_at_i"))
        day = created.date().isoformat() if created else None
        if as_of and (not day or day > as_of):
            continue
        real_comments.append({**child, "date": day})
    budget_tok = _hn_budget.set((deadline, cancel))
    try:
        kids = _fetch_hn_kids(object_id)
    finally:
        _hn_budget.reset(budget_tok)
    if kids is not None:
        real_comments = _order_comments_by_kids(real_comments, kids)
    else:
        real_comments.sort(key=lambda c: _safe_int(c.get("points")), reverse=True)

    comments = []
    insights = []
    discussion_url = _hn_item_url(object_id)
    for c in real_comments[:max_comments]:
        text = _strip_html(c.get("text", ""))
        excerpt = text[:300] + "..." if len(text) > 300 else text
        comment_id = c.get("id")
        comments.append({
            "author": c.get("author", ""),
            "text": excerpt,
            "points": c.get("points"),
            "url": _hn_item_url(comment_id) if comment_id else discussion_url,
            **({"date": c["date"]} if c["date"] else {}),
        })
        first_sentence = text.split(". ")[0].split("\n")[0][:200]
        if first_sentence:
            insights.append(first_sentence)

    return {"comments": comments, "comment_insights": insights}


def enrich_top_stories(
    items: List[Dict[str, Any]],
    depth: str = "default",
    *,
    to_date: Optional[str] = None,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> List[Dict[str, Any]]:
    """Fetch comments for top N stories by points.

    Args:
        items: Parsed HN items
        depth: Research depth (controls how many to enrich)

    Returns:
        Items with top_comments and comment_insights added.
    """
    if not items:
        return items
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return items

    limit = ENRICH_LIMITS.get(depth, ENRICH_LIMITS["default"])
    as_of = dates.historical_cutoff(to_date)

    by_points = sorted(
        range(len(items)),
        key=lambda i: _safe_int(
            (items[i].get("engagement") if isinstance(items[i].get("engagement"), dict) else {}).get("points")
        ),
        reverse=True,
    )
    to_enrich = by_points[:limit]

    _log(f"Enriching top {len(to_enrich)} stories with comments")

    fetch_kwargs: Dict[str, Any] = {"as_of": as_of}
    if deadline is not None:
        fetch_kwargs["deadline"] = deadline
    if cancel is not None:
        fetch_kwargs["cancel"] = cancel

    executor = ThreadPoolExecutor(max_workers=5)
    stopped = False
    try:
        futures = {
            http.submit_with_context(
                executor,
                _fetch_item_comments,
                items[idx]["id"],
                **fetch_kwargs,
            ): idx
            for idx in to_enrich
        }
        wait_timeout = max(0.0, deadline - time.monotonic()) if deadline is not None else None
        for future in as_completed(futures, timeout=wait_timeout):
            if cancel is not None and cancel.is_set():
                stopped = True
                break
            idx = futures[future]
            try:
                result = future.result(timeout=15)
                items[idx]["top_comments"] = result["comments"]
                items[idx]["comment_insights"] = result["comment_insights"]
            except (AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
                _log(f"Comment enrichment failed for story {items[idx].get('id', '?')}: {type(exc).__name__}: {exc}")
                items[idx]["top_comments"] = []
                items[idx]["comment_insights"] = []
    except FuturesTimeout:
        stopped = True
        _log("Comment enrichment hit deadline; keeping completed stories")
    finally:
        executor.shutdown(wait=not stopped, cancel_futures=stopped)

    return items
