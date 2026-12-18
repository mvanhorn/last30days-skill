"""Bilibili (哔哩哔哩) source for last30days.

Bilibili (bilibili.com) is a major Chinese video sharing platform.
Its web client calls a keyless JSON endpoint for search:
- ``api.bilibili.com/x/web-interface/search/type`` searches videos with
  optional date range and relevance sorting. It returns paginated results
  with view counts, like counts, and comment counts.

The source is off by default: ``INCLUDE_SOURCES=bilibili`` or
``--search bilibili`` turns it on.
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

SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
VIDEO_URL = "https://www.bilibili.com/video/{bvid}"
_HEADERS = {"Content-Type": "application/x-www-form-urlencoded"}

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
    log.source_log("Bilibili", msg, tty_only=False)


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


def _video_text(row: dict[str, Any]) -> str:
    return " ".join([str(row.get("title") or ""), str(row.get("description") or "")])


def _engagement(row: dict[str, Any]) -> dict[str, int]:
    return {
        "likes": _int(row.get("like")),
        "comments": _int(row.get("reply")),
        "views": _int(row.get("play")),
        "favorites": _int(row.get("favorite")),
    }


def _engagement_mix(row: dict[str, Any]) -> float:
    """Weighted log mix for Bilibili engagement ranking."""
    engagement = _engagement(row)
    return sum(
        weight * signals.log1p_safe(engagement.get(field, 0))
        for field, weight in signals.ENGAGEMENT_WEIGHTS["bilibili"]
    )


def search_bilibili(
    topic: str,
    from_date: str | None = None,
    to_date: str | None = None,
    *,
    depth: str = "default",
    search_query: str | None = None,
) -> dict[str, Any]:
    """Page through recent Bilibili videos and keep the in-window, on-topic ones.

    Returns ``{"videos": [...]}``, plus ``"error"`` when the first page
    failed so the run reports a source failure instead of a quiet empty result.
    A later page failing keeps the pages already fetched and adds "partial_error".
    """
    query = " ".join((search_query or topic or "").replace('"', " ").split())
    if not query:
        return {"videos": []}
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
        params = {
            "keyword": query,
            "page": page,
            "page_size": 20,
            "search_type": "video",
            "order": "totalrank",
        }
        if start is not None:
            params["pubdate_begin"] = start
        if end is not None:
            params["pubdate_end"] = end
        try:
            url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
            data = _get(url, deadline=deadline if page > 1 else None)
            if not isinstance(data, dict) or data.get("code") != 0:
                detail = data.get("message") if isinstance(data, dict) else type(data).__name__
                raise ValueError(f"unexpected Bilibili response: {detail}")
            if not isinstance(data.get("data", {}).get("result"), list):
                raise ValueError(f"unexpected Bilibili search data: {type(data.get('data', {}).get('result')).__name__}")
        except Exception as exc:
            if page == 1:
                _log(f"search failed for '{query}': {exc}")
                return {"videos": [], "error": f"search: {exc}"}
            partial_error = f"search: page {page} failed ({exc})"
            _log(f"{partial_error}; keeping the {page - 1} pages fetched")
            break
        batch = [r for r in data["data"]["result"] if isinstance(r, dict)]
        rows.extend(batch)
        if not data.get("data", {}).get("has_more") or not data.get("data", {}).get("result"):
            break

    videos: dict[str, dict[str, Any]] = {}
    dropped = 0
    for row in rows:
        bvid = str(row.get("bvid") or "")
        created = _int(row.get("pubdate"))
        if not bvid or bvid in videos or not created:
            continue
        if (start is not None and created < start) or (end is not None and created > end):
            continue
        if token_overlap_relevance(topic or query, _video_text(row)) < SEARCH_RELEVANCE_FLOOR:
            dropped += 1
            continue
        videos[bvid] = row
    kept = sorted(videos.values(), key=_engagement_mix, reverse=True)
    kept = kept[: KEEP_LIMIT.get(depth, KEEP_LIMIT["default"])]
    _log(f"search '{query}': kept {len(kept)} of {len(rows)} rows, dropped {dropped} off-topic")
    if partial_error is not None:
        return {"videos": kept, "partial_error": partial_error}
    return {"videos": kept}


def parse_bilibili_response(response: dict[str, Any], query: str = "") -> list[dict[str, Any]]:
    """Map Bilibili videos to engine item dicts (the HN item shape)."""
    items: list[dict[str, Any]] = []
    for row in response.get("videos") or []:
        if not isinstance(row, dict):
            continue
        bvid = str(row.get("bvid") or "")
        if not bvid:
            continue
        engagement = _engagement(row)
        likes, comments, views = engagement["likes"], engagement["comments"], engagement["views"]
        content_score = token_overlap_relevance(query, _video_text(row)) if query else 0.5
        engagement_bonus = min(0.3, (min(likes, 100) + min(comments, 100) + min(views, 1000) // 10) / 100)
        relevance = min(1.0, 0.7 * content_score + engagement_bonus)
        created_at = datetime.datetime.fromtimestamp(int(row.get("pubdate") or 0), datetime.timezone.utc)
        text = _clean(row.get("description"))
        items.append({
            "id": bvid,
            "title": _clean(row.get("title")),
            "url": VIDEO_URL.format(bvid=bvid),
            "author": str(row.get("author") or ""),
            "date": created_at.date().isoformat() if created_at else "",
            "text": text[:TEXT_LIMIT] + "..." if len(text) > TEXT_LIMIT else text,
            "engagement": engagement,
            "relevance": round(relevance, 2),
            "why_relevant": "Bilibili video (search)",
            "metadata": {
                "tid": str(row.get("tid") or ""),
                "duration": str(row.get("duration") or ""),
            },
        })
    return items


def _fetch_comments(bvid: str, deadline: float | None = None) -> list[dict[str, Any]]:
    """Return a video's top-level comments with like counts."""
    if deadline is not None and time.monotonic() >= deadline:
        return []
    url = f"https://api.bilibili.com/x/v2/reply/main?type=1&oid={bvid}&mode=3&plat=1"
    try:
        data = _get(url, deadline=deadline)
        if not isinstance(data, dict) or data.get("code") != 0:
            return []
    except Exception as exc:
        _log(f"comments failed for video {bvid}: {exc}")
        return []
    comments = []
    replies = data.get("data", {}).get("replies") or []
    for row in replies:
        if not isinstance(row, dict):
            continue
        content = row.get("content") or {}
        member = row.get("member") or {}
        text = _clean(content.get("message"))
        if not text:
            continue
        comments.append({
            "author": str(member.get("uname") or ""),
            "text": text[:300] + "..." if len(text) > 300 else text,
            "likes": _int(content.get("like")),
            "date": datetime.datetime.fromtimestamp(int(row.get("ctime") or 0), datetime.timezone.utc).date().isoformat(),
        })
    comments.sort(key=lambda c: c["likes"], reverse=True)
    return comments[:MAX_COMMENTS]


def enrich_source_items(
    items: list[Any],
    top_k: int = ENRICH_LIMIT,
    deadline: float | None = None,
) -> list[Any]:
    """Attach top comments to the first ``top_k`` ranked SourceItems with comments."""
    from .normalize import _remap_comments

    targets = [
        item for item in items
        if getattr(item, "source", None) == "bilibili"
        and not (item.metadata or {}).get("top_comments")
        and (item.engagement or {}).get("comments")
    ][:top_k]
    if not targets:
        return items
    wait_budget = ENRICH_WAIT_SECONDS
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _log("comment enrichment skipped: no time left")
            return items
        wait_budget = min(wait_budget, remaining)
    executor = ThreadPoolExecutor(max_workers=len(targets))
    futures = {
        (
            http.submit_with_context(executor, _fetch_comments, item.item_id, deadline)
            if deadline is not None
            else http.submit_with_context(executor, _fetch_comments, item.item_id)
        ): item
        for item in targets
    }
    try:
        for future in as_completed(futures, timeout=wait_budget):
            item = futures[future]
            item.metadata["top_comments"] = _remap_comments(
                future.result(),
                score_keys=("likes",),
                excerpt_keys=("text", "excerpt"),
            )
    except FuturesTimeout:
        _log("comment enrichment hit its time limit; keeping the comments that arrived")
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    attached = sum(1 for item in targets if item.metadata.get("top_comments"))
    _log(f"attached comments to {attached} of {len(targets)} top videos")
    return items