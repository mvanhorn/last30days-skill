"""Douyin (抖音) source for last30days.

Douyin (douyin.com) is the Chinese version of TikTok, a major short-video
platform. Its web client calls keyless JSON endpoints for search:
- ``www.douyin.com/search`` searches short videos with the given query.

The source is off by default: ``INCLUDE_SOURCES=douyin`` or
``--search douyin`` turns it on.
"""

from __future__ import annotations

import datetime
import html
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Any

from . import http, log, signals
from .relevance import token_overlap_relevance
from .web_search_keyless import keyless_search

SEARCH_URL = "https://www.douyin.com/search"
VIDEO_URL = "https://www.douyin.com/video/{aid}"

SEARCH_PAGES = {"quick": 1, "default": 3, "deep": 5}
KEEP_LIMIT = {"quick": 10, "default": 20, "deep": 30}
ENRICH_LIMIT = 3
MAX_COMMENTS = 5
SEARCH_RELEVANCE_FLOOR = 0.25
REQUEST_DEADLINE_SECONDS = 20.0
SEARCH_BUDGET_SECONDS = 30.0
ENRICH_WAIT_SECONDS = 25.0
TEXT_LIMIT = 500


def _log(msg: str) -> None:
    log.source_log("Douyin", msg, tty_only=False)


def _epoch(day: str | None, *, end_of_day: bool = False) -> int | None:
    """UTC epoch seconds for the start (or end) of an ISO date."""
    try:
        date = datetime.date.fromisoformat(day or "")
    except ValueError:
        return None
    moment = datetime.datetime.combine(
        date,
        datetime.time.max if end_of_day else datetime.time.min,
        tzinfo=datetime.timezone.utc,
    )
    return int(moment.timestamp())


def _int(value: Any) -> int:
    """Parse a count, treating malformed or negative input as absent."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _clean(text: Any) -> str:
    return " ".join(html.unescape(str(text or "")).split())


def _video_text(row: dict[str, Any]) -> str:
    return " ".join([str(row.get("title") or ""), str(row.get("desc") or "")])


def _engagement(row: dict[str, Any]) -> dict[str, int]:
    return {
        "likes": _int(row.get("author_video_count") or row.get("digg_count") or 0),
        "comments": _int(row.get("comment_count") or 0),
        "views": _int(row.get("play_count") or row.get("view_count") or 0),
    }


def _engagement_mix(row: dict[str, Any]) -> float:
    """Weighted log mix for Douyin engagement ranking."""
    engagement = _engagement(row)
    return sum(
        weight * signals.log1p_safe(engagement.get(field, 0))
        for field, weight in signals.ENGAGEMENT_WEIGHTS["douyin"]
    )


def search_douyin(
    topic: str,
    from_date: str | None = None,
    to_date: str | None = None,
    *,
    depth: str = "default",
    search_query: str | None = None,
) -> dict[str, Any]:
    """Search Douyin videos via keyless web search with site filter."""
    query = " ".join((search_query or topic or "").replace('"', " ").split())
    if not query:
        return {"videos": []}

    site_query = f"site:douyin.com {query}"
    from_date_str = from_date or "1970-01-01"
    to_date_str = to_date or "2099-12-31"
    try:
        items, _ = keyless_search(
            site_query,
            (from_date_str, to_date_str),
            {},
            20,
            deadline_monotonic=time.monotonic() + SEARCH_BUDGET_SECONDS,
        )
    except Exception as exc:
        _log(f"search failed for '{query}': {exc}")
        return {"videos": [], "error": f"search: {exc}"}

    rows: list[dict[str, Any]] = []
    is_historical = to_date and from_date and datetime.date.today().isoformat() < to_date
    for item in items:
        url = item.get("url", "")
        if not url:
            continue
        text = _clean(item.get("title", ""))
        if not text:
            continue
        # Reject undated results for historical runs
        if is_historical and not item.get("date"):
            continue
        likes = _int(item.get("likes") or item.get("digg_count") or 0)
        comments = _int(item.get("comments") or item.get("cmts") or 0)
        views = _int(item.get("views") or item.get("play_count") or 0)
        engagement = {"likes": likes, "comments": comments, "views": views}

        content_score = token_overlap_relevance(topic or query, text) if (topic or query) else 0.5
        engagement_bonus = min(0.3, (min(likes, 100) + min(comments, 100)) / 100)
        relevance = min(1.0, 0.7 * content_score + engagement_bonus)

        rows.append({
            "id": str(item.get("id", url)),
            "title": text[:100],
            "url": url,
            "author": str(item.get("author", "")),
            "date": str(item.get("date", ""))[:10] if item.get("date") else "",
            "text": text[:TEXT_LIMIT] + "..." if len(text) > TEXT_LIMIT else text,
            "engagement": engagement,
            "relevance": round(relevance, 2),
            "why_relevant": "Douyin video (web search)",
            "metadata": {"source_url": url},
        })

    # Sort by engagement mix score then relevance
    kept = sorted(rows, key=lambda r: _engagement_mix(r), reverse=True)
    kept = kept[: KEEP_LIMIT.get(depth, KEEP_LIMIT["default"])]
    _log(f"search '{query}': kept {len(kept)} of {len(rows)} rows")
    return {"videos": kept}


def parse_douyin_response(response: dict[str, Any], query: str = "") -> list[dict[str, Any]]:
    """Map Douyin search results to engine item dicts (the HN item shape)."""
    items: list[dict[str, Any]] = []
    for row in response.get("videos") or []:
        if not isinstance(row, dict):
            continue
        items.append({
            "id": str(row.get("id", "")),
            "title": str(row.get("title", "")),
            "url": str(row.get("url", "")),
            "author": str(row.get("author", "")),
            "date": str(row.get("date", ""))[:10] if row.get("date") else "",
            "text": str(row.get("text", ""))[:500],
            "engagement": row.get("engagement", {"likes": 0, "comments": 0, "views": 0}),
            "relevance": row.get("relevance", 0.5),
            "why_relevant": "Douyin video (search)",
            "metadata": row.get("metadata", {}),
        })
    return items