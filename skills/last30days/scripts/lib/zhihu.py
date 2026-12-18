"""Zhihu (知乎) source for last30days.

Zhihu (zhihu.com) is a major Chinese Q&A platform. Its web client calls
keyless JSON endpoints for search:
- ``www.zhihu.com/api/v4/search_v3`` searches questions, articles, and videos
  with optional date filtering.

The source is off by default: ``INCLUDE_SOURCES=zhihu`` or
``--search zhihu`` turns it on.
"""

from __future__ import annotations

import datetime
import html
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Any

from . import http, log, signals
from .relevance import token_overlap_relevance

SEARCH_URL = "https://www.zhihu.com/api/v4/search_v3"
ARTICLE_URL = "https://zhuanlan.zhihu.com/p/{id}"
QUESTION_URL = "https://www.zhihu.com/question/{id}"
ANSWER_URL = "https://www.zhihu.com/question/{qid}/answer/{aid}"
VIDEO_URL = "https://www.zhihu.com/zvideo/{id}"
_HEADERS = {"Content-Type": "application/json"}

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
    log.source_log("Zhihu", msg, tty_only=False)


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


def _get(url: str, deadline: float | None = None) -> Any:
    return http.request(
        "GET", url, timeout=15, retries=2,
        deadline_monotonic=min(
            time.monotonic() + REQUEST_DEADLINE_SECONDS,
            deadline if deadline is not None else float("inf"),
        ),
        owned_get=True,
    )


def _int(value: Any) -> int:
    """Parse a count, treating malformed or negative input as absent."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _clean(text: Any) -> str:
    return " ".join(html.unescape(str(text or "")).split())


def _item_text(item: dict[str, Any]) -> str:
    return " ".join([
        str(item.get("title") or item.get("question", {}).get("title") or ""),
        str(item.get("excerpt") or item.get("content") or item.get("description") or ""),
    ])


def _engagement(item: dict[str, Any]) -> dict[str, int]:
    return {
        "likes": _int(item.get("voteup_count") or item.get("like_count") or 0),
        "comments": _int(item.get("comment_count") or 0),
        "views": _int(item.get("view_count") or item.get("views") or 0),
        "favorites": _int(item.get("favorite_count") or item.get("collect_count") or 0),
    }


def _engagement_mix(item: dict[str, Any]) -> float:
    """Weighted log mix for Zhihu engagement ranking."""
    engagement = _engagement(item)
    return sum(
        weight * signals.log1p_safe(engagement.get(field, 0))
        for field, weight in signals.ENGAGEMENT_WEIGHTS["zhihu"]
    )


def _item_url(item: dict[str, Any]) -> str:
    """Extract the canonical URL from a Zhihu search result."""
    item_id = str(item.get("id") or item.get("object", {}).get("id") or "")
    item_type = str(item.get("type") or item.get("object", {}).get("type") or "")
    if item_type == "article" or item.get("is_article"):
        return ARTICLE_URL.format(id=item_id)
    if item_type == "answer":
        qid = str(item.get("question", {}).get("id") or "")
        return ANSWER_URL.format(qid=qid, aid=item_id)
    if item_type == "question":
        return QUESTION_URL.format(id=item_id)
    if item_type in ("zvideo", "video"):
        return VIDEO_URL.format(id=item_id)
    return f"https://www.zhihu.com/search?type=content&q={urllib.parse.quote(str(item.get('title') or ''))}"


def search_zhihu(
    topic: str,
    from_date: str | None = None,
    to_date: str | None = None,
    *,
    depth: str = "default",
    search_query: str | None = None,
) -> dict[str, Any]:
    """Page through recent Zhihu content and keep the in-window, on-topic ones."""
    query = " ".join((search_query or topic or "").replace('"', " ").split())
    if not query:
        return {"items": []}
    start = _epoch(from_date)
    end = _epoch(to_date, end_of_day=True)
    deadline = time.monotonic() + SEARCH_BUDGET_SECONDS
    pages = SEARCH_PAGES.get(depth, SEARCH_PAGES["default"])
    rows: list[dict[str, Any]] = []
    partial_error = None

    for page in range(pages):
        if page > 0 and time.monotonic() >= deadline:
            _log(f"search '{query}': stopped after {page} pages at the time budget")
            break
        offset = page * 20
        params = {
            "correction": 1,
            "limit": 20,
            "offset": offset,
            "lc_idx": 0,
            "q": query,
            "t": "general",
            "filter_fields": "",
            "drill_down_query": "",
        }
        try:
            url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
            data = _get(url, deadline=deadline if page > 0 else None)
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                raise ValueError(f"unexpected Zhihu response: {type(data.get('data')).__name__}")
        except Exception as exc:
            if page == 0:
                _log(f"search failed for '{query}': {exc}")
                return {"items": [], "error": f"search: {exc}"}
            partial_error = f"search: page {page + 1} failed ({exc})"
            _log(f"{partial_error}; keeping the {page} pages fetched")
            break
        for entry in data["data"]:
            if not isinstance(entry, dict):
                continue
            obj = entry.get("object") if isinstance(entry.get("object"), dict) else entry
            if not isinstance(obj, dict):
                continue
            rows.append(obj)
        if not data.get("paging", {}).get("is_end", True) is False:
            break

    items: dict[str, dict[str, Any]] = {}
    dropped = 0
    for row in rows:
        item_id = str(row.get("id") or row.get("object", {}).get("id") or "")
        created = _int(row.get("created_time") or row.get("created") or row.get("updated_time") or 0)
        if not item_id or item_id in items or not created:
            continue
        if (start is not None and created < start) or (end is not None and created > end):
            continue
        if token_overlap_relevance(topic or query, _item_text(row)) < SEARCH_RELEVANCE_FLOOR:
            dropped += 1
            continue
        items[item_id] = row
    kept = sorted(items.values(), key=_engagement_mix, reverse=True)
    kept = kept[: KEEP_LIMIT.get(depth, KEEP_LIMIT["default"])]
    _log(f"search '{query}': kept {len(kept)} of {len(rows)} rows, dropped {dropped} off-topic")
    if partial_error is not None:
        return {"items": kept, "partial_error": partial_error}
    return {"items": kept}


def parse_zhihu_response(response: dict[str, Any], query: str = "") -> list[dict[str, Any]]:
    """Map Zhihu items to engine item dicts (the HN item shape)."""
    items: list[dict[str, Any]] = []
    for row in response.get("items") or []:
        if not isinstance(row, dict):
            continue
        engagement = _engagement(row)
        likes, comments = engagement["likes"], engagement["comments"]
        content_score = token_overlap_relevance(query, _item_text(row)) if query else 0.5
        engagement_bonus = min(0.3, (min(likes, 100) + min(comments, 100)) / 100)
        relevance = min(1.0, 0.7 * content_score + engagement_bonus)
        created = _int(row.get("created_time") or row.get("created") or row.get("updated_time") or 0)
        created_at = datetime.datetime.fromtimestamp(created, datetime.timezone.utc) if created else None
        text = _clean(row.get("excerpt") or row.get("content") or row.get("description") or "")
        title = _clean(row.get("title") or row.get("question", {}).get("title") or "")
        items.append({
            "id": str(row.get("id") or ""),
            "title": title[:200],
            "url": _item_url(row),
            "author": str(row.get("author", {}).get("name") or row.get("author", {}).get("user", {}).get("name") or ""),
            "date": created_at.date().isoformat() if created_at else "",
            "text": text[:TEXT_LIMIT] + "..." if len(text) > TEXT_LIMIT else text,
            "engagement": engagement,
            "relevance": round(relevance, 2),
            "why_relevant": "Zhihu content (search)",
            "metadata": {
                "type": str(row.get("type") or row.get("object", {}).get("type") or ""),
                "author_id": str(row.get("author", {}).get("id") or row.get("author", {}).get("user", {}).get("id") or ""),
            },
        })
    return items