"""Weibo (微博) source for last30days.

Weibo (weibo.com) is a major Chinese microblogging platform. The web client
provides some keyless JSON endpoints for search, though full functionality
requires OAuth authentication.

The source is off by default: ``INCLUDE_SOURCES=weibo`` or
``--search weibo`` turns it on.
"""

from __future__ import annotations

import datetime
import html
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Any

from . import http, log, signals
from .relevance import token_overlap_relevance

SEARCH_URL = "https://m.weibo.cn/api/container/getIndex"
STATUS_URL = "https://m.weibo.cn/status/{mid}"
_USER_URL = "https://m.weibo.cn/api/container/getIndex?since_id={uid}"
_HEADERS = {"Content-Type": "application/json", "User-Agent": "last30days"}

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
    log.source_log("Weibo", msg, tty_only=False)


def _get(url: str, deadline: float | None = None) -> Any:
    return http.request(
        "GET", url, timeout=15, retries=2,
        deadline_monotonic=min(
            time.monotonic() + REQUEST_DEADLINE_SECONDS,
            deadline if deadline is not None else float("inf"),
        ),
        owned_get=True,
    )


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


def _item_text(item: dict[str, Any]) -> str:
    return " ".join([str(item.get("title") or item.get("desc") or ""),
                     str(item.get("text") or item.get("status_text") or "")])


def _engagement(item: dict[str, Any]) -> dict[str, int]:
    return {
        "likes": _int(item.get("attitudes_count") or item.get("like_count") or 0),
        "comments": _int(item.get("comments_count") or item.get("comment_count") or 0),
        "views": _int(item.get("views") or item.get("reading_count") or 0),
    }


def _engagement_mix(item: dict[str, Any]) -> float:
    """Weighted log mix for Weibo engagement ranking."""
    engagement = _engagement(item)
    return sum(
        weight * signals.log1p_safe(engagement.get(field, 0))
        for field, weight in signals.ENGAGEMENT_WEIGHTS["weibo"]
    )


def _item_url(item: dict[str, Any]) -> str:
    mid = str(item.get("mid") or item.get("mblog", {}).get("mid") or "")
    return STATUS_URL.format(mid=mid) if mid else ""


def search_weibo(
    topic: str,
    from_date: str | None = None,
    to_date: str | None = None,
    *,
    depth: str = "default",
    search_query: str | None = None,
) -> dict[str, Any]:
    """Page through recent Weibo posts and keep the in-window, on-topic ones."""
    query = " ".join((search_query or topic or "").replace('"', " ").split())
    if not query:
        return {"items": []}
    start = _epoch(from_date)
    end = _epoch(to_date, end_of_day=True)
    deadline = time.monotonic() + SEARCH_BUDGET_SECONDS
    pages = SEARCH_PAGES.get(depth, SEARCH_PAGES["default"])
    rows: list[dict[str, Any]] = []
    partial_error = None

    for page in range(1, pages + 1):
        if page > 1 and time.monotonic() >= deadline:
            _log(f"search '{query}': stopped after {page - 1} pages at the time budget")
            break
        since_id = str((page - 1) * 10)
        params = {
            "since_id": since_id,
            "containerid": "100103type=2&q=" + urllib.parse.quote(query),
            "page": page,
        }
        try:
            url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
            data = _get(url, deadline=deadline if page > 1 else None)
            if not isinstance(data, dict) or not isinstance(data.get("cards"), list):
                raise ValueError(f"unexpected Weibo response: {type(data.get('cards')).__name__}")
        except Exception as exc:
            if page == 1:
                _log(f"search failed for '{query}': {exc}")
                return {"items": [], "error": f"search: {exc}"}
            partial_error = f"search: page {page} failed ({exc})"
            _log(f"{partial_error}; keeping the {page - 1} pages fetched")
            break
        cards = data.get("cards", [])
        for card in cards:
            if not isinstance(card, dict):
                continue
            # Weibo puts the mblog in card at different positions
            mblog = card.get("mblog") or card.get("card_group", [{}])[0].get("mblog") or {}
            if not isinstance(mblog, dict):
                continue
            rows.append(mblog)
        # Pagination: check if there's a next page
        if not data.get("ok") or not data.get("cards"):
            break

    items: dict[str, dict[str, Any]] = {}
    dropped = 0
    for row in rows:
        mid = str(row.get("mid") or "")
        created = _int(row.get("created_at") or row.get("created") or 0)
        if not mid or mid in items or not created:
            continue
        if (start is not None and created < start) or (end is not None and created > end):
            continue
        if token_overlap_relevance(topic or query, _item_text(row)) < SEARCH_RELEVANCE_FLOOR:
            dropped += 1
            continue
        items[mid] = row
    kept = sorted(items.values(), key=_engagement_mix, reverse=True)
    kept = kept[: KEEP_LIMIT.get(depth, KEEP_LIMIT["default"])]
    _log(f"search '{query}': kept {len(kept)} of {len(rows)} rows, dropped {dropped} off-topic")
    if partial_error is not None:
        return {"items": kept, "partial_error": partial_error}
    return {"items": kept}


def parse_weibo_response(response: dict[str, Any], query: str = "") -> list[dict[str, Any]]:
    """Map Weibo posts to engine item dicts (the HN item shape)."""
    items: list[dict[str, Any]] = []
    for row in response.get("items") or []:
        if not isinstance(row, dict):
            continue
        engagement = _engagement(row)
        likes, comments = engagement["likes"], engagement["comments"]
        content_score = token_overlap_relevance(query, _item_text(row)) if query else 0.5
        engagement_bonus = min(0.3, (min(likes, 100) + min(comments, 100)) / 100)
        relevance = min(1.0, 0.7 * content_score + engagement_bonus)
        mid = str(row.get("mid") or "")
        created_at = datetime.datetime.fromtimestamp(int(row.get("created_at") or 0), datetime.timezone.utc) if row.get("created_at") else None
        text = _clean(row.get("text") or row.get("status_text") or "")
        title = _clean(row.get("title") or row.get("status_text") or "")
        items.append({
            "id": mid,
            "title": title[:200],
            "url": _item_url(row),
            "author": str(row.get("user", {}).get("screen_name") or ""),
            "date": created_at.date().isoformat() if created_at else "",
            "text": text[:TEXT_LIMIT] + "..." if len(text) > TEXT_LIMIT else text,
            "engagement": engagement,
            "relevance": round(relevance, 2),
            "why_relevant": "Weibo post (search)",
            "metadata": {
                "mid": mid,
                "scheme": str(row.get("scheme") or ""),
            },
        })
    return items